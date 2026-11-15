"""Test-only authenticated scanner setup for source/risk regression cases.

Production authentication, account revocation and quotas are exercised by the
access_control suites. These tests isolate the existing scan/scoring behavior.
"""
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.conf import settings


def authenticate_scan_client(case, client):
    groups = Mock()
    groups.filter.side_effect = lambda **query: SimpleNamespace(
        exists=lambda: query.get("name") == settings.WOOWANG_SCANNER_GROUP,
    )
    user = SimpleNamespace(is_authenticated=True, is_active=True, pk=25,
                           username="source-regression", groups=groups)
    client.force_authenticate(user=user)
    guard = patch("scan.views.scan_guard", side_effect=lambda request: nullcontext())
    guard.start()
    case.addCleanup(guard.stop)
    return user
