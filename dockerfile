FROM python:3.13-slim-bookworm

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

RUN groupadd --gid 10001 woowang \
    && useradd --uid 10001 --gid 10001 --no-create-home --home-dir /nonexistent woowang

WORKDIR /app
COPY requirements.txt /app/requirements.txt
RUN --mount=type=secret,id=build_ca_bundle,target=/run/secrets/build_ca_bundle \
    if [ -f /run/secrets/build_ca_bundle ]; then export PIP_CERT=/run/secrets/build_ca_bundle; fi; \
    python -m pip install --no-cache-dir -r /app/requirements.txt

COPY --chown=10001:10001 app/ /app/
COPY --chown=10001:10001 deploy/gunicorn.conf.py /app/gunicorn.conf.py
COPY --chown=10001:10001 deploy/entrypoint.sh /app/entrypoint.sh
RUN chmod 0555 /app/entrypoint.sh

USER 10001:10001
EXPOSE 8000
ENTRYPOINT ["/app/entrypoint.sh"]
CMD ["gunicorn", "--config", "/app/gunicorn.conf.py", "config.wsgi:application"]
