"""Bounded demonstration access; a browser UUID is a label, not hardware proof.

Only the server may enable this enrollment window.  The device pseudonym is
stable under one server secret and does not store the browser UUID itself.
Removing an account's role never makes enrollment restore that role.
"""

from datetime import datetime
import hashlib
import hmac
from uuid import UUID, RFC_4122

from django.conf import settings
from django.db import DatabaseError
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework.serializers import DateTimeField


DEMO_GROUP_NAME = "woowang-demo"
DEMO_USER_PREFIX = "woowang-demo-"


def demo_deadline():
    value = getattr(settings, "WOOWANG_DEMO_EXPIRES_AT", "")
    if isinstance(value, str):
        try:
            value = parse_datetime(value)
        except (ValueError, TypeError, OverflowError):
            return None
    if not isinstance(value, datetime) or timezone.is_naive(value):
        return None
    return value


def _count(name, default, maximum):
    value = getattr(settings, name, default)
    return value if type(value) is int and 1 <= value <= maximum else default


def demo_state():
    """Public, cheap metadata: no database access and no credential material."""
    deadline = demo_deadline()
    configured = getattr(settings, "WOOWANG_DEMO_ENABLED", False) is True
    if not configured or deadline is None:
        reason = "disabled"
    elif deadline <= timezone.now():
        reason = "expired"
    else:
        reason = "active"
    return {
        "enabled": reason == "active",
        "reason": reason,
        "expires_at": DateTimeField(format="iso-8601").to_representation(deadline) if deadline else None,
        "max_devices": _count("WOOWANG_DEMO_MAX_DEVICES", 20, 100),
        "daily_limit": _count("WOOWANG_DEMO_DAILY_LIMIT", 100, 1000),
    }


def demo_active():
    return demo_state()["enabled"]


def is_demo_user(user):
    if not user or not getattr(user, "is_authenticated", False):
        return False
    username = getattr(user, "username", "")
    if isinstance(username, str) and username.startswith(DEMO_USER_PREFIX):
        return True
    groups = getattr(user, "groups", None)
    if groups is None:
        return False
    try:
        return groups.filter(name=DEMO_GROUP_NAME).exists()
    except DatabaseError:
        from .authentication import AuthenticationBackendUnavailable
        raise AuthenticationBackendUnavailable() from None


def device_uuid(value):
    """Accept canonical UUIDv4 strings only, with a bounded input shape."""
    if not isinstance(value, str) or len(value) != 36:
        return None
    try:
        parsed = UUID(value)
    except (ValueError, AttributeError):
        return None
    if parsed.version != 4 or parsed.variant != RFC_4122 or str(parsed) != value.lower():
        return None
    return parsed


def device_username(device_id):
    secret = getattr(settings, "SECRET_KEY", "")
    if not isinstance(secret, str) or not secret:
        from .authentication import AuthenticationBackendUnavailable
        raise AuthenticationBackendUnavailable()
    digest = hmac.new(secret.encode(), ("woowang-demo-device-v1:" + str(device_id)).encode(), hashlib.sha256).hexdigest()
    return DEMO_USER_PREFIX + digest
