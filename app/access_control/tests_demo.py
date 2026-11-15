from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.db import OperationalError
from django.test import TestCase, override_settings
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from knox.crypto import hash_token
from knox.models import get_token_model
from rest_framework.exceptions import Throttled
from rest_framework.test import APIClient

from .demo import DEMO_GROUP_NAME, DEMO_USER_PREFIX, demo_active, demo_state, device_username, device_uuid, is_demo_user
from .limits import SecurityBackendUnavailable
from .permissions import can_scan, scanner_group_name


DEVICE = "6ea160b3-77d8-4bbe-81c3-31cbe9088956"


@override_settings(ROOT_URLCONF="access_control.test_urls", WOOWANG_SCANNER_GROUP="woowang-scanners",
                   WOOWANG_DEMO_ENABLED=True, WOOWANG_DEMO_MAX_DEVICES=20, WOOWANG_DEMO_DAILY_LIMIT=100)
class DemoAuthenticationTests(TestCase):
    def setUp(self):
        self.deadline = timezone.now() + timedelta(hours=4)
        self.enterContext(override_settings(WOOWANG_DEMO_EXPIRES_AT=self.deadline.isoformat()))
        self.gate = self.enterContext(patch("access_control.demo_views.auth_guard"))
        self.token_gate = self.enterContext(patch("access_control.authentication.token_auth_guard"))
        self.client = APIClient()

    def enroll(self, device=DEVICE, **extra):
        self.client.credentials()
        return self.client.post("/api/v1/auth/demo/", {"device_id": device, **extra}, format="json")

    def user(self, device=DEVICE):
        return get_user_model().objects.get(username=device_username(device_uuid(device)))

    def protected(self, token):
        self.client.credentials(HTTP_AUTHORIZATION="Bearer " + token)
        return self.client.post("/api/v1/scan/", {}, format="json")

    def test_metadata_is_public_private_cached_and_has_no_database_query(self):
        with self.assertNumQueries(0):
            response = self.client.get("/api/v1/auth/demo/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, {
            "enabled": True, "reason": "active", "expires_at": response.data["expires_at"],
            "max_devices": 20, "daily_limit": 100,
        })
        self.assertEqual(parse_datetime(response.data["expires_at"]), self.deadline)
        self.assertIn("no-store", response["Cache-Control"])
        self.gate.assert_not_called()

    def test_disabled_and_expired_windows_cannot_enroll(self):
        for configured, deadline, reason in (
            (False, self.deadline.isoformat(), "disabled"),
            (True, (timezone.now() - timedelta(seconds=1)).isoformat(), "expired"),
            (True, "", "disabled"),
            (True, "2026-01-01T10:00:00", "disabled"),
            (True, "bad-date", "disabled"),
        ):
            with self.subTest(reason=reason, deadline=deadline), override_settings(
                WOOWANG_DEMO_ENABLED=configured, WOOWANG_DEMO_EXPIRES_AT=deadline
            ):
                self.assertFalse(demo_active())
                self.assertEqual(demo_state()["reason"], reason)
                self.assertEqual(self.enroll().status_code, 403)
        self.assertFalse(get_user_model().objects.exists())
        self.gate.assert_not_called()

    def test_malformed_or_non_v4_uuid_does_not_enroll_or_consume_guard(self):
        for device in (None, 12, "", "not-a-uuid", "a" * 2000,
                       "6ea160b377d84bbe81c331cbe9088956", "6ea160b3-77d8-1bbe-81c3-31cbe9088956"):
            with self.subTest(device_type=type(device).__name__):
                self.assertEqual(self.enroll(device).status_code, 400)
        self.assertFalse(get_user_model().objects.exists())
        self.gate.assert_not_called()

    def test_device_enrolls_stable_pseudonymous_least_privilege_user(self):
        response = self.enroll(is_staff=True, role="admin", username="attacker", password="not-used")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(set(response.data), {"token", "expires_at", "user", "mode", "demo_expires_at"})
        user = self.user()
        self.assertTrue(user.username.startswith(DEMO_USER_PREFIX))
        self.assertNotIn(DEVICE, user.username)
        self.assertFalse(user.is_staff)
        self.assertFalse(user.is_superuser)
        self.assertFalse(user.has_usable_password())
        self.assertEqual(set(user.groups.values_list("name", flat=True)), {DEMO_GROUP_NAME, scanner_group_name()})
        self.assertEqual(response.data["mode"], "demo")
        self.assertEqual(response.data["user"], {"id": user.pk, "username": user.username})
        self.assertEqual(parse_datetime(response.data["demo_expires_at"]), self.deadline)
        self.assertNotIn(DEVICE, str(response.data))
        self.assertEqual(get_token_model().objects.get(user=user).digest, hash_token(response.data["token"]))
        self.assertIn("no-store", response["Cache-Control"])
        self.assertTrue(is_demo_user(user))
        self.assertEqual(self.protected(response.data["token"]).status_code, 200)
        again = self.enroll(DEVICE.upper())
        self.assertEqual(again.status_code, 200)
        self.assertEqual(again.data["user"]["id"], user.pk)
        self.assertNotEqual(response.data["token"], again.data["token"])
        self.assertEqual(get_user_model().objects.count(), 1)
        self.assertEqual(self.gate.call_count, 2)
        self.assertEqual(self.gate.call_args.args[1], "demo:" + user.username)

    def test_same_uuid_pseudonym_depends_on_server_secret(self):
        first = device_username(device_uuid(DEVICE))
        with override_settings(SECRET_KEY="synthetic-test-only-demo-secret-rotation"):
            self.assertNotEqual(first, device_username(device_uuid(DEVICE)))

    def test_demo_bearer_never_expires_after_absolute_demo_deadline(self):
        near = timezone.now() + timedelta(seconds=45)
        with override_settings(WOOWANG_DEMO_EXPIRES_AT=near.isoformat()):
            response = self.enroll()
        self.assertEqual(response.status_code, 200)
        stored = get_token_model().objects.get(user=self.user())
        self.assertLessEqual(stored.expiry, near)
        self.assertEqual(parse_datetime(response.data["expires_at"]), stored.expiry)
        self.assertGreater(stored.expiry, timezone.now())

    def test_demo_bearer_is_limited_to_thirty_minutes_with_longer_window(self):
        response = self.enroll()
        self.assertEqual(response.status_code, 200)
        stored = get_token_model().objects.get(user=self.user())
        self.assertLessEqual(stored.expiry, stored.created + timedelta(minutes=30))

    def test_window_expiry_or_disable_denies_existing_bearer_immediately(self):
        token = self.enroll().data["token"]
        self.assertEqual(self.protected(token).status_code, 200)
        with override_settings(WOOWANG_DEMO_ENABLED=False):
            self.assertEqual(self.protected(token).status_code, 403)
        with override_settings(WOOWANG_DEMO_EXPIRES_AT=(timezone.now() - timedelta(seconds=1)).isoformat()):
            self.assertEqual(self.protected(token).status_code, 403)
        self.assertEqual(self.protected(token).status_code, 200)

    def test_device_cap_blocks_new_uuid_but_allows_existing_device(self):
        with override_settings(WOOWANG_DEMO_MAX_DEVICES=1):
            first = self.enroll()
            blocked = self.enroll(str(uuid4()))
            again = self.enroll()
        self.assertEqual(first.status_code, 200)
        self.assertEqual(blocked.status_code, 429)
        self.assertIn("Retry-After", blocked)
        self.assertEqual(again.status_code, 200)
        self.assertEqual(get_user_model().objects.count(), 1)

    def test_enrollment_uses_one_shared_group_row_lock_before_user_creation(self):
        manager = Group.objects
        with patch.object(manager, "select_for_update", wraps=manager.select_for_update) as lock:
            self.assertEqual(self.enroll().status_code, 200)
        self.assertEqual(lock.call_count, 1)
        self.assertEqual(Group.objects.filter(name=DEMO_GROUP_NAME).count(), 1)

    def test_historical_device_still_occupies_cap_after_marker_removal(self):
        self.enroll()
        self.user().groups.remove(Group.objects.get(name=DEMO_GROUP_NAME))
        with override_settings(WOOWANG_DEMO_MAX_DEVICES=1):
            self.assertEqual(self.enroll(str(uuid4())).status_code, 429)
        self.assertEqual(get_user_model().objects.count(), 1)

    def test_existing_device_active_token_cap_and_expired_cleanup(self):
        self.assertEqual(self.enroll().status_code, 200)
        self.assertEqual(self.enroll().status_code, 200)
        self.assertEqual(self.enroll().status_code, 200)
        blocked = self.enroll()
        self.assertEqual(blocked.status_code, 429)
        self.assertEqual(get_token_model().objects.count(), 3)
        first = get_token_model().objects.order_by("created").first()
        first.expiry = timezone.now() - timedelta(seconds=1)
        first.save(update_fields=("expiry",))
        self.assertEqual(self.enroll().status_code, 200)
        self.assertEqual(get_token_model().objects.count(), 3)

    def test_role_or_active_revocation_never_gets_automatically_regranted(self):
        token = self.enroll().data["token"]
        user = self.user()
        for group_name in (DEMO_GROUP_NAME, scanner_group_name()):
            group = Group.objects.get(name=group_name)
            user.groups.remove(group)
            self.assertTrue(is_demo_user(user))
            self.assertEqual(self.enroll().status_code, 403)
            self.assertEqual(self.protected(token).status_code, 403)
            self.assertFalse(user.groups.filter(pk=group.pk).exists())
            user.groups.add(group)
        user.is_active = False
        user.save(update_fields=("is_active",))
        self.assertEqual(self.enroll().status_code, 403)
        self.assertEqual(self.protected(token).status_code, 401)
        user.refresh_from_db()
        self.assertFalse(user.is_active)

    def test_account_password_or_staff_change_blocks_automatic_reenrollment(self):
        self.enroll()
        user = self.user()
        user.set_password("Synthetic!!99-Demo-Password")
        user.save(update_fields=("password",))
        self.assertEqual(self.enroll().status_code, 403)
        user.set_unusable_password()
        user.is_staff = True
        user.save(update_fields=("password", "is_staff"))
        self.assertEqual(self.enroll().status_code, 403)

    def test_redis_failure_or_limit_precedes_account_creation(self):
        for error, expected in ((SecurityBackendUnavailable(), 503), (Throttled(wait=30), 429)):
            self.gate.side_effect = error
            self.assertEqual(self.enroll().status_code, expected)
            self.assertFalse(get_user_model().objects.exists())
            self.assertFalse(Group.objects.exists())

    def test_database_failure_is_generic_and_no_secret_diagnostic_is_returned(self):
        with patch("access_control.demo_views.Group.objects.get_or_create", side_effect=OperationalError("private-db-detail")):
            response = self.enroll()
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("private-db-detail", str(response.data))

    def test_window_is_rechecked_after_enrollment_lock(self):
        active = demo_state()
        expired = {**active, "enabled": False, "reason": "expired"}
        with patch("access_control.demo_views.demo_state", side_effect=(active, expired)):
            response = self.enroll()
        self.assertEqual(response.status_code, 403)
        self.assertFalse(get_user_model().objects.exists())
        self.assertFalse(Group.objects.exists())

    def test_regular_scanner_access_is_unchanged_when_demo_is_off(self):
        user = get_user_model().objects.create_user(username="normal-scanner", password="Synthetic!!99-Normal-Password")
        user.groups.add(Group.objects.create(name=scanner_group_name()))
        self.assertFalse(is_demo_user(user))
        with override_settings(WOOWANG_DEMO_ENABLED=False):
            self.assertTrue(can_scan(user))
        self.assertFalse(is_demo_user(SimpleNamespace(pk=10, is_authenticated=True)))
        self.assertFalse(is_demo_user(None))

    def test_server_marker_makes_renamed_account_still_subject_to_demo_window(self):
        self.enroll()
        user = self.user()
        user.username = "renamed-by-operator"
        user.save(update_fields=("username",))
        self.assertTrue(is_demo_user(user))
        with override_settings(WOOWANG_DEMO_ENABLED=False):
            self.assertFalse(can_scan(user))

    def test_password_login_does_not_work_for_demo_accounts(self):
        self.enroll()
        with patch("access_control.views.auth_guard"):
            response = self.client.post("/api/v1/auth/login/", {
                "username": self.user().username, "password": "Synthetic!!99-Not-A-Password"
            }, format="json")
        self.assertEqual(response.status_code, 401)
