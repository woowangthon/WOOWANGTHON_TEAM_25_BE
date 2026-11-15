"""Woowang settings: authenticated local development and explicit production config."""
import ipaddress
import os
import re
from datetime import datetime, timedelta, timezone as datetime_timezone
from pathlib import Path
from urllib.parse import urlsplit
from django.core.exceptions import ImproperlyConfigured
from corsheaders.defaults import default_headers
from .environment import boolean, csv, integer, secret

BASE_DIR = Path(__file__).resolve().parent.parent
WOOWANG_PRODUCTION = boolean('WOOWANG_PRODUCTION')
DEBUG = boolean('DJANGO_DEBUG')
if WOOWANG_PRODUCTION and DEBUG:
    raise ImproperlyConfigured('DJANGO_DEBUG must be disabled in production')
SECRET_KEY = secret('DJANGO_SECRET_KEY', default='' if WOOWANG_PRODUCTION else 'django-insecure-local-development-only-do-not-deploy', required=WOOWANG_PRODUCTION)
if WOOWANG_PRODUCTION and (len(SECRET_KEY) < 50 or len(set(SECRET_KEY)) < 5 or SECRET_KEY.startswith('django-insecure-')):
    raise ImproperlyConfigured('DJANGO_SECRET_KEY must be a strong production secret')
ALLOWED_HOSTS = csv('DJANGO_ALLOWED_HOSTS', '' if WOOWANG_PRODUCTION else 'localhost,127.0.0.1,[::1]')
if WOOWANG_PRODUCTION and (not ALLOWED_HOSTS or any('*' in item for item in ALLOWED_HOSTS)):
    raise ImproperlyConfigured('DJANGO_ALLOWED_HOSTS must list explicit production hosts')
ALLOWED_HOSTS = list(dict.fromkeys([*ALLOWED_HOSTS, '127.0.0.1']))

INSTALLED_APPS = [
    'django.contrib.admin', 'django.contrib.auth', 'django.contrib.contenttypes',
    'django.contrib.sessions', 'django.contrib.messages', 'django.contrib.staticfiles',
    'rest_framework', 'corsheaders', 'knox', 'access_control', 'scan',
]
MIDDLEWARE = [
    'config.middleware.TrustedProxyHeadersMiddleware',
    'corsheaders.middleware.CorsMiddleware',
    'config.middleware.PrivateApiResponseMiddleware',
    'django.middleware.security.SecurityMiddleware',
    'config.middleware.ApiBodyLimitMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]
CORS_ALLOWED_ORIGINS = csv('DJANGO_CORS_ALLOWED_ORIGINS')
for origin in CORS_ALLOWED_ORIGINS:
    parsed = urlsplit(origin)
    extension = parsed.scheme == 'chrome-extension' and re.fullmatch('[a-p]{32}', parsed.netloc)
    local = not WOOWANG_PRODUCTION and parsed.scheme == 'http' and parsed.hostname in ('localhost', '127.0.0.1')
    secure = parsed.scheme == 'https' and parsed.hostname and '*' not in parsed.netloc
    if not (extension or local or secure) or parsed.username or parsed.password or parsed.path or parsed.query or parsed.fragment:
        raise ImproperlyConfigured('DJANGO_CORS_ALLOWED_ORIGINS must contain explicit allowed origins')
if WOOWANG_PRODUCTION and not CORS_ALLOWED_ORIGINS:
    raise ImproperlyConfigured('DJANGO_CORS_ALLOWED_ORIGINS is required in production')
CORS_ALLOW_CREDENTIALS = False
CORS_ALLOW_HEADERS = list(default_headers)
CORS_EXPOSE_HEADERS = ['Retry-After']
CORS_URLS_REGEX = r'^/api/v1/'

ROOT_URLCONF = 'config.urls'
TEMPLATES = [{
    'BACKEND': 'django.template.backends.django.DjangoTemplates', 'DIRS': [], 'APP_DIRS': True,
    'OPTIONS': {'context_processors': [
        'django.template.context_processors.request', 'django.contrib.auth.context_processors.auth',
        'django.contrib.messages.context_processors.messages',
    ]},
}]
WSGI_APPLICATION = 'config.wsgi.application'

if os.environ.get('DJANGO_DB_HOST'):
    DATABASES = {'default': {
        'ENGINE': 'django.db.backends.postgresql', 'HOST': os.environ['DJANGO_DB_HOST'],
        'PORT': integer('DJANGO_DB_PORT', 5432, maximum=65535),
        'NAME': os.environ.get('DJANGO_DB_NAME', 'woowang'),
        'USER': os.environ.get('DJANGO_DB_USER', 'woowang'),
        'PASSWORD': secret('DJANGO_DB_PASSWORD', required=WOOWANG_PRODUCTION),
        'CONN_MAX_AGE': 60, 'CONN_HEALTH_CHECKS': True, 'OPTIONS': {'connect_timeout': 5},
    }}
else:
    if WOOWANG_PRODUCTION:
        raise ImproperlyConfigured('DJANGO_DB_HOST is required in production')
    DATABASES = {'default': {'ENGINE': 'django.db.backends.sqlite3',
                             'NAME': os.environ.get('DJANGO_SQLITE_PATH', str(BASE_DIR / 'db.sqlite3')),
                             'OPTIONS': {'timeout': 20}}}

AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator', 'OPTIONS': {'min_length': 12}},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]
REST_FRAMEWORK = {
    'DEFAULT_AUTHENTICATION_CLASSES': ['access_control.authentication.BearerTokenAuthentication'],
    'DEFAULT_PERMISSION_CLASSES': ['rest_framework.permissions.IsAuthenticated'],
    'DEFAULT_PARSER_CLASSES': ['rest_framework.parsers.JSONParser'],
    'DEFAULT_RENDERER_CLASSES': ['rest_framework.renderers.JSONRenderer'],
    'UNAUTHENTICATED_USER': 'django.contrib.auth.models.AnonymousUser',
}
REST_KNOX = {
    'AUTH_HEADER_PREFIX': 'Bearer', 'TOKEN_TTL': timedelta(minutes=30),
    'AUTO_REFRESH': False, 'TOKEN_LIMIT_PER_USER': 3,
}
WOOWANG_SCANNER_GROUP = os.environ.get('WOOWANG_SCANNER_GROUP', 'woowang-scanners')

# Temporary demonstration access is opt-in and cannot silently become a
# permanent anonymous path. An elapsed deadline is valid configuration: the
# demo permission checks turn it off while the ordinary service keeps running.
WOOWANG_DEMO_ENABLED = boolean('WOOWANG_DEMO_ENABLED')
WOOWANG_DEMO_EXPIRES_AT = os.environ.get('WOOWANG_DEMO_EXPIRES_AT', '').strip()
WOOWANG_DEMO_MAX_DEVICES = integer('WOOWANG_DEMO_MAX_DEVICES', 20, maximum=100)
WOOWANG_DEMO_DAILY_LIMIT = integer('WOOWANG_DEMO_DAILY_LIMIT', 100, maximum=1000)
if WOOWANG_DEMO_ENABLED and not WOOWANG_DEMO_EXPIRES_AT:
    raise ImproperlyConfigured('WOOWANG_DEMO_EXPIRES_AT is required when demo access is enabled')
if WOOWANG_DEMO_EXPIRES_AT:
    try:
        _demo_deadline = datetime.fromisoformat(WOOWANG_DEMO_EXPIRES_AT.replace('Z', '+00:00'))
    except (ValueError, TypeError):
        raise ImproperlyConfigured('WOOWANG_DEMO_EXPIRES_AT must be a valid aware ISO 8601 timestamp') from None
    if _demo_deadline.utcoffset() is None:
        raise ImproperlyConfigured('WOOWANG_DEMO_EXPIRES_AT must include a timezone')
    if WOOWANG_DEMO_ENABLED and _demo_deadline > datetime.now(datetime_timezone.utc) + timedelta(hours=24):
        raise ImproperlyConfigured('WOOWANG_DEMO_EXPIRES_AT cannot exceed 24 hours from startup')

WOOWANG_MAX_BODY_BYTES = integer('WOOWANG_MAX_BODY_BYTES', 65536, minimum=4096, maximum=65536)
DATA_UPLOAD_MAX_MEMORY_SIZE = WOOWANG_MAX_BODY_BYTES
FILE_UPLOAD_MAX_MEMORY_SIZE = WOOWANG_MAX_BODY_BYTES
WOOWANG_TRUSTED_PROXY_CIDRS = csv('WOOWANG_TRUSTED_PROXY_CIDRS')
for value in WOOWANG_TRUSTED_PROXY_CIDRS:
    try:
        network = ipaddress.ip_network(value)
    except ValueError:
        raise ImproperlyConfigured('WOOWANG_TRUSTED_PROXY_CIDRS is invalid') from None
    if network.prefixlen == 0:
        raise ImproperlyConfigured('Trusting all proxy addresses is not allowed')
if WOOWANG_PRODUCTION and not WOOWANG_TRUSTED_PROXY_CIDRS:
    raise ImproperlyConfigured('WOOWANG_TRUSTED_PROXY_CIDRS must identify the actual proxy peer')
SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
USE_X_FORWARDED_HOST = False
SECURE_SSL_REDIRECT = WOOWANG_PRODUCTION
SECURE_REDIRECT_EXEMPT = [r'^api/v1/health/live/$']
SESSION_COOKIE_SECURE = WOOWANG_PRODUCTION
CSRF_COOKIE_SECURE = WOOWANG_PRODUCTION
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = 'DENY'
SECURE_HSTS_SECONDS = 31536000 if WOOWANG_PRODUCTION else 0
SECURE_HSTS_INCLUDE_SUBDOMAINS = False
SECURE_HSTS_PRELOAD = False

WOOWANG_REDIS_URL = os.environ.get('WOOWANG_REDIS_URL', '')
WOOWANG_REDIS_PASSWORD_FILE = os.environ.get('WOOWANG_REDIS_PASSWORD_FILE', '')
WOOWANG_REDIS_PASSWORD = os.environ.get('WOOWANG_REDIS_PASSWORD', '')
if WOOWANG_PRODUCTION and (not WOOWANG_REDIS_URL or not secret('WOOWANG_REDIS_PASSWORD')):
    raise ImproperlyConfigured('Authenticated WOOWANG_REDIS_URL and Redis password are required in production')
WOOWANG_RATE_NAMESPACE = os.environ.get('WOOWANG_RATE_NAMESPACE', 'woowang:security:v1')
for _name, _default in {
    'WOOWANG_SCAN_USER_PER_MINUTE': 5, 'WOOWANG_SCAN_USER_PER_HOUR': 30,
    'WOOWANG_SCAN_USER_PER_DAY': 100, 'WOOWANG_SCAN_IP_PER_MINUTE': 20,
    'WOOWANG_SCAN_GLOBAL_PER_MINUTE': 30, 'WOOWANG_SCAN_GLOBAL_PER_DAY': 1000,
    'WOOWANG_SCAN_USER_CONCURRENCY': 1, 'WOOWANG_SCAN_GLOBAL_CONCURRENCY': 2,
    'WOOWANG_SCAN_LEASE_SECONDS': 300, 'WOOWANG_LOGIN_IP_LIMIT': 20,
    'WOOWANG_LOGIN_USER_LIMIT': 5, 'WOOWANG_LOGIN_WINDOW_SECONDS': 900,
    'WOOWANG_SESSION_USER_PER_MINUTE': 60, 'WOOWANG_SESSION_IP_PER_MINUTE': 120,
    'WOOWANG_TOKEN_AUTH_IP_PER_MINUTE': 60, 'WOOWANG_TOKEN_AUTH_GLOBAL_PER_MINUTE': 600,
    'WOOWANG_LOGIN_GLOBAL_PER_MINUTE': 60, 'WOOWANG_LOGIN_GLOBAL_PER_HOUR': 1000,
}.items():
    globals()[_name] = integer(_name, _default)

for _name in ('OPENAI_API_KEY', 'NTS_SERVICE_KEY', 'FTC_SERVICE_KEY'):
    if os.environ.get(_name + '_FILE'):
        os.environ[_name] = secret(_name)

LANGUAGE_CODE = 'ko-kr'
TIME_ZONE = 'Asia/Seoul'
USE_I18N = True
USE_TZ = True
STATIC_URL = 'static/'
STATIC_ROOT = BASE_DIR / 'staticfiles'
DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'
LOGGING = {
    'version': 1, 'disable_existing_loggers': False,
    'handlers': {'console': {'class': 'logging.StreamHandler'}},
    'root': {'handlers': ['console'], 'level': 'INFO'},
    'loggers': {'scan': {'handlers': ['console'], 'level': 'INFO', 'propagate': False}},
}
