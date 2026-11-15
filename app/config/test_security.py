"""Deployment boundaries: hostile headers, bounded input and real API auth."""
import io
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock, patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.http import JsonResponse
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings
from knox.models import AuthToken
from rest_framework.test import APIClient

from .environment import secret
from .middleware import ApiBodyLimitMiddleware, PrivateApiResponseMiddleware, TrustedProxyHeadersMiddleware


class ProxyAndBodyTests(SimpleTestCase):
    def setUp(self):
        self.factory = RequestFactory()

    def proxy(self, peer, proto='https', forwarded='203.0.113.23'):
        request = self.factory.get('/api/v1/health/live/', REMOTE_ADDR=peer,
            HTTP_X_FORWARDED_PROTO=proto, HTTP_X_FORWARDED_FOR=forwarded,
            HTTP_X_FORWARDED_HOST='attacker.invalid')
        result = TrustedProxyHeadersMiddleware(lambda req: JsonResponse({
            'secure': req.is_secure(), 'forwarded': req.META.get('HTTP_X_FORWARDED_FOR'),
            'host': req.META.get('HTTP_X_FORWARDED_HOST')}))(request)
        import json
        return json.loads(result.content)

    @override_settings(WOOWANG_TRUSTED_PROXY_CIDRS=['172.31.0.1/32'])
    def test_untrusted_forwarded_headers_cannot_forge_https_or_client(self):
        self.assertEqual(self.proxy('198.51.100.9'), {'secure': False, 'forwarded': None, 'host': None})

    @override_settings(WOOWANG_TRUSTED_PROXY_CIDRS=['172.31.0.1/32'])
    def test_trusted_exact_peer_preserves_single_client_and_https(self):
        self.assertEqual(self.proxy('172.31.0.1'), {'secure': True, 'forwarded': '203.0.113.23', 'host': None})

    @override_settings(WOOWANG_TRUSTED_PROXY_CIDRS=['172.31.0.1/32'])
    def test_trusted_proxy_still_rejects_header_chains_and_invalid_proto(self):
        self.assertEqual(self.proxy('172.31.0.1', 'https,http', '203.0.113.23, 192.0.2.7'),
                         {'secure': False, 'forwarded': None, 'host': None})

    @override_settings(WOOWANG_TRUSTED_PROXY_CIDRS=[])
    def test_missing_or_invalid_peer_does_not_trust_headers(self):
        self.assertFalse(self.proxy('not-an-ip')['secure'])

    @override_settings(WOOWANG_MAX_BODY_BYTES=4096)
    def test_oversized_body_never_reaches_auth_or_scan(self):
        endpoint = Mock(return_value=JsonResponse({'unexpected': True}))
        request = self.factory.post('/api/v1/scan/', b'x' * 4097, content_type='application/json')
        response = ApiBodyLimitMiddleware(endpoint)(request)
        self.assertEqual(response.status_code, 413)
        endpoint.assert_not_called()

    @override_settings(WOOWANG_MAX_BODY_BYTES=4096)
    def test_stream_is_bounded_even_without_declared_length(self):
        endpoint = Mock(return_value=JsonResponse({'unexpected': True}))
        request = self.factory.post('/api/v1/scan/', b'', content_type='application/json')
        request.META['CONTENT_LENGTH'] = ''
        request._stream = io.BytesIO(b'x' * 4097)
        response = ApiBodyLimitMiddleware(endpoint)(request)
        self.assertEqual(response.status_code, 413)
        endpoint.assert_not_called()

    @override_settings(WOOWANG_MAX_BODY_BYTES=4096)
    def test_bounded_body_is_available_to_downstream_parser(self):
        request = self.factory.post('/api/v1/scan/', b'{"url":"https://example.com"}', content_type='application/json')
        response = ApiBodyLimitMiddleware(lambda req: JsonResponse({'readable': req.body.decode()}))(request)
        self.assertIn(b'https://example.com', response.content)

    def test_api_failures_cannot_be_shared_cached(self):
        request = self.factory.post('/api/v1/scan/', b'{}', content_type='application/json')
        response = PrivateApiResponseMiddleware(lambda req: JsonResponse({'detail': 'denied'}, status=401))(request)
        self.assertEqual(response['Cache-Control'], 'private, no-store')
        self.assertIn('Authorization', response['Vary'])

    def test_missing_secret_error_does_not_include_secret_values(self):
        with patch.dict(os.environ, {'TEST_KEY': 'synthetic-value', 'TEST_KEY_FILE': '/unreadable'}, clear=False):
            from django.core.exceptions import ImproperlyConfigured
            with self.assertRaises(ImproperlyConfigured) as result:
                secret('TEST_KEY')
            self.assertNotIn('synthetic-value', str(result.exception))

    def test_production_refuses_missing_secret_in_clean_process(self):
        config_path = str(Path(__file__).resolve().parent.parent)
        env = {'PATH': os.environ.get('PATH', ''), 'PYTHONPATH': config_path,
               'DJANGO_SETTINGS_MODULE': 'config.settings', 'WOOWANG_PRODUCTION': '1'}
        process = subprocess.run([sys.executable, '-c',
            'from django.conf import settings; print(settings.DEBUG)'],
            cwd=config_path, env=env, capture_output=True, text=True, timeout=10)
        self.assertNotEqual(process.returncode, 0)
        self.assertIn('DJANGO_SECRET_KEY is required', process.stderr)


@override_settings(ALLOWED_HOSTS=['testserver'])
class ActualScanBoundaryTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.user = get_user_model().objects.create_user('boundary-user', password='Synthetic-test-password-2468!')

    @patch('scan.views.run_scan')
    def test_no_bearer_is_401_before_any_paid_call(self, scan):
        response = self.client.post('/api/v1/scan/', {'url': 'https://example.com'}, format='json')
        self.assertEqual(response.status_code, 401)
        self.assertIn('Bearer', response['WWW-Authenticate'])
        scan.assert_not_called()

    @patch('scan.views.run_scan')
    def test_session_cookie_and_cors_origin_do_not_grant_scan_access(self, scan):
        self.user.groups.add(Group.objects.get_or_create(name='woowang-scanners')[0])
        self.client.force_login(self.user)
        response = self.client.post('/api/v1/scan/', {'url': 'https://example.com'}, format='json',
                                    HTTP_ORIGIN='chrome-extension://' + 'a' * 32)
        self.assertEqual(response.status_code, 401)
        scan.assert_not_called()

    @patch('access_control.authentication.token_auth_guard')
    @patch('scan.views.run_scan')
    def test_valid_token_without_scanner_role_is_403(self, scan, _guard):
        _, token = AuthToken.objects.create(self.user)
        response = self.client.post('/api/v1/scan/', {'url': 'https://example.com'}, format='json',
                                    HTTP_AUTHORIZATION='Bearer ' + token)
        self.assertEqual(response.status_code, 403)
        scan.assert_not_called()

    @override_settings(WOOWANG_REDIS_URL='', WOOWANG_REDIS_PASSWORD='', WOOWANG_REDIS_PASSWORD_FILE='')
    @patch('scan.views.run_scan')
    def test_security_store_missing_is_503_and_never_falls_open(self, scan):
        self.user.groups.add(Group.objects.get_or_create(name='woowang-scanners')[0])
        _, token = AuthToken.objects.create(self.user)
        response = self.client.post('/api/v1/scan/', {'url': 'https://example.com'}, format='json',
                                    HTTP_AUTHORIZATION='Bearer ' + token)
        self.assertEqual(response.status_code, 503)
        scan.assert_not_called()
