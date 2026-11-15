from datetime import timedelta
from math import ceil

from django.contrib.auth import authenticate, get_user_model
from django.db import DatabaseError, transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.crypto import constant_time_compare
from knox.models import get_token_model
from knox.settings import knox_settings
from rest_framework.exceptions import AuthenticationFailed, PermissionDenied, Throttled
from rest_framework.parsers import JSONParser
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.serializers import DateTimeField
from rest_framework.views import APIView

from .authentication import AuthenticationBackendUnavailable, BearerTokenAuthentication
from .limits import auth_guard, auth_session_guard
from .permissions import CanScan, can_scan
from .serializers import LoginSerializer, user_identity


class PrivateAuthView(APIView):
    authentication_classes = (BearerTokenAuthentication,)
    permission_classes = (IsAuthenticated,)
    parser_classes = (JSONParser,)
    throttle_classes = ()

    def get_authenticate_header(self, request):
        return "Bearer"

    def finalize_response(self, request, response, *args, **kwargs):
        response = super().finalize_response(request, response, *args, **kwargs)
        response["Cache-Control"] = "no-store, private"
        response["Pragma"] = "no-cache"
        return response


class LoginView(PrivateAuthView):
    authentication_classes = ()
    permission_classes = (AllowAny,)
    http_method_names = ("post", "options")

    def post(self, request):
        supplied = request.data
        username = supplied.get("username", "") if isinstance(supplied, dict) else ""
        # This shared Redis gate runs before validation/password hashing and
        # applies to successes as well as failures. It fails closed on outage.
        auth_guard(request, username)
        serializer = LoginSerializer(data=supplied)
        if not serializer.is_valid():
            raise AuthenticationFailed("아이디 또는 비밀번호를 확인하세요.")
        credentials = serializer.validated_data
        try:
            user = authenticate(
                request=request, username=credentials["username"],
                password=credentials["password"],
            )
            if user is None:
                raise AuthenticationFailed("아이디 또는 비밀번호를 확인하세요.")
            verified_password = user.password
            with transaction.atomic():
                # PostgreSQL row locking serializes token issuance for one user.
                # Recheck active/grant/hash after authenticating, so a revocation
                # or password change cannot be hidden by a stale User instance.
                user = get_user_model().objects.select_for_update().get(pk=user.pk)
                if not user.is_active or not constant_time_compare(user.password, verified_password):
                    raise AuthenticationFailed("아이디 또는 비밀번호를 확인하세요.")
                if not can_scan(user):
                    raise PermissionDenied("우왕톤 검사 권한이 없는 계정입니다.")
                ttl = knox_settings.TOKEN_TTL
                if not isinstance(ttl, timedelta) or not timedelta() < ttl <= timedelta(minutes=30):
                    raise AuthenticationBackendUnavailable()
                configured_limit = knox_settings.TOKEN_LIMIT_PER_USER
                limit = configured_limit if type(configured_limit) is int and 1 <= configured_limit <= 3 else 3
                tokens = get_token_model().objects.filter(user=user)
                tokens.filter(Q(expiry__lte=timezone.now()) | Q(expiry__isnull=True)).delete()
                active_expiries = list(tokens.filter(expiry__gt=timezone.now())
                                       .order_by("expiry").values_list("expiry", flat=True)[:limit])
                if len(active_expiries) >= limit:
                    wait = max(1, ceil((active_expiries[0] - timezone.now()).total_seconds()))
                    raise Throttled(
                        wait=wait,
                        detail="로그인 가능한 기기 수를 초과했습니다. 기존 기기에서 로그아웃하거나 관리자에게 토큰 폐기를 요청하세요.",
                    )
                instance, token = get_token_model().objects.create(user=user, expiry=ttl)
        except get_user_model().DoesNotExist:
            raise AuthenticationFailed("아이디 또는 비밀번호를 확인하세요.") from None
        except DatabaseError:
            raise AuthenticationBackendUnavailable() from None
        return Response({
            "token": token,
            "expires_at": DateTimeField(format="iso-8601").to_representation(instance.expiry),
            "user": user_identity(user),
        })


class MeView(PrivateAuthView):
    permission_classes = (CanScan,)
    http_method_names = ("get", "options")

    def get(self, request):
        auth_session_guard(request)
        return Response({
            "user": user_identity(request.user),
            "expires_at": DateTimeField(format="iso-8601").to_representation(request.auth.expiry),
        })


class LogoutView(PrivateAuthView):
    http_method_names = ("post", "options")

    def post(self, request):
        # Revocation must remain possible when Redis is down or a login quota
        # has been exhausted. This is authenticated, cheap DB deletion only.
        try:
            request.auth.delete()
        except DatabaseError:
            raise AuthenticationBackendUnavailable() from None
        return Response(status=204)


class LogoutAllView(PrivateAuthView):
    http_method_names = ("post", "options")

    def post(self, request):
        try:
            get_token_model().objects.filter(user=request.user).delete()
        except DatabaseError:
            raise AuthenticationBackendUnavailable() from None
        return Response(status=204)
