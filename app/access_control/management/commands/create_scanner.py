from getpass import getpass

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import IntegrityError, transaction

from access_control.permissions import scanner_group_name


class Command(BaseCommand):
    help = "관리자가 우왕톤 검사 전용 계정을 발급합니다. 비밀번호는 터미널에서만 입력합니다."

    def add_arguments(self, parser):
        parser.add_argument("username")

    def handle(self, *args, **options):
        username = options["username"].strip()
        User = get_user_model()
        if not username or len(username) > 150:
            raise CommandError("사용자 이름은 1~150자여야 합니다.")
        if User.objects.filter(**{User.USERNAME_FIELD: username}).exists():
            raise CommandError("이미 존재하는 계정입니다. 기존 계정은 변경하지 않았습니다.")
        password = getpass("새 비밀번호 (12자 이상, 화면에 표시되지 않음): ")
        confirm = getpass("새 비밀번호 확인: ")
        if password != confirm:
            raise CommandError("비밀번호 확인이 일치하지 않습니다.")
        if not 12 <= len(password) <= 1024:
            raise CommandError("비밀번호는 12~1024자여야 합니다.")
        user = User(**{User.USERNAME_FIELD: username}, is_active=True, is_staff=False, is_superuser=False)
        try:
            validate_password(password, user=user)
            user.set_password(password)
            user.full_clean()
            with transaction.atomic():
                user.save()
                group, _ = Group.objects.get_or_create(name=scanner_group_name())
                user.groups.add(group)
        except ValidationError as error:
            raise CommandError(" ".join(error.messages)) from None
        except IntegrityError:
            raise CommandError("계정을 생성하지 못했습니다. 사용자 이름의 중복을 확인하세요.") from None
        self.stdout.write(self.style.SUCCESS(f"검사 전용 계정 생성 완료: {user.get_username()}"))

