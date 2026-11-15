from django.conf import settings
from django.db import DatabaseError
from rest_framework.permissions import BasePermission

from .demo import DEMO_GROUP_NAME, demo_active, is_demo_user


def scanner_group_name():
    return getattr(settings, "WOOWANG_SCANNER_GROUP", "woowang-scanners")


def can_scan(user):
    """Recheck current group membership; a browser cannot supply this grant."""
    try:
        if is_demo_user(user):
            return bool(
                user.is_active and demo_active()
                and user.groups.filter(name=DEMO_GROUP_NAME).exists()
                and user.groups.filter(name=scanner_group_name()).exists()
            )
        return bool(
            user and user.is_authenticated and user.is_active
            and user.groups.filter(name=scanner_group_name()).exists()
        )
    except DatabaseError:
        from .authentication import AuthenticationBackendUnavailable
        raise AuthenticationBackendUnavailable() from None


class CanScan(BasePermission):
    message = "우왕톤 검사 권한이 없는 계정입니다. 관리자에게 문의하세요."

    def has_permission(self, request, view):
        return can_scan(request.user)
