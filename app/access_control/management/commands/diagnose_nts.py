"""One fresh NTS request with credential-safe diagnostic output."""
import logging
import re

import requests
from django.core.management.base import BaseCommand, CommandError

from external_api.nts import client


class Command(BaseCommand):
    help = "국세청을 한 번 직접 조회해 키를 제외한 상태 코드만 확인합니다."

    def add_arguments(self, parser):
        parser.add_argument("business_number")

    def handle(self, *args, **options):
        supplied = options["business_number"]
        if not re.fullmatch(r"(?:[0-9]{10}|[0-9]{3}-[0-9]{2}-[0-9]{5})", supplied):
            raise CommandError("사업자번호는 숫자10자리 또는 표준 하이픈 형식으로 입력하세요.")
        number = supplied.replace("-", "")
        key = client.nts_api
        self.stdout.write(f"NTS_KEY_LOADED: {bool(key)}")
        self.stdout.write(f"NTS_KEY_LENGTH: {len(key)}")
        if not key:
            raise CommandError("국세청 인증키가 로드되지 않았습니다. 키 파일과 API 컨테이너 재생성을 확인하세요.")
        previous = logging.root.manager.disable
        try:
            # HTTP libraries must not log a serviceKey-bearing query URL.
            logging.disable(logging.CRITICAL)
            try:
                response = requests.post(
                    client.API_URL, params={"serviceKey": key},
                    json={"b_no": [number]}, timeout=10,
                )
            except requests.RequestException as error:
                self.stdout.write(f"NTS_NETWORK_ERROR: {type(error).__name__}")
                return
            self.stdout.write(f"NTS_HTTP: {response.status_code}")
            try:
                body = response.json()
            except ValueError:
                body = None
            self.stdout.write(f"NTS_JSON_OBJECT: {isinstance(body, dict)}")
            body = body if isinstance(body, dict) else {}
            code = body.get("status_code")
            safe = (isinstance(code, str) and re.fullmatch(r"[A-Z0-9_]{1,100}", code)
                    and key.casefold() not in code.casefold())
            self.stdout.write(f"NTS_API_CODE: {code if safe else 'OTHER'}")
            rows = body.get("data", [])
            rows = rows if isinstance(rows, list) else []
            self.stdout.write(f"NTS_DATA_COUNT: {len(rows)}")
            row = rows[0] if rows and isinstance(rows[0], dict) else {}
            status = {"01": "ACTIVE", "02": "SUSPENDED", "03": "CLOSED"}.get(
                row.get("b_stt_cd") if isinstance(row.get("b_stt_cd"), str) else None,
                "UNKNOWN",
            )
            self.stdout.write(f"NTS_BUSINESS_STATUS: {status}")
            unregistered = isinstance(row.get("tax_type"), str) and bool(
                re.search(r"등록되지\s*않은\s*사업자등록번호", row["tax_type"])
            )
            self.stdout.write(f"NTS_UNREGISTERED: {unregistered}")
        finally:
            logging.disable(previous)
