"""Use a dedicated disposable Redis, never an application's configured store.

WOOWANG_TEST_REDIS_URL enables the Redis integration group. An example is a
local Unix socket from a temporary network-disabled Redis container. Tests use
unique namespaces and delete only those namespaces; they never FLUSHDB.
"""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import logging
import os
from pathlib import Path
import secrets
import subprocess
import sys
import threading
from types import SimpleNamespace
from unittest import skipUnless
from unittest.mock import patch

from django.test import SimpleTestCase, override_settings
import redis
from rest_framework.exceptions import NotAuthenticated, Throttled

from . import limits


def request(user=1, ip="198.51.100.10", forwarded=None, *, demo=False):
    meta = {"REMOTE_ADDR": ip}
    if forwarded is not None:
        meta["HTTP_X_FORWARDED_FOR"] = forwarded
    principal = None if user is None else SimpleNamespace(pk=user, is_authenticated=True)
    if demo and principal is not None:
        principal.username = f"woowang-demo-{user}"
    return SimpleNamespace(META=meta, user=principal)


class ClientIdentityTests(SimpleTestCase):
    @override_settings(WOOWANG_TRUSTED_PROXY_CIDRS=[])
    def test_untrusted_forwarding_cannot_choose_a_rate_bucket(self):
        self.assertEqual(limits.client_ip(request(forwarded="203.0.113.77")), "198.51.100.10")

    @override_settings(WOOWANG_TRUSTED_PROXY_CIDRS=["127.0.0.1/32"])
    def test_only_a_single_valid_header_from_trusted_proxy_is_used(self):
        self.assertEqual(limits.client_ip(request(ip="127.0.0.1", forwarded="203.0.113.77")), "203.0.113.77")
        for header in ("", "203.0.113.77, 203.0.113.88", "not-an-ip", "fe80::1%eth0"):
            with self.subTest(header=header):
                self.assertEqual(limits.client_ip(request(ip="127.0.0.1", forwarded=header)), "127.0.0.1")

    @override_settings(WOOWANG_TRUSTED_PROXY_CIDRS=[])
    def test_ipv4_mapped_addresses_share_the_same_bucket(self):
        self.assertEqual(limits.client_ip(request(ip="::ffff:198.51.100.10")), "198.51.100.10")
        self.assertEqual(limits.client_ip(request(ip="2001:0db8:0:0:0:0:0:1")), "2001:db8::1")

    @override_settings(WOOWANG_TRUSTED_PROXY_CIDRS=["127.0.0.1/32"])
    def test_invalid_socket_metadata_cannot_be_replaced_by_a_header(self):
        self.assertEqual(limits.client_ip(request(ip="invalid", forwarded="203.0.113.77")), "unknown")

    @override_settings(WOOWANG_TRUSTED_PROXY_CIDRS=["not-a-network"])
    def test_invalid_proxy_configuration_fails_closed(self):
        with self.assertRaises(limits.SecurityBackendUnavailable):
            limits.client_ip(request())

    @override_settings(WOOWANG_REDIS_URL="")
    def test_unconfigured_limiter_does_not_permit_login_or_scan(self):
        with self.assertRaises(limits.SecurityBackendUnavailable):
            limits.auth_guard(request(), "test-user")
        with self.assertRaises(limits.SecurityBackendUnavailable):
            with limits.scan_guard(request()):
                self.fail("Paid work must not run")

    @override_settings(WOOWANG_REDIS_URL="redis://[invalid")
    def test_invalid_store_configuration_is_a_safe_503(self):
        with self.assertRaises(limits.SecurityBackendUnavailable):
            limits.auth_guard(request(), "test-user")

    def test_anonymous_scan_never_reaches_the_store(self):
        with patch.object(limits, "_client") as store:
            with self.assertRaises(NotAuthenticated):
                with limits.scan_guard(request(user=None)):
                    self.fail("Anonymous paid work must not run")
            store.assert_not_called()

    @override_settings(WOOWANG_SCAN_USER_PER_MINUTE=0)
    def test_invalid_rate_is_not_silently_disabled(self):
        with self.assertRaises(limits.SecurityBackendUnavailable):
            with limits.scan_guard(request()):
                self.fail("Invalid limits must not permit work")

    def test_store_exception_does_not_expose_connection_details(self):
        with patch.object(limits, "_client") as factory:
            factory.return_value.eval.side_effect = redis.ConnectionError("redis://secret-user:secret-password@private-host")
            with self.assertRaises(limits.SecurityBackendUnavailable) as error:
                limits.auth_guard(request(), "test-user")
            self.assertEqual(error.exception.status_code, 503)
            self.assertNotIn("secret-password", str(error.exception))
            self.assertNotIn("private-host", str(error.exception))

    def test_invalid_store_reply_fails_closed(self):
        for reply in ([True, 1, 0], [1, -1, 0], [1, 1000, 9], [0, 1000, 0], None):
            with self.subTest(reply=reply), patch.object(limits, "_client") as factory:
                factory.return_value.eval.return_value = reply
                with self.assertRaises(limits.SecurityBackendUnavailable):
                    limits.auth_guard(request(), "test-user")


class DemoConfigurationTests(SimpleTestCase):
    def config(self, **values):
        app = str(Path(__file__).resolve().parent.parent)
        environment = {
            "PATH": os.environ.get("PATH", ""), "PYTHONPATH": app,
            "DJANGO_SETTINGS_MODULE": "config.settings", **values,
        }
        return subprocess.run([
            sys.executable, "-c",
            "from django.conf import settings; print(settings.WOOWANG_DEMO_ENABLED); "
            "print(settings.WOOWANG_DEMO_MAX_DEVICES); print(settings.WOOWANG_DEMO_DAILY_LIMIT)",
        ], cwd=app, env=environment, capture_output=True, text=True, timeout=10)

    def test_default_demo_is_off_with_bounded_device_and_daily_limits(self):
        process = self.config()
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertEqual(process.stdout.splitlines(), ["False", "20", "100"])

    def test_enabling_demo_requires_a_valid_aware_deadline(self):
        for value in ("", "invalid", "2026-11-15T12:00:00"):
            with self.subTest(value=value):
                process = self.config(WOOWANG_DEMO_ENABLED="1", WOOWANG_DEMO_EXPIRES_AT=value)
                self.assertNotEqual(process.returncode, 0)
                self.assertIn("WOOWANG_DEMO_EXPIRES_AT", process.stderr)

    def test_valid_future_and_elapsed_deadlines_both_allow_server_start(self):
        for deadline in (datetime.now(timezone.utc) + timedelta(hours=1),
                         datetime.now(timezone.utc) - timedelta(hours=1)):
            with self.subTest(expired=deadline < datetime.now(timezone.utc)):
                process = self.config(WOOWANG_DEMO_ENABLED="1", WOOWANG_DEMO_EXPIRES_AT=deadline.isoformat())
                self.assertEqual(process.returncode, 0, process.stderr)
                self.assertEqual(process.stdout.splitlines(), ["True", "20", "100"])

    def test_enabled_deadline_more_than_twenty_four_hours_ahead_is_rejected(self):
        deadline = (datetime.now(timezone.utc) + timedelta(hours=25)).isoformat()
        process = self.config(WOOWANG_DEMO_ENABLED="1", WOOWANG_DEMO_EXPIRES_AT=deadline)
        self.assertNotEqual(process.returncode, 0)
        self.assertIn("WOOWANG_DEMO_EXPIRES_AT cannot exceed 24 hours", process.stderr)

    def test_device_and_daily_limits_cannot_be_zero_or_unbounded(self):
        for field, value in (("WOOWANG_DEMO_MAX_DEVICES", "0"), ("WOOWANG_DEMO_MAX_DEVICES", "101"),
                             ("WOOWANG_DEMO_DAILY_LIMIT", "0"), ("WOOWANG_DEMO_DAILY_LIMIT", "1001")):
            with self.subTest(field=field, value=value):
                process = self.config(**{field: value})
                self.assertNotEqual(process.returncode, 0)
                self.assertIn(field, process.stderr)


@skipUnless(os.environ.get("WOOWANG_TEST_REDIS_URL"), "A dedicated test Redis URL is required")
class AtomicRedisLimitTests(SimpleTestCase):
    def setUp(self):
        self.namespace = "woowang:test:" + secrets.token_hex(12)
        self.settings = override_settings(
            SECRET_KEY="unit-test-only-limiter-key",
            WOOWANG_REDIS_URL=os.environ["WOOWANG_TEST_REDIS_URL"],
            WOOWANG_REDIS_PASSWORD="", WOOWANG_REDIS_PASSWORD_FILE="",
            WOOWANG_RATE_NAMESPACE=self.namespace, WOOWANG_TRUSTED_PROXY_CIDRS=[],
            WOOWANG_SCAN_USER_PER_MINUTE=5, WOOWANG_SCAN_USER_PER_HOUR=30,
            WOOWANG_SCAN_USER_PER_DAY=100, WOOWANG_SCAN_IP_PER_MINUTE=20,
            WOOWANG_SCAN_GLOBAL_PER_MINUTE=30, WOOWANG_SCAN_GLOBAL_PER_DAY=1000,
            WOOWANG_SCAN_USER_CONCURRENCY=1, WOOWANG_SCAN_GLOBAL_CONCURRENCY=2,
            WOOWANG_SCAN_LEASE_SECONDS=300,
            WOOWANG_LOGIN_IP_LIMIT=20, WOOWANG_LOGIN_USER_LIMIT=5, WOOWANG_LOGIN_WINDOW_SECONDS=900,
            WOOWANG_LOGIN_GLOBAL_PER_MINUTE=60, WOOWANG_LOGIN_GLOBAL_PER_HOUR=1000,
            WOOWANG_SESSION_USER_PER_MINUTE=60, WOOWANG_SESSION_IP_PER_MINUTE=120,
            WOOWANG_TOKEN_AUTH_IP_PER_MINUTE=60, WOOWANG_TOKEN_AUTH_GLOBAL_PER_MINUTE=600,
            WOOWANG_DEMO_DAILY_LIMIT=100,
        )
        self.settings.enable()
        self.addCleanup(self.settings.disable)
        self.store = limits._client()
        self.store.ping()
        self.addCleanup(self.clear_namespace)

    def clear_namespace(self):
        keys = list(self.store.scan_iter(match=self.namespace + ":*"))
        if keys:
            self.store.delete(*keys)

    def key(self, kind, identity):
        return limits._key(kind, str(identity))

    def test_sixth_user_scan_is_denied_without_charging_other_windows(self):
        for _ in range(5):
            with limits.scan_guard(request()):
                pass
        with self.assertRaises(Throttled) as error:
            with limits.scan_guard(request()):
                self.fail("Sixth request ran")
        self.assertGreaterEqual(error.exception.wait, 1)
        self.assertLessEqual(error.exception.wait, 60)
        self.assertEqual(self.store.zcard(self.key("scan-global-day", "global")), 5)
        self.assertEqual(self.store.zcard(self.key("scan-user-hour", 1)), 5)
        self.assertEqual(self.store.zcard(self.key("lease-global", "global")), 0)

    def test_hour_day_and_global_budgets_are_independent_constraints(self):
        for field in ("WOOWANG_SCAN_USER_PER_HOUR", "WOOWANG_SCAN_USER_PER_DAY", "WOOWANG_SCAN_GLOBAL_PER_DAY"):
            self.clear_namespace()
            with self.subTest(field=field), override_settings(**{field: 1}):
                with limits.scan_guard(request()):
                    pass
                with self.assertRaises(Throttled):
                    with limits.scan_guard(request()):
                        self.fail("Sustained budget was bypassed")

    def test_login_budget_is_casefolded_and_shared_across_networks(self):
        with override_settings(WOOWANG_LOGIN_USER_LIMIT=2):
            limits.auth_guard(request(ip="198.51.100.1"), " Ａlice ")
            limits.auth_guard(request(ip="198.51.100.2"), "alice")
            with self.assertRaises(Throttled):
                limits.auth_guard(request(ip="198.51.100.3"), "ALICE")
            self.assertEqual(self.store.zcard(self.key("login-global-min", "global")), 2)

    def test_login_ip_and_global_limits_prevent_username_rotation(self):
        with override_settings(WOOWANG_LOGIN_IP_LIMIT=2):
            limits.auth_guard(request(), "one")
            limits.auth_guard(request(), "two")
            with self.assertRaises(Throttled):
                limits.auth_guard(request(), "three")
        self.clear_namespace()
        with override_settings(WOOWANG_LOGIN_GLOBAL_PER_MINUTE=1):
            limits.auth_guard(request(ip="198.51.100.1"), "one")
            with self.assertRaises(Throttled):
                limits.auth_guard(request(ip="198.51.100.2"), "two")

    def test_session_metadata_does_not_use_exhausted_password_budget(self):
        with override_settings(WOOWANG_LOGIN_USER_LIMIT=1, WOOWANG_SESSION_USER_PER_MINUTE=1):
            limits.auth_guard(request(), "one")
            with self.assertRaises(Throttled):
                limits.auth_guard(request(), "one")
            limits.auth_session_guard(request())
            with self.assertRaises(Throttled):
                limits.auth_session_guard(request())

    def test_token_guess_guard_runs_without_an_authenticated_user(self):
        with override_settings(WOOWANG_TOKEN_AUTH_IP_PER_MINUTE=1):
            limits.token_auth_guard(request(user=None))
            with self.assertRaises(Throttled):
                limits.token_auth_guard(request(user=None))

    def test_application_exception_releases_lease_but_consumes_attempt(self):
        with self.assertRaisesRegex(ValueError, "synthetic validation"):
            with limits.scan_guard(request()):
                raise ValueError("synthetic validation")
        self.assertEqual(self.store.zcard(self.key("lease-user", 1)), 0)
        self.assertEqual(self.store.zcard(self.key("lease-global", "global")), 0)
        self.assertEqual(self.store.zcard(self.key("scan-user-min", 1)), 1)
        with limits.scan_guard(request()):
            pass

    def parallel(self, attempts, hold, *, same_user, demo=False):
        barrier = threading.Barrier(attempts)
        release = threading.Event()
        condition = threading.Condition()
        counts = {"allowed": 0, "blocked": 0}

        def call(index):
            req = request(user=1 if same_user else index + 1, ip=f"198.51.100.{index + 1}", demo=demo)
            barrier.wait(timeout=10)
            try:
                with limits.scan_guard(req):
                    with condition:
                        counts["allowed"] += 1
                        condition.notify_all()
                    if hold:
                        release.wait(timeout=10)
                return "allowed"
            except Throttled:
                with condition:
                    counts["blocked"] += 1
                    condition.notify_all()
                return "blocked"

        with ThreadPoolExecutor(max_workers=attempts) as executor:
            futures = [executor.submit(call, index) for index in range(attempts)]
            try:
                with condition:
                    done = condition.wait_for(lambda: sum(counts.values()) == attempts, timeout=8)
                self.assertTrue(done, counts)
            finally:
                release.set()
            values = [future.result(timeout=5) for future in futures]
        return values.count("allowed")

    def test_concurrent_requests_for_same_user_admit_exactly_one(self):
        self.assertEqual(self.parallel(12, True, same_user=True), 1)
        self.assertEqual(self.store.zcard(self.key("scan-global-day", "global")), 1)
        self.assertEqual(self.store.zcard(self.key("lease-global", "global")), 0)

    def test_concurrent_users_share_exact_global_concurrency_budget(self):
        self.assertEqual(self.parallel(12, True, same_user=False), 2)
        self.assertEqual(self.store.zcard(self.key("scan-global-day", "global")), 2)

    def test_parallel_rate_checks_cannot_over_admit_the_five_scan_window(self):
        with override_settings(WOOWANG_SCAN_USER_CONCURRENCY=30, WOOWANG_SCAN_GLOBAL_CONCURRENCY=30):
            self.assertEqual(self.parallel(20, False, same_user=True), 5)
        self.assertEqual(self.store.zcard(self.key("scan-global-day", "global")), 5)

    def test_parallel_users_cannot_bypass_global_daily_limit(self):
        with override_settings(WOOWANG_SCAN_USER_CONCURRENCY=30, WOOWANG_SCAN_GLOBAL_CONCURRENCY=30,
                               WOOWANG_SCAN_GLOBAL_PER_DAY=5):
            self.assertEqual(self.parallel(20, False, same_user=False), 5)
        self.assertEqual(self.store.zcard(self.key("scan-global-day", "global")), 5)

    def test_expired_lease_can_be_replaced_and_late_cleanup_is_safe(self):
        first = limits.scan_guard(request())
        first.__enter__()
        second = None
        try:
            now = self.store.time()
            expired = now[0] * 1000 + now[1] // 1000 - 1
            for kind, value in (("lease-user", 1), ("lease-global", "global")):
                key = self.key(kind, value)
                for member in self.store.zrange(key, 0, -1):
                    self.store.zadd(key, {member: expired})
            second = limits.scan_guard(request())
            second.__enter__()
            first.__exit__(None, None, None)
            first = None
            self.assertEqual(self.store.zcard(self.key("lease-user", 1)), 1)
            self.assertEqual(self.store.zcard(self.key("lease-global", "global")), 1)
        finally:
            if first:
                first.__exit__(None, None, None)
            if second:
                second.__exit__(None, None, None)

    def test_old_rolling_window_entries_do_not_block_a_new_attempt(self):
        with override_settings(WOOWANG_SCAN_USER_PER_MINUTE=1):
            with limits.scan_guard(request()):
                pass
            seconds, microseconds = self.store.time()
            expired = seconds * 1000 + microseconds // 1000 - 86400001
            for key in self.store.scan_iter(match=self.namespace + ":scan-*"):
                for member in self.store.zrange(key, 0, -1):
                    self.store.zadd(key, {member: expired})
            with limits.scan_guard(request()):
                pass
            self.assertEqual(self.store.zcard(self.key("scan-user-min", 1)), 1)

    def test_redis_keys_and_events_do_not_store_raw_identities(self):
        username = "Sensitive-Example-User"
        limits.auth_guard(request(), username)
        with limits.scan_guard(request(user="private-user-123")):
            pass
        keys = list(self.store.scan_iter(match=self.namespace + ":*"))
        serialized = " ".join(keys + [str(self.store.zrange(key, 0, -1)) for key in keys])
        for value in (username, username.lower(), "198.51.100.10", "private-user-123"):
            self.assertNotIn(value, serialized)

    def test_corrupt_store_data_fails_closed_instead_of_running_scan(self):
        self.store.set(self.key("scan-global-day", "global"), "wrong-type")
        with self.assertRaises(limits.SecurityBackendUnavailable):
            with limits.scan_guard(request()):
                self.fail("Corrupt counter state must not permit work")

    def test_release_outage_keeps_completed_result_and_bounded_lease(self):
        original = self.store.eval

        def unavailable_on_release(script, count, *arguments):
            if script == limits._RELEASE_SCRIPT:
                raise redis.ConnectionError("synthetic release outage")
            return original(script, count, *arguments)

        with patch.object(self.store, "eval", side_effect=unavailable_on_release):
            with self.assertLogs(limits.logger, logging.WARNING):
                with limits.scan_guard(request()):
                    result = "completed scan"
        self.assertEqual(result, "completed scan")
        key = self.key("lease-user", 1)
        self.assertEqual(self.store.zcard(key), 1)
        self.assertGreater(self.store.pttl(key), 0)
        self.assertLessEqual(self.store.pttl(key), 301000)

    def test_demo_devices_share_one_daily_budget_and_normal_users_are_unchanged(self):
        with override_settings(WOOWANG_DEMO_DAILY_LIMIT=2):
            for identity in (1, 2):
                with limits.scan_guard(request(user=identity, ip=f"198.51.100.{identity}", demo=True)):
                    pass
            with self.assertRaises(Throttled):
                with limits.scan_guard(request(user=3, ip="198.51.100.3", demo=True)):
                    self.fail("New device identities must not reset the shared demo budget")
            self.assertEqual(self.store.zcard(self.key("scan-demo-day", "global")), 2)
            self.assertEqual(self.store.zcard(self.key("scan-global-day", "global")), 2)
            self.assertEqual(self.store.zcard(self.key("scan-user-day", 3)), 0)
            with limits.scan_guard(request(user=4, ip="198.51.100.4")):
                pass
            self.assertEqual(self.store.zcard(self.key("scan-demo-day", "global")), 2)
            self.assertEqual(self.store.zcard(self.key("scan-global-day", "global")), 3)

    def test_parallel_demo_devices_cannot_overrun_the_shared_daily_budget(self):
        with override_settings(WOOWANG_DEMO_DAILY_LIMIT=5,
                               WOOWANG_SCAN_USER_CONCURRENCY=30, WOOWANG_SCAN_GLOBAL_CONCURRENCY=30):
            self.assertEqual(self.parallel(20, False, same_user=False, demo=True), 5)
        self.assertEqual(self.store.zcard(self.key("scan-demo-day", "global")), 5)
        self.assertEqual(self.store.zcard(self.key("scan-global-day", "global")), 5)

    def test_demo_attempt_failure_is_charged_and_retains_regular_limits(self):
        with override_settings(WOOWANG_DEMO_DAILY_LIMIT=2, WOOWANG_SCAN_USER_PER_MINUTE=1):
            with self.assertRaisesRegex(ValueError, "synthetic validation"):
                with limits.scan_guard(request(demo=True)):
                    raise ValueError("synthetic validation")
            self.assertEqual(self.store.zcard(self.key("scan-demo-day", "global")), 1)
            with self.assertRaises(Throttled):
                with limits.scan_guard(request(demo=True)):
                    self.fail("Demo must retain the normal per-user budget")
            self.assertEqual(self.store.zcard(self.key("scan-demo-day", "global")), 1)
            with limits.scan_guard(request(user=2, ip="198.51.100.2", demo=True)):
                pass

    def test_demo_daily_window_expires_after_twenty_four_hours(self):
        with override_settings(WOOWANG_DEMO_DAILY_LIMIT=1):
            with limits.scan_guard(request(demo=True)):
                pass
            key = self.key("scan-demo-day", "global")
            seconds, microseconds = self.store.time()
            expired = seconds * 1000 + microseconds // 1000 - 86400001
            for member in self.store.zrange(key, 0, -1):
                self.store.zadd(key, {member: expired})
            with limits.scan_guard(request(user=2, ip="198.51.100.2", demo=True)):
                pass
            self.assertEqual(self.store.zcard(key), 1)

    def test_corrupt_demo_counter_fails_closed_without_affecting_normal_users(self):
        self.store.set(self.key("scan-demo-day", "global"), "wrong-type")
        with self.assertRaises(limits.SecurityBackendUnavailable):
            with limits.scan_guard(request(demo=True)):
                self.fail("A demo counter outage must not permit a scan")
        with limits.scan_guard(request(user=2)):
            pass

    def test_runtime_demo_budget_cannot_exceed_the_configuration_safety_cap(self):
        with override_settings(WOOWANG_DEMO_DAILY_LIMIT=1001):
            with self.assertRaises(limits.SecurityBackendUnavailable):
                with limits.scan_guard(request(demo=True)):
                    self.fail("An unbounded demo configuration must not permit work")
