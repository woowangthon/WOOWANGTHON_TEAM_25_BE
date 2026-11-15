from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import OperationalError
from django.test import TestCase, override_settings
from django.utils import timezone
from knox.crypto import hash_token
from knox.models import get_token_model
from rest_framework.exceptions import Throttled
from rest_framework.test import APIClient

from .limits import SecurityBackendUnavailable
from .permissions import can_scan, scanner_group_name


PASSWORD = "Violet!!42-Strong-Access-Password"


@override_settings(ROOT_URLCONF="access_control.test_urls", WOOWANG_SCANNER_GROUP="woowang-scanners")
class ScannerAuthenticationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.group = Group.objects.create(name=scanner_group_name())
        cls.scanner = User.objects.create_user(username="scanner-one", password=PASSWORD)
        cls.scanner.groups.add(cls.group)
        cls.unapproved = User.objects.create_user(username="unapproved", password=PASSWORD)

    def setUp(self):
        self.client = APIClient()
        self.login_gate = self.enterContext(patch("access_control.views.auth_guard"))
        self.session_gate = self.enterContext(patch("access_control.views.auth_session_guard"))
        self.token_gate = self.enterContext(patch("access_control.authentication.token_auth_guard"))

    def login(self, username="scanner-one", password=PASSWORD):
        self.client.credentials()
        return self.client.post("/api/v1/auth/login/", {"username": username, "password": password}, format="json")

    def credential(self, *, user=None, expiry=timedelta(minutes=30)):
        instance, token = get_token_model().objects.create(user=user or self.scanner, expiry=expiry)
        self.client.credentials(HTTP_AUTHORIZATION="Bearer " + token)
        return instance, token

    def protected(self, path="/protected/"):
        return self.client.post(path, {}, format="json")

    def test_login_creates_hashed_expiring_per_user_token(self):
        before = timezone.now()
        response = self.login()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(set(response.data), {"token", "expires_at", "user"})
        self.assertEqual(response.data["user"], {"id": self.scanner.pk, "username": self.scanner.username})
        token = response.data["token"]
        self.assertEqual(len(token), 64)
        stored = get_token_model().objects.get(user=self.scanner)
        self.assertEqual(stored.digest, hash_token(token))
        self.assertNotEqual(stored.digest, token)
        self.assertEqual(stored.token_key, token[:15])
        self.assertGreater(stored.expiry, before + timedelta(minutes=29))
        self.assertLessEqual(stored.expiry, timezone.now() + timedelta(minutes=30))
        self.assertIn("no-store", response["Cache-Control"])
        self.assertNotIn(PASSWORD, str(response.data))
        self.assertNotIn("sessionid", response.cookies)
        self.login_gate.assert_called_once()

    def test_login_bad_missing_and_inactive_credentials_have_generic_401(self):
        inactive = get_user_model().objects.create_user(username="inactive", password=PASSWORD, is_active=False)
        inactive.groups.add(self.group)
        details = []
        for username, password in (("scanner-one", "Incorrect!!99-Password"), ("unknown", PASSWORD), ("inactive", PASSWORD)):
            response = self.login(username, password)
            self.assertEqual(response.status_code, 401)
            self.assertEqual(response["WWW-Authenticate"], "Bearer")
            self.assertIn("no-store", response["Cache-Control"])
            details.append(str(response.data["detail"]))
        self.assertEqual(len(set(details)), 1)
        self.assertFalse(get_token_model().objects.exists())

    def test_no_public_registration_or_basic_login(self):
        response = self.client.post("/api/v1/auth/register/", {}, format="json")
        self.assertEqual(response.status_code, 404)
        self.client.credentials(HTTP_AUTHORIZATION="Basic dGVzdDp0ZXN0")
        response = self.client.post("/api/v1/auth/login/", {}, format="json")
        self.assertEqual(response.status_code, 401)
        self.assertFalse(get_token_model().objects.exists())

    def test_login_rate_guard_runs_before_password_authentication(self):
        self.login_gate.side_effect = Throttled(wait=60)
        with patch("access_control.views.authenticate") as authenticate:
            response = self.login()
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response["Retry-After"], "60")
        authenticate.assert_not_called()
        self.assertFalse(get_token_model().objects.exists())

    def test_login_redis_outage_fails_closed_before_password_hashing(self):
        self.login_gate.side_effect = SecurityBackendUnavailable()
        with patch("access_control.views.authenticate") as authenticate:
            response = self.login()
        self.assertEqual(response.status_code, 503)
        authenticate.assert_not_called()
        self.assertFalse(get_token_model().objects.exists())

    def test_invalid_login_shapes_are_bounded_and_do_not_hash_password(self):
        for body in ({"username": 123, "password": PASSWORD}, {"username": "scanner-one", "password": 123},
                     {"username": "scanner-one", "password": "short"},
                     {"username": "scanner-one", "password": "a" * 1025}):
            with self.subTest(body_keys=list(body)), patch("access_control.views.authenticate") as authenticate:
                response = self.client.post("/api/v1/auth/login/", body, format="json")
                self.assertEqual(response.status_code, 401)
                authenticate.assert_not_called()
        self.assertEqual(self.login_gate.call_count, 4)

    def test_valid_but_unapproved_user_cannot_obtain_token(self):
        response = self.login("unapproved")
        self.assertEqual(response.status_code, 403)
        self.assertFalse(get_token_model().objects.exists())

    def test_missing_and_malformed_tokens_are_rejected_without_redis(self):
        for authorization in (None, "Bearer short", "Bearer", "Basic dGVzdDp0ZXN0", "Bearer a b", "Bearer " + "g" * 64):
            self.client.credentials(**({"HTTP_AUTHORIZATION": authorization} if authorization else {}))
            self.assertEqual(self.protected("/api/v1/scan/").status_code, 401)
        self.token_gate.assert_not_called()

    def test_valid_looking_bearer_guard_precedes_database_verification(self):
        self.client.credentials(HTTP_AUTHORIZATION="Bearer " + "0" * 64)
        self.token_gate.side_effect = SecurityBackendUnavailable()
        self.assertEqual(self.protected("/api/v1/scan/").status_code, 503)
        self.token_gate.assert_called_once()

    def test_me_rejects_unknown_token_before_database_when_shared_gate_is_unavailable(self):
        self.client.credentials(HTTP_AUTHORIZATION="Bearer " + "0" * 64)
        self.token_gate.side_effect = SecurityBackendUnavailable()
        response = self.client.get("/api/v1/auth/me/")
        self.assertEqual(response.status_code, 503)
        self.token_gate.assert_called_once()
        self.session_gate.assert_not_called()

    def test_authenticated_scanner_can_use_protected_route_and_me(self):
        _, token = self.credential()
        self.assertEqual(self.protected().status_code, 200)
        response = self.client.get("/api/v1/auth/me/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["user"]["id"], self.scanner.pk)
        self.assertEqual(set(response.data), {"user", "expires_at"})
        self.assertIn("no-store", response["Cache-Control"])
        self.assertNotIn(token, str(response.data))
        self.session_gate.assert_called_once()

    def test_me_has_independent_read_limit(self):
        self.credential()
        self.session_gate.side_effect = Throttled(wait=30)
        response = self.client.get("/api/v1/auth/me/")
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response["Retry-After"], "30")
        self.login_gate.assert_not_called()

    def test_expired_and_permanent_tokens_are_rejected(self):
        for expiry in (timedelta(seconds=-1), None, timedelta(hours=2)):
            self.credential(expiry=expiry)
            self.assertEqual(self.protected().status_code, 401)
        self.assertFalse(get_token_model().objects.exists())

    def test_token_revocation_is_immediate(self):
        instance, _ = self.credential()
        self.assertEqual(self.protected().status_code, 200)
        instance.delete()
        self.assertEqual(self.protected().status_code, 401)

    def test_inactive_user_and_group_removal_revoke_scan_access(self):
        self.credential()
        self.scanner.groups.remove(self.group)
        self.assertEqual(self.protected().status_code, 403)
        self.scanner.groups.add(self.group)
        get_user_model().objects.filter(pk=self.scanner.pk).update(is_active=False)
        self.assertEqual(self.protected().status_code, 401)

    def test_logout_revokes_only_current_token_even_if_redis_unavailable(self):
        first, _ = self.credential()
        second, _ = self.credential()
        self.login_gate.side_effect = SecurityBackendUnavailable()
        self.session_gate.side_effect = SecurityBackendUnavailable()
        self.token_gate.side_effect = SecurityBackendUnavailable()
        response = self.client.post("/api/v1/auth/logout/", {}, format="json")
        self.assertEqual(response.status_code, 204)
        self.assertTrue(get_token_model().objects.filter(pk=first.pk).exists())
        self.assertFalse(get_token_model().objects.filter(pk=second.pk).exists())
        self.assertEqual(self.protected().status_code, 401)
        self.login_gate.assert_not_called()
        self.session_gate.assert_not_called()
        self.token_gate.assert_not_called()

    def test_user_with_removed_group_can_still_logout(self):
        instance, _ = self.credential()
        self.scanner.groups.remove(self.group)
        self.assertEqual(self.protected().status_code, 403)
        self.assertEqual(self.client.post("/api/v1/auth/logout/", {}, format="json").status_code, 204)
        self.assertFalse(get_token_model().objects.filter(pk=instance.pk).exists())

    def test_logout_all_revokes_every_device(self):
        first, _ = self.credential()
        second, _ = self.credential()
        self.assertEqual(self.client.post("/api/v1/auth/logout-all/", {}, format="json").status_code, 204)
        self.assertFalse(get_token_model().objects.filter(pk__in=(first.pk, second.pk)).exists())

    def test_three_active_token_limit_and_expired_token_pruning(self):
        self.credential(expiry=timedelta(seconds=-1))
        for _ in range(3):
            self.assertEqual(self.login().status_code, 200)
        response = self.login()
        self.assertEqual(response.status_code, 429)
        self.assertGreater(int(response["Retry-After"]), 0)
        self.assertLessEqual(int(response["Retry-After"]), 1800)
        self.assertEqual(get_token_model().objects.filter(user=self.scanner).count(), 3)

    def test_password_change_deletes_existing_tokens(self):
        self.credential()
        self.scanner.set_password("Changed!!99-Different-Secret")
        self.scanner.save(update_fields=("password",))
        self.assertFalse(get_token_model().objects.filter(user=self.scanner).exists())
        self.assertEqual(self.protected().status_code, 401)

    def test_password_reset_between_authentication_and_locked_issuance_rejects_stale_password(self):
        stale_authenticated_user = get_user_model().objects.get(pk=self.scanner.pk)
        fresh_user = get_user_model().objects.get(pk=self.scanner.pk)
        fresh_user.set_password("Reset!!52-New-Account-Password")
        fresh_user.save(update_fields=("password",))
        with patch("access_control.views.authenticate", return_value=stale_authenticated_user):
            response = self.login()
        self.assertEqual(response.status_code, 401)
        self.assertEqual(str(response.data["detail"]), "아이디 또는 비밀번호를 확인하세요.")
        self.assertFalse(get_token_model().objects.exists())

    def test_profile_only_save_does_not_revoke_token_for_unsaved_password_change(self):
        instance, _ = self.credential()
        original_hash = self.scanner.password
        self.scanner.set_password("Unsaved!!32-Password-Value")
        self.scanner.last_name = "Updated"
        self.scanner.save(update_fields=("last_name",))
        self.scanner.refresh_from_db()
        self.assertEqual(self.scanner.password, original_hash)
        self.assertTrue(get_token_model().objects.filter(pk=instance.pk).exists())
        self.assertEqual(self.protected().status_code, 200)

    def test_auto_refresh_cannot_extend_a_token(self):
        instance, _ = self.credential(expiry=timedelta(minutes=10))
        original_expiry = instance.expiry
        with override_settings(REST_KNOX={**settings.REST_KNOX, "AUTO_REFRESH": True}):
            self.assertEqual(self.protected().status_code, 200)
        instance.refresh_from_db()
        self.assertEqual(instance.expiry, original_expiry)

    def test_database_failure_does_not_expose_exception_or_credentials(self):
        with patch("access_control.views.authenticate", side_effect=OperationalError("private-db-diagnostic")):
            response = self.login()
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("private-db-diagnostic", str(response.data))
        self.assertNotIn(PASSWORD, str(response.data))

    def test_group_lookup_failure_is_unavailable_and_never_grants_access(self):
        self.credential()
        with patch("access_control.permissions.scanner_group_name", side_effect=OperationalError("private-group-diagnostic")):
            response = self.protected()
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("private-group-diagnostic", str(response.data))

    def test_token_is_expired_at_exact_expiry_boundary(self):
        instance, _ = self.credential(expiry=timedelta(minutes=10))
        with patch("access_control.authentication.timezone.now", return_value=instance.expiry):
            response = self.protected()
        self.assertEqual(response.status_code, 401)
        self.assertFalse(get_token_model().objects.filter(pk=instance.pk).exists())

    def test_provisioning_command_creates_least_privilege_account_without_printing_password(self):
        output = StringIO()
        with patch("access_control.management.commands.create_scanner.getpass", side_effect=[PASSWORD, PASSWORD]):
            call_command("create_scanner", "new-scanner", stdout=output)
        user = get_user_model().objects.get(username="new-scanner")
        self.assertTrue(can_scan(user))
        self.assertFalse(user.is_staff)
        self.assertFalse(user.is_superuser)
        self.assertTrue(user.check_password(PASSWORD))
        self.assertNotIn(PASSWORD, output.getvalue())

    def test_provisioning_rejects_short_password_and_existing_account(self):
        with patch("access_control.management.commands.create_scanner.getpass", side_effect=["short", "short"]):
            with self.assertRaises(CommandError):
                call_command("create_scanner", "short-password")
        self.assertFalse(get_user_model().objects.filter(username="short-password").exists())
        with patch("access_control.management.commands.create_scanner.getpass") as prompt:
            with self.assertRaises(CommandError):
                call_command("create_scanner", "scanner-one")
            prompt.assert_not_called()

    def test_revoke_command_removes_tokens_and_grant_without_deleting_account(self):
        self.credential()
        call_command("revoke_scanner", "scanner-one", stdout=StringIO())
        self.scanner.refresh_from_db()
        self.assertTrue(self.scanner.is_active)
        self.assertFalse(can_scan(self.scanner))
        self.assertFalse(get_token_model().objects.filter(user=self.scanner).exists())

    def test_revoke_command_disable_is_explicit(self):
        self.credential()
        call_command("revoke_scanner", "scanner-one", disable=True, stdout=StringIO())
        self.scanner.refresh_from_db()
        self.assertFalse(self.scanner.is_active)
        self.assertTrue(get_user_model().objects.filter(pk=self.scanner.pk).exists())
