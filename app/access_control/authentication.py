import binascii
from datetime import timedelta
import re

from django.db import DatabaseError
from django.utils import timezone
from knox.auth import TokenAuthentication
from knox.settings import knox_settings
from rest_framework.exceptions import APIException, AuthenticationFailed
from rest_framework.authentication import get_authorization_header

from .limits import token_auth_guard


class AuthenticationBackendUnavailable(APIException):
    status_code = 503
    default_detail = "인증 저장소를 사용할 수 없습니다. 잠시 후 다시 시도하세요."
    default_code = "authentication_unavailable"


class BearerTokenAuthentication(TokenAuthentication):
    """Knox hashes only, finite lifetime, and no implicit session renewal."""

    def authenticate_header(self, request):
        return "Bearer"

    def authenticate(self, request):
        try:
            auth = get_authorization_header(request).split()
            if (request.path_info in {"/api/v1/scan/", "/api/v1/auth/me/"} and len(auth) == 2
                    and auth[0].lower() == b"bearer" and self._valid_credential(auth[1])):
                token_auth_guard(request)
            return super().authenticate(request)
        except DatabaseError:
            raise AuthenticationBackendUnavailable() from None
        except UnicodeError:
            raise AuthenticationFailed("유효하지 않은 인증 토큰입니다.") from None

    def _valid_credential(self, token):
        try:
            value = token.decode("ascii")
        except (UnicodeDecodeError, AttributeError):
            return False
        prefix = knox_settings.TOKEN_PREFIX
        length = knox_settings.AUTH_TOKEN_CHARACTER_LENGTH
        # Checking before querying also bounds malformed/header abuse. Knox
        # creates random hex credentials; no password or JWT goes into this path.
        return (isinstance(prefix, str) and type(length) is int and 64 <= length <= 128
                and len(value) == len(prefix) + length
                and value.startswith(prefix)
                and re.fullmatch(r"[0-9a-f]+", value[len(prefix):]) is not None)

    def authenticate_credentials(self, token):
        if not self._valid_credential(token):
            raise AuthenticationFailed("유효하지 않은 인증 토큰입니다.")
        try:
            return super().authenticate_credentials(token)
        except (UnicodeDecodeError, binascii.Error, TypeError):
            raise AuthenticationFailed("유효하지 않은 인증 토큰입니다.") from None

    def renew_token(self, auth_token):
        # This deployment deliberately requires password reauthentication.
        # Keep that property even if Knox's AUTO_REFRESH is misconfigured.
        return None

    def validate_user(self, auth_token):
        now = timezone.now()
        if (auth_token.expiry is None or auth_token.expiry <= now
                or auth_token.expiry > auth_token.created + timedelta(minutes=30)):
            auth_token.delete()
            raise AuthenticationFailed("만료되었거나 유효하지 않은 인증 토큰입니다.")
        return super().validate_user(auth_token)
