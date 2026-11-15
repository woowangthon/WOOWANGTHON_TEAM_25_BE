"""Create private Docker secret files without printing their values.

Existing values are preserved. API key prompts are opt-in and never command-line
arguments. The private parent (0700) protects host files; 0444 is deliberate so
the non-root API can read file-backed Compose secrets, which keep host modes.
"""

import argparse
import getpass
import os
from pathlib import Path
import secrets
import stat
import tempfile


def write_new(path, value):
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o400)
    except FileExistsError:
        if path.is_symlink() or not path.is_file():
            raise SystemExit(f"Refusing a non-regular secret file: {path.name}")
        return False
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
        stream.write(value + "\n")
    path.chmod(0o444)
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, default=Path(__file__).resolve().parent / "secrets")
    parser.add_argument("--set-openai", action="store_true")
    parser.add_argument("--set-nts", action="store_true")
    parser.add_argument("--set-ftc", action="store_true")
    args = parser.parse_args()
    os.umask(0o077)
    directory = args.directory.expanduser().absolute()
    if directory.is_symlink():
        raise SystemExit("Refusing a symlink secret directory")
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    directory.chmod(0o700)
    created = []
    for name in ("django_secret_key", "postgres_password", "redis_password"):
        if write_new(directory / name, secrets.token_urlsafe(48)):
            created.append(name)
    for name in ("openai_api_key", "nts_service_key", "ftc_service_key"):
        if write_new(directory / name, ""):
            created.append(name)
    password = (directory / "redis_password").read_text(encoding="utf-8").strip()
    if not password or any(not (character.isascii() and (character.isalnum() or character in "_-")) for character in password):
        raise SystemExit("Redis secret must be a nonempty URL-safe generated value")
    redis_config = "\n".join((
        "bind 0.0.0.0", "port 6379", "protected-mode yes", f"requirepass {password}",
        "appendonly yes", "appendfsync everysec", 'save ""',
        "maxmemory 64mb", "maxmemory-policy noeviction", "dir /data", 'logfile ""',
    ))
    if write_new(directory / "redis_config", redis_config):
        created.append("redis_config")
    for name, enabled in (("openai_api_key", args.set_openai), ("nts_service_key", args.set_nts), ("ftc_service_key", args.set_ftc)):
        if not enabled:
            continue
        value = getpass.getpass(f"{name} (not echoed): ").strip()
        if not value or "\n" in value or "\r" in value or "\x00" in value:
            raise SystemExit("A nonempty single-line credential is required")
        fd, temporary = tempfile.mkstemp(prefix=".credential-", dir=directory)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
                stream.write(value + "\n")
            Path(temporary).chmod(0o444)
            os.replace(temporary, directory / name)
        finally:
            Path(temporary).unlink(missing_ok=True)
        print(f"Updated {name}; value omitted")
    for name in ("django_secret_key", "postgres_password", "redis_password", "redis_config", "openai_api_key", "nts_service_key", "ftc_service_key"):
        path = directory / name
        if path.is_symlink() or not stat.S_ISREG(path.stat().st_mode):
            raise SystemExit(f"Refusing a non-regular secret file: {name}")
        path.chmod(0o444)
    print(f"Secret directory ready; {len(created)} files created, existing values preserved")
    print("No credential values were printed. Keep the parent directory private.")


if __name__ == "__main__":
    main()
