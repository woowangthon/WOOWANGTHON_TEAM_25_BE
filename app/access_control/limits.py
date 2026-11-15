"""Fail-closed, shared Redis admission limits for the paid scan boundary.

The limits are rolling windows, not process-local DRF cache counters. Admission
and all scan leases are checked/recorded by one Redis Lua script using Redis's
clock. A dedicated, authenticated, no-eviction persistent Redis is required in
production. The proxy must overwrite X-Forwarded-For; only explicitly trusted
socket peers may supply that header.

Configuration (all counts must be positive integers):
  WOOWANG_SCAN_USER_PER_MINUTE=5, _PER_HOUR=30, _PER_DAY=100
  WOOWANG_SCAN_IP_PER_MINUTE=20
  WOOWANG_SCAN_GLOBAL_PER_MINUTE=30, _PER_DAY=1000
  WOOWANG_SCAN_USER_CONCURRENCY=1, _GLOBAL_CONCURRENCY=2
  WOOWANG_SCAN_LEASE_SECONDS=300 (must exceed the worker hard timeout)
  WOOWANG_LOGIN_IP_LIMIT=20, _USER_LIMIT=5, _WINDOW_SECONDS=900
  WOOWANG_LOGIN_GLOBAL_PER_MINUTE=60, _GLOBAL_PER_HOUR=1000
  WOOWANG_SESSION_USER_PER_MINUTE=60, _IP_PER_MINUTE=120
  WOOWANG_TOKEN_AUTH_IP_PER_MINUTE=60, _GLOBAL_PER_MINUTE=600
  WOOWANG_DEMO_DAILY_LIMIT=100 (extra shared 24-hour budget, maximum 1000)
  WOOWANG_RATE_NAMESPACE="woowang:security:v1"
  WOOWANG_REDIS_URL and optional WOOWANG_REDIS_PASSWORD_FILE / _PASSWORD
  WOOWANG_TRUSTED_PROXY_CIDRS=() (empty means never trust forwarding headers)

Unknown or failing Redis never falls back to local memory or permits a scan.
Logout/revocation deliberately need not use the login-attempt quota: revoking
credentials must remain possible after the login budget is exhausted.
"""

from contextlib import contextmanager
from functools import lru_cache
import hashlib
import hmac
import ipaddress
import json
import logging
from math import ceil
from pathlib import Path
import re
import secrets
import unicodedata
from urllib.parse import urlsplit

from django.conf import settings
import redis
from redis.backoff import NoBackoff
from redis.retry import Retry
from rest_framework.exceptions import APIException, NotAuthenticated, Throttled


logger = logging.getLogger(__name__)


class SecurityBackendUnavailable(APIException):
    status_code = 503
    default_detail = "호출 제한 저장소를 사용할 수 없어 요청을 처리하지 않았습니다. 잠시 후 다시 시도해 주세요."
    default_code = "security_backend_unavailable"


_ADMIT_SCRIPT = r"""
local cfg = cjson.decode(ARGV[1])
local clock = redis.call('TIME')
local now = tonumber(clock[1]) * 1000 + math.floor(tonumber(clock[2]) / 1000)
local wait = 0
local reason = 0
local nq = #cfg.quotas
for i = 1, nq do
  local rule = cfg.quotas[i]
  redis.call('ZREMRANGEBYSCORE', KEYS[i], '-inf', now - rule.window)
  if redis.call('ZCARD', KEYS[i]) >= rule.limit then
    local first = redis.call('ZRANGE', KEYS[i], 0, 0, 'WITHSCORES')
    wait = math.max(wait, math.max(1, tonumber(first[2]) + rule.window - now))
    reason = 1
  end
end
for i = 1, #cfg.leases do
  local key = KEYS[nq + i]
  redis.call('ZREMRANGEBYSCORE', key, '-inf', now)
  if redis.call('ZCARD', key) >= cfg.leases[i] then
    -- Active work may finish sooner than its crash-recovery lease. Suggest a
    -- short retry while still enforcing the lease on every subsequent try.
    if reason == 0 then wait = math.max(wait, 1000); reason = 2 end
  end
end
if reason ~= 0 then return {0, wait, reason} end
for i = 1, nq do
  redis.call('ZADD', KEYS[i], now, cfg.token)
  redis.call('PEXPIRE', KEYS[i], cfg.quotas[i].window + 1000)
end
for i = 1, #cfg.leases do
  redis.call('ZADD', KEYS[nq + i], now + cfg.lease_ms, cfg.token)
  redis.call('PEXPIRE', KEYS[nq + i], cfg.lease_ms + 1000)
end
return {1, now, 0}
"""

_RELEASE_SCRIPT = r"""
local removed = 0
for i = 1, #KEYS do
  removed = removed + redis.call('ZREM', KEYS[i], ARGV[1])
end
return removed
"""


def _positive(name, default, *, minimum=1, maximum=10000000):
    value = getattr(settings, name, default)
    if type(value) is not int or not minimum <= value <= maximum:
        raise SecurityBackendUnavailable()
    return value


def _canonical_ip(value):
    if not isinstance(value, str) or "%" in value:
        return None
    try:
        address = ipaddress.ip_address(value.strip())
    except ValueError:
        return None
    return address.ipv4_mapped if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped else address


def client_ip(request):
    """Use a verified socket peer, or one valid header from an allowed proxy.

    A list, malformed header, or untrusted sender cannot select arbitrary IP
    buckets. Invalid socket metadata shares a single conservative bucket.
    """
    peer = _canonical_ip(request.META.get("REMOTE_ADDR", ""))
    if peer is None:
        return "unknown"
    configured = getattr(settings, "WOOWANG_TRUSTED_PROXY_CIDRS", ())
    if isinstance(configured, str):
        configured = [item.strip() for item in configured.split(",") if item.strip()]
    if not isinstance(configured, (tuple, list)):
        raise SecurityBackendUnavailable()
    try:
        networks = [ipaddress.ip_network(item, strict=False) for item in configured]
    except (ValueError, TypeError):
        raise SecurityBackendUnavailable() from None
    if any(peer.version == network.version and peer in network for network in networks):
        forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
        if isinstance(forwarded, str) and "," not in forwarded:
            supplied = _canonical_ip(forwarded)
            if supplied is not None:
                return str(supplied)
    return str(peer)


def _key(kind, identity):
    namespace = getattr(settings, "WOOWANG_RATE_NAMESPACE", "woowang:security:v1")
    secret = getattr(settings, "SECRET_KEY", "")
    if (not isinstance(namespace, str) or not re.fullmatch(r"[a-zA-Z0-9:_-]{1,80}", namespace)
            or not isinstance(secret, str) or not secret):
        raise SecurityBackendUnavailable()
    digest = hmac.new(secret.encode(), f"woowang-limits-v1:{kind}:{identity}".encode(), hashlib.sha256).hexdigest()
    return f"{namespace}:{kind}:{digest}"


@lru_cache(maxsize=4)
def _connection(url, password, password_file):
    # The pool is intentionally process-wide; quota state remains Redis-wide.
    # Secret rotation requires restarting application workers to refresh pools.
    if password_file:
        try:
            password = Path(password_file).read_text().strip()
        except (OSError, UnicodeError):
            raise SecurityBackendUnavailable() from None
        if not password:
            raise SecurityBackendUnavailable()
    try:
        return redis.Redis.from_url(
            url, password=password or None, decode_responses=True,
            socket_connect_timeout=1, socket_timeout=1,
            retry=Retry(NoBackoff(), 0), retry_on_timeout=False,
            health_check_interval=15,
        )
    except (ValueError, TypeError, redis.RedisError):
        raise SecurityBackendUnavailable() from None


def _client():
    url = getattr(settings, "WOOWANG_REDIS_URL", "")
    password = getattr(settings, "WOOWANG_REDIS_PASSWORD", "")
    password_file = getattr(settings, "WOOWANG_REDIS_PASSWORD_FILE", "")
    try:
        scheme = urlsplit(url).scheme if isinstance(url, str) else ""
    except ValueError:
        raise SecurityBackendUnavailable() from None
    if (not isinstance(url, str) or not url or scheme not in {"redis", "rediss", "unix"}
            or not isinstance(password, str) or not isinstance(password_file, str)):
        raise SecurityBackendUnavailable()
    return _connection(url, password, password_file)


def _admit(quotas, leases=(), lease_ms=300000):
    token = secrets.token_urlsafe(24)
    keys = [key for key, _, _ in quotas] + [key for key, _ in leases]
    payload = {
        "token": token,
        "quotas": [{"limit": limit, "window": seconds * 1000} for _, limit, seconds in quotas],
        "leases": [limit for _, limit in leases], "lease_ms": lease_ms,
    }
    store = _client()
    try:
        result = store.eval(_ADMIT_SCRIPT, len(keys), *keys, json.dumps(payload, separators=(",", ":")))
        if (not isinstance(result, (list, tuple)) or len(result) != 3
                or type(result[0]) is not int or result[0] not in (0, 1)
                or type(result[1]) is not int or result[1] < 0 or type(result[2]) is not int
                or result[0] == 1 and result[2] != 0
                or result[0] == 0 and result[2] not in (1, 2)):
            raise SecurityBackendUnavailable()
    except (redis.RedisError, OSError, ValueError, TypeError):
        raise SecurityBackendUnavailable() from None
    if result[0] == 0:
        detail = ("동시에 진행 중인 검사가 있습니다. 완료된 뒤 다시 시도해 주세요."
                  if result[2] == 2 else "허용된 호출 횟수를 초과했습니다. 잠시 후 다시 시도해 주세요.")
        raise Throttled(wait=max(1, ceil(result[1] / 1000)), detail=detail)
    return store, token, [key for key, _ in leases]


def auth_guard(request, username):
    """Charge login attempts before checking the password, with generic errors."""
    username = unicodedata.normalize("NFKC", username).strip().casefold() if isinstance(username, str) else "<invalid>"
    ip = client_ip(request)
    window = _positive("WOOWANG_LOGIN_WINDOW_SECONDS", 900)
    quotas = [
        (_key("login-ip", ip), _positive("WOOWANG_LOGIN_IP_LIMIT", 20), window),
        (_key("login-user", username), _positive("WOOWANG_LOGIN_USER_LIMIT", 5), window),
        (_key("login-global-min", "global"), _positive("WOOWANG_LOGIN_GLOBAL_PER_MINUTE", 60), 60),
        (_key("login-global-hour", "global"), _positive("WOOWANG_LOGIN_GLOBAL_PER_HOUR", 1000), 3600),
    ]
    _admit(quotas)


def _user_id(request):
    user = getattr(request, "user", None)
    identity = getattr(user, "pk", None)
    if not user or not getattr(user, "is_authenticated", False) or identity is None:
        raise NotAuthenticated()
    return str(identity)


def auth_session_guard(request):
    """Bound read-only session metadata without consuming password quotas."""
    identity, ip = _user_id(request), client_ip(request)
    _admit([
        (_key("session-user", identity), _positive("WOOWANG_SESSION_USER_PER_MINUTE", 60), 60),
        (_key("session-ip", ip), _positive("WOOWANG_SESSION_IP_PER_MINUTE", 120), 60),
    ])


def token_auth_guard(request):
    """Bound valid-looking scan bearer guesses before their database lookup."""
    _admit([
        (_key("token-auth-ip", client_ip(request)), _positive("WOOWANG_TOKEN_AUTH_IP_PER_MINUTE", 60), 60),
        (_key("token-auth-global", "global"), _positive("WOOWANG_TOKEN_AUTH_GLOBAL_PER_MINUTE", 600), 60),
    ])


@contextmanager
def scan_guard(request):
    """Admit one authenticated scan atomically, then release only its own lease.

    Call before payload parsing/validation so rejected client inputs still cost
    an admitted attempt. Keep the Gunicorn hard timeout below the lease TTL.
    A completion-time release error leaves a bounded lease, never an open gate.
    """
    identity, ip = _user_id(request), client_ip(request)
    quotas = [
        (_key("scan-user-min", identity), _positive("WOOWANG_SCAN_USER_PER_MINUTE", 5), 60),
        (_key("scan-user-hour", identity), _positive("WOOWANG_SCAN_USER_PER_HOUR", 30), 3600),
        (_key("scan-user-day", identity), _positive("WOOWANG_SCAN_USER_PER_DAY", 100), 86400),
        (_key("scan-ip-min", ip), _positive("WOOWANG_SCAN_IP_PER_MINUTE", 20), 60),
        (_key("scan-global-min", "global"), _positive("WOOWANG_SCAN_GLOBAL_PER_MINUTE", 30), 60),
        (_key("scan-global-day", "global"), _positive("WOOWANG_SCAN_GLOBAL_PER_DAY", 1000), 86400),
    ]
    # Demo principals retain every ordinary budget and lease. Device IDs and
    # fresh enrollment tokens cannot reset this shared rolling 24-hour bucket.
    # Permission checks separately enforce whether the temporary demo is active.
    from .demo import is_demo_user
    if is_demo_user(request.user):
        quotas.append((_key("scan-demo-day", "global"),
                       _positive("WOOWANG_DEMO_DAILY_LIMIT", 100, maximum=1000), 86400))
    leases = [
        (_key("lease-user", identity), _positive("WOOWANG_SCAN_USER_CONCURRENCY", 1)),
        (_key("lease-global", "global"), _positive("WOOWANG_SCAN_GLOBAL_CONCURRENCY", 2)),
    ]
    store, token, lease_keys = _admit(quotas, leases, _positive("WOOWANG_SCAN_LEASE_SECONDS", 300, minimum=300) * 1000)
    try:
        yield
    finally:
        try:
            store.eval(_RELEASE_SCRIPT, len(lease_keys), *lease_keys, token)
        except (redis.RedisError, OSError, ValueError, TypeError):
            # Keep a completed result; further admissions still fail closed.
            # Never include connection strings, credentials or client data.
            logger.warning("Security limiter lease release unavailable")
