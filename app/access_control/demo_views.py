from datetime import timedelta
from math import ceil

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.db import DatabaseError, transaction
from django.db.models import Q
from django.utils import timezone
from knox.models import get_token_model
from knox.settings import knox_settings
from rest_framework.exceptions import PermissionDenied, Throttled, ValidationError
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.serializers import DateTimeField

from .authentication import AuthenticationBackendUnavailable
from .demo import DEMO_GROUP_NAME, DEMO_USER_PREFIX, demo_deadline, demo_state, device_username, device_uuid
from .limits import auth_guard
from .permissions import scanner_group_name
from .serializers import user_identity
from .views import PrivateAuthView


class DemoView(PrivateAuthView):
    authentication_classes = ()
    permission_classes = (AllowAny,)
    http_method_names = ("get", "post", "options")

    def get(self, request):
        return Response(demo_state())

    def post(self, request):
        state = demo_state()
        if not state["enabled"]:
            raise PermissionDenied("시연 접속이 꺼져 있거나 사용 기간이 끝났습니다.")
        supplied = request.data
        device_id = device_uuid(supplied.get("device_id") if isinstance(supplied, dict) else None)
        if device_id is None:
            raise ValidationError({"device_id": "UUIDv4 형식의 설치 식별자가 필요합니다."})
        username = device_username(device_id)
        # No account lookup, creation or token hashing before the shared gate.
        # The bucket receives a pseudonym; the raw installation UUID is not kept.
        auth_guard(request, "demo:" + username)
        User = get_user_model()
        try:
            with transaction.atomic():
                # One common PostgreSQL row serializes every enrollment, so two
                # distinct UUIDs cannot both claim the last available position.
                marker, _ = Group.objects.get_or_create(name=DEMO_GROUP_NAME)
                marker = Group.objects.select_for_update().get(pk=marker.pk)
                user = User.objects.select_for_update().filter(username=username).first()
                state = demo_state()
                if not state["enabled"]:
                    raise PermissionDenied("시연 접속이 꺼져 있거나 사용 기간이 끝났습니다.")
                if user is None:
                    enrolled = User.objects.filter(
                        Q(username__startswith=DEMO_USER_PREFIX) | Q(groups=marker)
                    ).distinct().count()
                    if enrolled >= state["max_devices"]:
                        raise Throttled(wait=self._window_wait(), detail="시연에 등록할 수 있는 기기 수를 초과했습니다.")
                    user = User(username=username, is_active=True, is_staff=False, is_superuser=False)
                    user.set_unusable_password()
                    user.save()
                    scanner, _ = Group.objects.get_or_create(name=scanner_group_name())
                    user.groups.add(marker, scanner)
                else:
                    grants = set(user.groups.filter(
                        name__in=(DEMO_GROUP_NAME, scanner_group_name())
                    ).values_list("name", flat=True))
                    if (not user.is_active or user.is_staff or user.is_superuser or user.has_usable_password()
                            or grants != {DEMO_GROUP_NAME, scanner_group_name()}):
                        raise PermissionDenied("이 기기의 시연 접속 권한이 취소됐습니다. 관리자에게 문의하세요.")
                tokens = get_token_model().objects.filter(user=user)
                tokens.filter(Q(expiry__lte=timezone.now()) | Q(expiry__isnull=True)).delete()
                configured = knox_settings.TOKEN_LIMIT_PER_USER
                limit = configured if type(configured) is int and 1 <= configured <= 3 else 3
                expiries = list(tokens.order_by("expiry").values_list("expiry", flat=True)[:limit])
                if len(expiries) >= limit:
                    raise Throttled(wait=max(1, ceil((expiries[0] - timezone.now()).total_seconds())),
                                    detail="기기의 유효한 접속 토큰 수를 초과했습니다. 잠시 후 다시 시도하세요.")
                deadline = demo_deadline()
                remaining = deadline - timezone.now()
                configured_ttl = knox_settings.TOKEN_TTL
                if not isinstance(configured_ttl, timedelta) or not timedelta() < configured_ttl <= timedelta(minutes=30):
                    raise AuthenticationBackendUnavailable()
                if remaining <= timedelta():
                    raise PermissionDenied("시연 사용 기간이 끝났습니다.")
                instance, token = get_token_model().objects.create(user=user, expiry=min(configured_ttl, remaining))
                # Knox computes relative expiry internally after token hashing.
                # Clamp its persisted timestamp to the absolute deadline too.
                if instance.expiry > deadline:
                    instance.expiry = deadline
                    instance.save(update_fields=("expiry",))
        except DatabaseError:
            raise AuthenticationBackendUnavailable() from None
        return Response({
            "token": token,
            "expires_at": DateTimeField(format="iso-8601").to_representation(instance.expiry),
            "user": user_identity(user),
            "mode": "demo",
            "demo_expires_at": DateTimeField(format="iso-8601").to_representation(deadline),
        })

    @staticmethod
    def _window_wait():
        return max(1, ceil((demo_deadline() - timezone.now()).total_seconds()))
