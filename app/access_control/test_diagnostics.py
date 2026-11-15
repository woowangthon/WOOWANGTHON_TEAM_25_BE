from io import StringIO
from unittest.mock import Mock, patch

import requests
from django.core.management import call_command, CommandError
from django.test import SimpleTestCase


class NtsDiagnosticsTests(SimpleTestCase):
    key = "SYNTHETIC-SECRET-DO-NOT-PRINT"

    def run_command(self, response=None, error=None, number="2208203650", key=None):
        output = StringIO()
        key = self.key if key is None else key
        with (patch("external_api.nts.client.nts_api", key),
              patch("access_control.management.commands.diagnose_nts.requests.post",
                    return_value=response, side_effect=error) as post):
            call_command("diagnose_nts", number, stdout=output)
        text = output.getvalue()
        self.assertNotIn(self.key, text)
        self.assertNotIn("serviceKey=", text)
        self.assertNotIn("https://", text)
        return text, post

    def test_fresh_success_has_only_safe_status_fields(self):
        response = Mock(status_code=200)
        response.json.return_value = {"status_code": "OK", "data": [
            {"b_stt_cd": "01", "tax_type": "일반과세자", "secret": self.key}
        ]}
        text, post = self.run_command(response)
        self.assertIn("NTS_HTTP: 200", text)
        self.assertIn("NTS_API_CODE: OK", text)
        self.assertIn("NTS_BUSINESS_STATUS: ACTIVE", text)
        self.assertIn("NTS_DATA_COUNT: 1", text)
        self.assertEqual(post.call_args.kwargs["json"], {"b_no": ["2208203650"]})
        self.assertEqual(post.call_count, 1)

    def test_auth_error_does_not_echo_response_key_or_message(self):
        response = Mock(status_code=401)
        response.json.return_value = {"status_code": "SERVICE_KEY_IS_NOT_REGISTERED_ERROR",
                                      "message": self.key, "request_url": "https://example.com?serviceKey=" + self.key}
        text, _ = self.run_command(response)
        self.assertIn("NTS_HTTP: 401", text)
        self.assertIn("SERVICE_KEY_IS_NOT_REGISTERED_ERROR", text)

    def test_non_json_response_has_no_body_output(self):
        response = Mock(status_code=502)
        response.json.side_effect = ValueError(self.key)
        text, _ = self.run_command(response)
        self.assertIn("NTS_JSON_OBJECT: False", text)
        self.assertIn("NTS_API_CODE: OTHER", text)

    def test_timeout_outputs_only_exception_type(self):
        text, _ = self.run_command(error=requests.Timeout("https://example.com?serviceKey=" + self.key))
        self.assertIn("NTS_NETWORK_ERROR: Timeout", text)

    def test_status_field_cannot_echo_a_credential(self):
        key = "ABCDEF1234567890"
        response = Mock(status_code=400)
        response.json.return_value = {"status_code": "INVALID_" + key,
                                      "data": [{"b_stt_cd": key}]}
        text, _ = self.run_command(response, key=key)
        self.assertNotIn(key, text)
        self.assertIn("NTS_API_CODE: OTHER", text)
        self.assertIn("NTS_BUSINESS_STATUS: UNKNOWN", text)

    def test_unregistered_flag_does_not_require_raw_text_output(self):
        response = Mock(status_code=200)
        response.json.return_value = {"status_code": "OK", "data": [
            {"b_stt_cd": "", "tax_type": "국세청에 등록되지 않은 사업자등록번호입니다."}
        ]}
        text, _ = self.run_command(response)
        self.assertIn("NTS_UNREGISTERED: True", text)
        self.assertNotIn("국세청에", text)

    def test_invalid_number_prevents_network(self):
        with patch("access_control.management.commands.diagnose_nts.requests.post") as post:
            with self.assertRaises(CommandError):
                call_command("diagnose_nts", "invalid")
        post.assert_not_called()

    def test_missing_key_prevents_network(self):
        output = StringIO()
        with (patch("external_api.nts.client.nts_api", ""),
              patch("access_control.management.commands.diagnose_nts.requests.post") as post):
            with self.assertRaises(CommandError):
                call_command("diagnose_nts", "2208203650", stdout=output)
        post.assert_not_called()
        self.assertIn("NTS_KEY_LOADED: False", output.getvalue())
