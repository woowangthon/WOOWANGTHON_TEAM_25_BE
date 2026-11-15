# eNVy와 같은 Lightsail에서 우왕톤 API 운영

같은 Lightsail에 우왕톤 전용 Django, PostgreSQL, 보안 제한용 Redis를 별도 Compose 프로젝트로 추가하고, 기존 도메인의 **`https://yeong.dev/woowang`**을 API 기본 주소로 사용합니다. 기존 eNVy 서비스·로그인·DB·`.env`는 유지합니다. GitHub 쓰기나 실제 서버 변경을 수행하는 스크립트는 포함하지 않습니다.

이 주소는 Chrome 확장이 호출하는 API 주소입니다. 확장 화면을 웹사이트로 배포하는 기능은 아니며, 브라우저에서 `/woowang` 또는 `/woowang/`을 직접 열면 최소 생존 확인 JSON 경로로 이동합니다. 검사는 `/woowang/api/v1/scan/`, 로그인은 `/woowang/api/v1/auth/login/`입니다.

확인한 eNVy `main`은 `1aa51cb418224832a1df2e49c5ac59ad140dd9ee`입니다. [`compose.yaml`](https://github.com/hanjunyeong/eNVy/blob/1aa51cb418224832a1df2e49c5ac59ad140dd9ee/compose.yaml)은 eNVy API를 `127.0.0.1:8000`에 연결하며 Nginx/Caddy를 포함하지 않습니다. 따라서 실제 호스트의 프록시를 먼저 확인해야 합니다. 우왕톤은 충돌을 피하려고 **`127.0.0.1:8002`**를 사용합니다.

## 구성과 접근 제어

```text
Chrome 확장 → https://yeong.dev/woowang/api/v1/...
                 기존 yeong.dev HTTPS 프록시
                    /woowang 제거 → 127.0.0.1:8002/api/v1/...
                                         ├─ 우왕톤 전용 PostgreSQL
                                         └─ 우왕톤 전용 Redis
eNVy: 기존 yeong.dev의 다른 경로 / 기존 127.0.0.1:8000 / 기존 DB·Redis 유지
```

프록시만 `/woowang`을 제거합니다. Django의 `/api/v1/` URL과 로컬 `http://127.0.0.1:8000/api/v1/`은 그대로이며 `FORCE_SCRIPT_NAME`을 설정하지 않습니다.

우왕톤 API는 사용자별 계정과 만료·폐기 가능한 Bearer 토큰을 사용합니다. 공개 회원가입과 공용 고정 토큰은 제공하지 않습니다. 관리자가 `create_scanner`로 승인된 계정을 만들고, 사용자는 확장에서 로그인합니다. 토큰은 30분 동안 유효하며 로그아웃·관리자 폐기·계정 비활성화·검사 권한 제거 시 검사에 사용할 수 없습니다. 브라우저에는 서버의 OpenAI·국세청·공정위 키를 넣지 않습니다.

v0.7.0의 **시연 모드는 기본으로 꺼져 있습니다.** 관리자가 명시적으로 활성화하면 확장은 로그인 입력 없이 설치별 UUID로 임시 토큰을 발급받습니다. 기본 구성은4시간·최대20개 설치 등록·모든 시연 사용자의 최근24시간 합계100회입니다. 아래8절의 갱신·활성화 순서를 따르며 일반 계정 인증은 그대로 유지합니다.

| 제한 | 기본값 |
|---|---:|
| 사용자별 검사 | 분당 5회 / 시간당 30회 / 하루 100회 |
| 전체 검사 | 분당 30회 / 하루 1,000회 |
| 사용자별 동시 검사 | 1개 |
| 전체 동시 검사 | 2개 |

인증·권한 검증과 호출 제한을 통과하기 전에 유료 모델·공공 API를 호출하지 않습니다. 제한 초과는 `429`와 `Retry-After`를 반환합니다. 보안 Redis를 사용할 수 없으면 `503`으로 거절하며 제한을 해제하지 않습니다. IP가 바뀌어도 사용자별 한도는 계속 적용됩니다. CORS의 확장 ID 허용은 브라우저 정책이며 API 사용 권한을 대신하지 않습니다.

eNVy의 결과 캐시는 LRU 퇴출과 비영속 설정을 사용하므로 보안 카운터에 재사용하지 않습니다. 새 Redis는 인증·AOF·`noeviction`을 사용하고 PostgreSQL·Redis에는 호스트 공개 포트를 만들지 않습니다.

## 1. 실제 프록시와 서버 자원 확인

Lightsail SSH 터미널에서 다음 읽기 전용 명령으로 확인합니다.

```sh
docker ps --format 'table {{.Names}}\t{{.Image}}\t{{.Ports}}'
docker compose version
systemctl is-active caddy nginx
sudo ss -lntp
free -h
df -h
```

80/443을 이미 받고 있는 Caddy/Nginx를 사용합니다. 새 프록시 컨테이너를 무작정 같은 포트로 실행하지 않습니다. 원본 eNVy의 worker는 메모리 상한만 3 GiB입니다. 이번 우왕톤 API·DB·Redis 상한은 각각 384/256/128 MiB이므로 기존 부하와 OS 여유를 확인해야 합니다. 한도 합계는 예약된 메모리나 가용 RAM을 보장하는 수치가 아닙니다.

`docker inspect` 전체나 `.env`, 인증정보가 섞일 수 있는 프록시 설정 전체를 채팅에 붙이지 않습니다. 아래의 주소 전용 inspect 명령은 환경변수를 출력하지 않습니다.

## 2. 기존 HTTPS와 방화벽 확인

이미 서비스하는 `yeong.dev`가 이 Lightsail로 연결되고 유효한 HTTPS 인증서를 사용하는지 확인합니다. 기존 DNS와 인증서를 재사용하므로 우왕톤용 DNS 레코드·별도 인증서·새443 포트 서버 블록을 만들지 않습니다. 아직 `yeong.dev` 자체가 다른 서버로 연결되거나 HTTPS가 준비되지 않았다면 먼저 실제 호스팅 구성을 확인해야 합니다.

Lightsail 공인 방화벽에는 웹 80/443만 기존 방식대로 허용하고 SSH 22는 관리자의 접속 범위로 제한합니다. **8002·5432·6379는 공인으로 열지 않습니다.** AWS Lightsail의 IPv4·IPv6 방화벽은 별도이며 사설 네트워크 트래픽에는 같은 경계가 적용되지 않습니다. [AWS 방화벽 안내](https://docs.aws.amazon.com/lightsail/latest/userguide/understanding-firewall-and-port-mappings-in-amazon-lightsail.html)를 확인하세요.

## 3. 우왕톤 파일·비밀값 준비

Linux 서버의 별도 폴더에 통합 ZIP을 풉니다. 아래 명령은 `WOOWANGTHON_TEAM_25_BE` 폴더에서 실행합니다. eNVy 폴더의 `.env`를 복사하거나 덮어쓰지 않습니다.

```sh
python3 deploy/prepare-secrets.py
cp -n deploy/environment.example deploy/.env.woowang
chmod 600 deploy/.env.woowang
```

`prepare-secrets.py`는 Django·DB·Redis 난수 비밀값을 만들고 기존 값은 보존합니다. API 키 파일은 빈 값으로 준비하며 값을 출력하지 않습니다. 실제 API를 쓰려면 아래 명령으로 터미널의 비표시 입력창에 각각 입력합니다.

```sh
python3 deploy/prepare-secrets.py --set-openai
python3 deploy/prepare-secrets.py --set-nts
python3 deploy/prepare-secrets.py --set-ftc
```

키를 명령 인자·코드·로그·채팅에 쓰지 않습니다. 키가 비어 있으면 해당 외부 분석은 설정되지 않은 상태로 남습니다. 기존 DB를 유지하면서 DB 비밀번호만 새로 만들면 접속이 실패하므로 비밀값을 임의로 재생성하지 않습니다.

Compose의 파일 기반 secret은 원본 파일 권한을 유지합니다. API는 UID10001로 실행하므로 이 구성은 **호스트 비밀 디렉터리0700, 그 안의 파일0444**를 사용합니다. 다른 호스트 사용자는 상위 디렉터리를 통과할 수 없고, 허용한 컨테이너만 필요한 파일을 읽습니다. 디렉터리를 공개하거나 파일을 다른 공개 경로로 옮기지 않습니다. 이 폴더는 Git·Docker 빌드·통합 ZIP에서 제외해야 합니다.

`deploy/.env.woowang`에서 다음 공개 설정을 수정합니다.

- `DJANGO_ALLOWED_HOSTS`: `yeong.dev` — 경로를 포함하지 않습니다.
- `DJANGO_CORS_ALLOWED_ORIGINS`: 예시 파일의 `https://yeong.dev`를 사용합니다. 확장 팝업은 manifest의 `host_permissions`로 서버를 호출하므로 PC별 확장 ID를 등록할 필요가 없습니다. 필요하면 명시적인 `chrome-extension://<확장ID>`를 추가할 수 있지만 API 기본 주소나 `/woowang` 경로·와일드카드는 넣지 않습니다. CORS가 허용돼도 Bearer 토큰이 없으면 검사할 수 없습니다.
- `WOOWANG_TRUSTED_PROXY_CIDRS`: 아래 단계에서 확인한 **프록시의 정확한 주소/32 또는 /128**. 모든 사설 대역이나 `0.0.0.0/0`을 넣지 않습니다.
- `OPENAI_MODEL`: 서버 모델 설정. 기본값은 `gpt-6-luna`입니다.

## 4. 별도 Compose 프로젝트 준비

```sh
docker compose -p woowang --env-file deploy/.env.woowang -f deploy/compose.woowang.yaml config --quiet
docker compose -p woowang --env-file deploy/.env.woowang -f deploy/compose.woowang.yaml build woowang-api
docker compose -p woowang --env-file deploy/.env.woowang -f deploy/compose.woowang.yaml create woowang-api
```

`config --quiet`는 유효성만 검사합니다. 비밀값이 포함될 수 있는 다른 프로젝트의 일반 `docker compose config` 출력은 공유하지 않습니다. 이 프로젝트 이름·네트워크·볼륨은 `woowang`으로 분리됩니다.

빌드 환경이 회사·Cloud 프록시의 별도 CA를 요구한다면 TLS 검증을 끄지 않습니다. Dockerfile은 승인받은 CA 묶음만 `--secret id=build_ca_bundle,src=실제_CA_파일`로 전달하는 선택 기능을 지원합니다. 이 CA는 pip 설치 단계에서만 사용하며 이미지에 저장하지 않습니다. 일반 Lightsail 빌드에는 이 옵션이 필요하지 않습니다.

### 호스트에서 실행 중인 프록시

프록시의 upstream은 `127.0.0.1:8002`입니다. 컨테이너의 Django는 호스트에서 들어온 연결을 Docker 브리지 게이트웨이 주소로 볼 수 있으므로 다음 명령으로 주소를 확인합니다.

```sh
docker network inspect woowang_frontend --format '{{range .IPAM.Config}}{{.Gateway}}{{println}}{{end}}'
```

확인한 IPv4 게이트웨이가 예를 들어 `172.30.1.1`이라면 `WOOWANG_TRUSTED_PROXY_CIDRS=172.30.1.1/32`로 설정합니다. 이 숫자는 예시이며 실제 출력으로 바꿉니다. Gunicorn 접근 로그의 원격 주소와 일치하는지도 확인합니다. 네트워크를 삭제·재생성하면 주소가 달라질 수 있습니다.

### 프록시도 Docker 컨테이너인 경우

컨테이너 안의 `127.0.0.1`은 그 프록시 자신이므로 그대로 쓰면 연결되지 않습니다. 기존 프록시 컨테이너를 우왕톤 frontend 네트워크에 명시적으로 연결하고 upstream을 **`woowang-api:8000`**으로 바꿉니다.

```sh
docker network connect woowang_frontend 실제_프록시_컨테이너명
docker inspect --format '{{with index .NetworkSettings.Networks "woowang_frontend"}}{{.IPAddress}}{{end}}' 실제_프록시_컨테이너명
```

출력된 프록시 컨테이너 주소만 `/32`로 신뢰합니다. 프록시의 기존 Compose에도 external network 연결을 기록해야 재생성 뒤 유지됩니다. 기존 eNVy의 DB·broker·cache를 이 frontend 네트워크에 연결하지 않습니다. 프록시 앞에 CDN·Cloudflare·다른 프록시가 더 있다면 실제 클라이언트 IP 전달 경계를 별도로 검증해야 합니다. 제공한 헤더 설정은 프록시가 인터넷 요청을 직접 받는 경우를 기준으로 합니다.

## 5. DB 마이그레이션과 승인 계정 발급

```sh
docker compose -p woowang --env-file deploy/.env.woowang -f deploy/compose.woowang.yaml up -d woowang-db woowang-redis
docker compose -p woowang --env-file deploy/.env.woowang -f deploy/compose.woowang.yaml run --rm woowang-api python manage.py migrate --noinput
docker compose -p woowang --env-file deploy/.env.woowang -f deploy/compose.woowang.yaml run --rm woowang-api python manage.py create_scanner scanner_jun
docker compose -p woowang --env-file deploy/.env.woowang -f deploy/compose.woowang.yaml run --rm woowang-api python manage.py check --deploy
docker compose -p woowang --env-file deploy/.env.woowang -f deploy/compose.woowang.yaml up -d woowang-api
docker compose -p woowang --env-file deploy/.env.woowang -f deploy/compose.woowang.yaml ps
```

`scanner_jun`은 예시 사용자명이며 사람마다 따로 발급하고 비밀번호는 명령 인자로 넣지 않습니다. 사용자별 검사 그룹은 기본 `woowang-scanners`입니다. 계정을 폐기할 때는 관리자 터미널에서 다음 명령을 사용합니다.

```sh
docker compose -p woowang --env-file deploy/.env.woowang -f deploy/compose.woowang.yaml exec woowang-api python manage.py revoke_scanner scanner_jun
```

## 6. 기존 yeong.dev 프록시에 /woowang 경로 추가

**Caddy인 경우** `deploy/Caddyfile.woowang`의 경로 처리 설정을 **기존 `yeong.dev { ... }` 안에** 넣습니다. 새 `yeong.dev` 사이트 블록을 만들지 않습니다. 우왕톤은 별도 `handle`/`handle_path`에서 처리하고, 기존 eNVy의 경로 처리 설정은 마지막 catchall `handle { ... }`에 유지합니다. 기존의 무조건 실행되는 `reverse_proxy`를 나란히 두면 우왕톤 요청까지 가져갈 수 있으므로 기존 파일의 라우팅 구조를 먼저 확인합니다. 기존 TLS·인증서·헤더 정책은 유지한 뒤 실제 설정 경로로 검증·reload합니다.

```sh
sudo caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile
sudo systemctl reload caddy
```

**Nginx인 경우** `deploy/nginx.woowang.conf`의 `location` 설정만 **기존 `server_name yeong.dev;`인 HTTPS `server { ... }` 안에** 추가하거나 그 안에서 include합니다. `http {}` 바로 아래에 location 파일을 include하면 오류가 납니다. 새 server·listen·인증서 설정을 만들지 않고 기존 eNVy location과 업로드 설정을 유지합니다. 적용 전 검사합니다.

```sh
sudo nginx -t
sudo systemctl reload nginx
```

컨테이너형 프록시는 그 컨테이너의 설정 경로·검증·reload 절차를 사용하고 upstream을 앞 절의 `woowang-api:8000`으로 맞춥니다. Caddy/Nginx 파일을 둘 다 적용하지 않습니다. 기존 eNVy의300 MiB 파일 업로드 제한은 유지하고, 우왕톤의 **64 KiB JSON 제한은 `/woowang` 경로에만** 적용합니다. 알 수 없는 `/woowang/*`는404로 끝내며 eNVy로 넘기지 않습니다.

제공 설정은 `/woowang`을 제거한 뒤 Authorization을 전달하고, 외부가 보낸 X-Forwarded-For·X-Forwarded-Proto를 실제 접속 주소와 HTTPS로 덮어씁니다. Django는 설정된 프록시 주소에서 온 경우에만 이를 신뢰합니다. 신뢰 주소가 틀리면 Django의 HTTPS 이동이 반복되거나 접두사 없는 경로로 이동할 수 있으므로 로그인 전에 확인합니다. [Caddy reverse_proxy 공식 설명](https://caddyserver.com/docs/caddyfile/directives/reverse_proxy)을 참고하세요.

HSTS는 경로별 정책이 아니라 호스트 전체 정책입니다. 따라서 우왕톤 upstream의 `Strict-Transport-Security`는 경로 프록시에서 제거하고 기존 `yeong.dev` 프록시의 HSTS 정책을 유지합니다. 우왕톤 때문에 기존 호스트의 인증서·HSTS·로그 정책 전체를 바꾸지 않습니다. 우왕톤 요청의 프록시 접근 로그는 해당 경로에서 제외하며 Gunicorn의 쿼리 없는 로그를 사용합니다.

## 7. 배포 확인과 Chrome 연결

아래 요청은 인증 없이 `401`이어야 합니다. CORS 허용이나 Origin 헤더만으로 `200`이 나오면 공개하지 않습니다.

```sh
curl -i https://yeong.dev/woowang/api/v1/scan/ -H 'Content-Type: application/json' --data '{"url":"https://example.com","business_info":{}}'
```

새 시험 계정의 로그인·현재 사용자 확인·분당 제한·로그아웃 후 토큰 폐기는 다음 도구로 확인할 수 있습니다. 비밀번호를 비표시 입력하며 토큰·응답 본문은 출력하지 않습니다. `--check-quota`는 검사 입력이 없는 최소 요청을6회 보내므로 사용자 한도에 계산되지만 외부 분석에 전달할 사업자번호·문구는 없습니다.

```sh
python3 deploy/verify-auth.py --username scanner_test --check-quota
```

이 도구의 기본 API 주소는 `https://yeong.dev/woowang`이며 모든 요청에 접두사를 유지합니다. 다른 호스트·경로·자격정보·쿼리·프래그먼트가 섞인 기본 주소는 거부합니다. 가상환경의 `requests`가 필요하면 프로젝트 `requirements.txt` 환경에서 실행합니다. 기존 사용량·다른 네트워크의 동시 사용·전체 한도가 있으면 더 일찍429가 나올 수 있으므로 새 시험 계정으로 확인합니다. 서비스 장애503을 제한 초과429나 인증 실패401로 숨기지 않습니다.

Windows PC에서는 Chrome `chrome://extensions`에서 새 FE 폴더를 로드·새로고침합니다. 일반 모드에서는 운영 서버 `https://yeong.dev/woowang`과 발급받은 개인 계정으로 로그인하고, 아래 시연 모드가 켜져 있으면 별도 로그인 입력 없이 임시 토큰으로 검사합니다. 사용자 비밀번호·토큰·서버 API 키를 Chrome 개발자 도구나 채팅에 붙이지 않습니다. 로컬 테스트 서버와 운영 서버를 혼동하지 않습니다. 프록시 적용 후 기존 `https://yeong.dev/`의 eNVy 기능도 그대로 동작하는지 확인합니다.

## 8. 로그인 입력 없이 쓰는4시간 시연 모드

참가자에게는 **FE 전용 배포 ZIP**을 전달합니다. 참가자는 압축을 풀고 Chrome의 개발자 모드에서 FE 폴더를 로드하면 됩니다. Python·Django·Redis·API 키를 참가자 PC에 설치하거나 전달하지 않습니다. 서버 관리자는 **FE+BE 통합 ZIP**으로 아래 갱신을 진행하고 Django·DB·Redis를 계속 실행해야 합니다. 서버가 꺼져 있으면 FE 파일만으로 실제 검사를 할 수 없습니다.

시연은 브라우저 설치별 임의 UUIDv4를 사용하며 하드웨어 일련번호·MAC 주소를 수집하지 않습니다. UUID는 Chrome 로컬 저장소에, 최대30분 유효한 토큰은 확장의 세션 저장소에 둡니다. 팝업은 `GET /api/v1/auth/demo/`로 상태를 확인하고 활성 기간이면 UUID를 `POST`해 토큰을 받은 뒤 `/auth/me/`를 통과해야 현재 탭을 읽고 검사합니다. 토큰은 시연 절대 종료 시각을 넘지 않습니다. 기본20개 한도는 등록 이력 기준이며 물리적인 PC20대를 검증하는 기능은 아닙니다. 확장 데이터 삭제·다른 ID로 재설치는 새 등록 자리를 소비할 수 있습니다.

기존 관리자 서버를 갱신할 때 **`deploy/.env.woowang`, `deploy/secrets/`, PostgreSQL·Redis 볼륨을 보존**합니다. 이전 버전의 API 키 파일도 그대로 사용합니다. 새 코드와 Caddy의 demo 허용 경로를 먼저 반영하고, 빌드·마이그레이션이 끝난 다음 시연 시간을 설정해야 준비 과정에서4시간을 소비하지 않습니다. 새 DB 모델은 추가하지 않았지만 기존 Knox·캐시 마이그레이션을 위해 `migrate`는 실행합니다.

BE 폴더의 Ubuntu SSH 터미널에서 아래 함수를 정의합니다. 함수는 eNVy와 다른 `woowang` 프로젝트만 다룹니다.

```sh
woowang_dc() {
  sudo docker compose -p woowang --env-file deploy/.env.woowang -f deploy/compose.woowang.yaml "$@"
}
woowang_dc build woowang-api
woowang_dc up -d --wait woowang-db woowang-redis
woowang_dc run --rm woowang-api python manage.py migrate --noinput
```

이 서버의 기존 Caddyfile에서 `/etc/caddy/woowang.routes.caddy`를 import하도록 이미 연결했다면 새 snippet으로 해당 파일만 갱신합니다. 이전 Caddyfile과 eNVy의 catchall은 유지합니다. 다른 경로로 import했거나 Nginx를 쓰는 서버는6절의 실제 경로·검증 절차를 따릅니다. `/woowang/api/v1/auth/demo/`의 GET·POST가 허용 목록에 있어야 합니다.

```sh
sudo install -m 0644 deploy/Caddyfile.woowang /etc/caddy/woowang.routes.caddy
sudo caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile && sudo systemctl reload caddy
```

이제 **sudo 없이** 서버 파일 소유자 계정에서 시연 창을 설정하고 API만 재생성합니다. 이 도구는 관련 없는 env 내용·API 키를 출력하거나 바꾸지 않으며 env 파일을0600으로 원자적으로 교체합니다.

```sh
python3 deploy/configure-demo.py --hours 4 --max-devices 20 --daily-limit 100
woowang_dc up -d --no-deps --force-recreate --wait woowang-api
curl -fsS https://yeong.dev/woowang/api/v1/auth/demo/
```

조회 결과의 `enabled: true`, `reason: active`, `expires_at`을 확인합니다. 날짜는 시간대가 있는 UTC 절대 시각이며 서버 재시작·컨테이너 재생성으로 연장되지 않습니다. 활성화 명령을 관리자가 다시 실행하면 그 명령을 기준으로 새 창을 설정하므로 시작할 때만 의도적으로 실행합니다. 도구는1~4시간·1~20개 등록·최근24시간1~100회 범위만 설정합니다. 시연 사용자별 기존 분당5회·시간당30회·동시1개와 전체 동시2개도 계속 적용됩니다. 모든 시연 사용자의 최근24시간 합계100회 예산은 UUID·토큰 변경이나 시연 창 재설정·API 재시작으로 초기화되지 않습니다.

기한이 끝나거나 관리자가 끄면 기존 시연 토큰으로도 검사할 수 없습니다. 일반 관리자가 발급한 개인 계정 모드는 계속 동작합니다. 즉시 종료할 때는 다음처럼 적용합니다.

```sh
python3 deploy/configure-demo.py --disable
woowang_dc up -d --no-deps --force-recreate --wait woowang-api
```

공지·후기·선입금 근거와50/50 점수 계산은 시연 모드에서도 같습니다. 단순히 로그인 입력을 생략하는 임시 접속 방식이며 검사 인증·권한·사용량 제한을 끄는 기능은 아닙니다.

## 9. 국세청 조회가 확인 불가로 나올 때

키를 나중에 입력했거나 교체했다면 `prepare-secrets.py --set-nts`의 원자적 교체로 기존 컨테이너가 이전 파일을 참조할 수 있습니다. 키 설정 후 **API 컨테이너를 재생성**합니다. 단순 restart로 충분하다고 가정하지 않습니다.

```sh
python3 deploy/prepare-secrets.py --set-nts
woowang_dc up -d --no-deps --force-recreate --wait woowang-api
woowang_dc exec woowang-api python manage.py diagnose_nts 2208203650
```

마지막 명령은 이전에 사용한 사업자번호로 국세청을 실제1회 조회합니다. OpenAI는 호출하지 않고 키·요청 URL·응답 원문·예외 문자열 없이 상태 정보만 표시합니다. 키 길이만으로 유효성·국세청 API 이용 승인을 보장하지 않습니다. 오류 시 진단의 HTTP 상태·안전한 오류 코드로 인증·이용 승인·연결 문제를 구분하며 전체 로그나 키를 채팅에 붙이지 않습니다. 이 도구의 모의 테스트와 실제 공공 API 조회 결과는 구분해야 합니다.

## 운영·업데이트

- 인증 토큰·비밀번호·Authorization·페이지 원문·API 키를 접근 로그에 기록하지 않습니다. 제공 Gunicorn 로그는 메서드·경로·상태·처리 시간만 남기며 쿼리 문자열을 제외합니다.
- 새 코드를 반영할 때 우왕톤 프로젝트에만 `build` → 필요한 `migrate` → `up -d`를 실행합니다. eNVy 프로젝트를 `down`하거나 우왕톤의 운영 DB·Redis 볼륨을 삭제하지 않습니다.
- 보안 Redis 데이터가 유실되면 한도 기록도 없어질 수 있습니다. AOF와 볼륨을 유지하고 메모리 부족·디스크 상태를 관찰합니다. 운영 중 `FLUSHALL`이나 카운터 삭제는 하지 않습니다.
- 계정 비활성화·검사 권한 회수·로그아웃·만료 후 거절을 점검합니다. 공유 계정이나 확장 코드에 넣은 공용 API 토큰으로 대체하지 않습니다.
- 인증·사용량 제한은 애플리케이션 계정·비용 보호입니다. 대규모 대역폭 공격까지 Lightsail 한 대만으로 해결하는 구성은 아니므로 필요하면 별도의 edge/WAF 보호를 추가합니다. DRF 기본 throttle은 비원자적 경쟁 가능성이 있어 이 구성은 Redis의 원자적 제한을 사용합니다. [DRF throttle 문서](https://www.django-rest-framework.org/api-guide/throttling/)의 범위를 참고하세요.

이 문서는 적용 순서를 제공하며 실제 Lightsail의 DNS·프록시 설정·인증서·운영 트래픽을 확인했다는 뜻은 아닙니다. 실행한 로컬 검증과 남은 서버 확인은 통합본의 테스트 결과 파일에 구분해 기록합니다.
