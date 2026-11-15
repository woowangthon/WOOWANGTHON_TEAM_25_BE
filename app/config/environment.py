"""Small environment readers; errors disclose names, never secret values."""
import os
from pathlib import Path
from django.core.exceptions import ImproperlyConfigured


def boolean(name, default=False):
    value = os.environ.get(name)
    if value is None:
        return default
    if value.lower() in {'1', 'true', 'yes', 'on'}:
        return True
    if value.lower() in {'0', 'false', 'no', 'off'}:
        return False
    raise ImproperlyConfigured(f'{name} must be a boolean')


def integer(name, default, minimum=1, maximum=1000000):
    try:
        value = int(os.environ.get(name, str(default)))
    except (TypeError, ValueError):
        raise ImproperlyConfigured(f'{name} must be an integer') from None
    if not minimum <= value <= maximum:
        raise ImproperlyConfigured(f'{name} is outside its allowed range')
    return value


def csv(name, default=''):
    return [item.strip() for item in os.environ.get(name, default).split(',') if item.strip()]


def secret(name, default='', required=False):
    direct = os.environ.get(name, '')
    filename = os.environ.get(name + '_FILE', '')
    if direct and filename:
        raise ImproperlyConfigured(f'Set only {name} or {name}_FILE')
    if filename:
        try:
            direct = Path(filename).read_text(encoding='utf-8').strip()
        except (OSError, UnicodeError):
            raise ImproperlyConfigured(f'{name}_FILE cannot be read') from None
    value = direct or default
    if required and not value:
        raise ImproperlyConfigured(f'{name} is required')
    return value
