#!/bin/sh
set -eu
umask 077
# Database migrations are a separate one-off deployment command, not a race
# between Gunicorn workers. Settings read secrets from /run/secrets directly.
exec "$@"
