from django.contrib.auth import get_user_model
from django.db import transaction
from django.core.management.base import BaseCommand, CommandError
from knox.models import get_token_model

from access_control.permissions import scanner_group_name


class Command(BaseCommand):
    help = "사용자의 모든 우왕톤 토큰과 검사 권한을 폐기합니다. 데이터와 계정은 삭제하지 않습니다."

    def add_arguments(self, parser):
        parser.add_argument("username")
        parser.add_argument("--disable", action="store_true", help="계정도 비활성화합니다.")

    def handle(self, *args, **options):
        User = get_user_model()
        try:
            with transaction.atomic():
                user = User.objects.select_for_update().get(**{User.USERNAME_FIELD: options["username"]})
                get_token_model().objects.filter(user=user).delete()
                user.groups.remove(*user.groups.filter(name=scanner_group_name()))
                if options["disable"]:
                    user.is_active = False
                    user.save(update_fields=("is_active",))
        except User.DoesNotExist:
            raise CommandError("해당 계정을 찾지 못했습니다.") from None
        self.stdout.write(self.style.SUCCESS(f"우왕톤 토큰과 검사 권한 폐기 완료: {user.get_username()}"))
