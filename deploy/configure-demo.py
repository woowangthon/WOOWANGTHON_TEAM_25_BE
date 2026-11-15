"""Configure an explicit, short demo window without printing environment values.

Run on the server as the owner of deploy/.env.woowang. This tool edits only four
nonsecret demo settings. It neither starts containers nor contacts any service.
"""

import argparse
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import re
import stat
import tempfile


DEMO_KEYS = (
    "WOOWANG_DEMO_ENABLED", "WOOWANG_DEMO_EXPIRES_AT",
    "WOOWANG_DEMO_MAX_DEVICES", "WOOWANG_DEMO_DAILY_LIMIT",
)
ASSIGNMENT = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=")


def bounded_integer(maximum):
    def parse(value):
        try:
            number = int(value)
        except ValueError:
            raise argparse.ArgumentTypeError(f"Use an integer from 1 to {maximum}") from None
        if not 1 <= number <= maximum:
            raise argparse.ArgumentTypeError(f"Use an integer from 1 to {maximum}")
        return number
    return parse


def validate_path(path):
    if any(candidate.is_symlink() for candidate in (path, *path.parents)):
        raise ValueError("Refusing a symlink environment path")
    try:
        original = path.stat()
    except OSError:
        raise ValueError("Create deploy/.env.woowang from environment.example first") from None
    if not stat.S_ISREG(original.st_mode):
        raise ValueError("The environment file must be a regular file")
    if original.st_size > 1024 * 1024:
        raise ValueError("The environment file is unexpectedly large")
    return original


def updated_text(text, updates):
    written = set()
    lines = []
    for line in text.splitlines(keepends=True):
        match = ASSIGNMENT.match(line)
        key = match.group(1) if match else None
        if key in updates:
            if key not in written:
                lines.append(f"{key}={updates[key]}\n")
                written.add(key)
        else:
            lines.append(line)
    result = "".join(lines)
    missing = [key for key in updates if key not in written]
    if missing and result and not result.endswith(("\n", "\r")):
        result += "\n"
    result += "".join(f"{key}={updates[key]}\n" for key in missing)
    return result


def configure(path, *, enabled, hours=4, max_devices=20, daily_limit=100, now=None):
    if (type(hours) is not int or not 1 <= hours <= 4
            or type(max_devices) is not int or not 1 <= max_devices <= 20
            or type(daily_limit) is not int or not 1 <= daily_limit <= 100):
        raise ValueError("Demo settings exceed the supported short-demo limits")
    path = path.expanduser().absolute()
    original = validate_path(path)
    updates = {"WOOWANG_DEMO_ENABLED": "1" if enabled else "0"}
    if enabled:
        instant = now or datetime.now(timezone.utc)
        if instant.tzinfo is None or instant.utcoffset() is None:
            raise ValueError("The demo clock must include a timezone")
        deadline = (instant.astimezone(timezone.utc) + timedelta(hours=hours)).replace(microsecond=0)
        updates.update({
            "WOOWANG_DEMO_EXPIRES_AT": deadline.isoformat().replace("+00:00", "Z"),
            "WOOWANG_DEMO_MAX_DEVICES": str(max_devices),
            "WOOWANG_DEMO_DAILY_LIMIT": str(daily_limit),
        })
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(fd, "r", encoding="utf-8", newline="") as stream:
        opened = os.fstat(stream.fileno())
        if (opened.st_dev, opened.st_ino) != (original.st_dev, original.st_ino):
            raise ValueError("The environment file changed; try again")
        content = updated_text(stream.read(), updates)
    fd, temporary_name = tempfile.mkstemp(prefix=".env.woowang.demo-", dir=path.parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        current = validate_path(path)
        if (current.st_dev, current.st_ino) != (original.st_dev, original.st_ino):
            raise ValueError("The environment file changed; try again")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return updates


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path, default=Path(__file__).resolve().parent / ".env.woowang")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--hours", type=bounded_integer(4), default=4, help="Enable for 1-4 hours from this command (default: 4)")
    mode.add_argument("--disable", action="store_true", help="Disable new and existing demo access after API recreation")
    parser.add_argument("--max-devices", type=bounded_integer(20), default=20)
    parser.add_argument("--daily-limit", type=bounded_integer(100), default=100)
    args = parser.parse_args()
    os.umask(0o077)
    try:
        result = configure(args.env_file, enabled=not args.disable, hours=args.hours,
                           max_devices=args.max_devices, daily_limit=args.daily_limit)
    except (OSError, UnicodeError, ValueError):
        # Existing env files can contain unrelated secrets. Never print file
        # contents or exception repr, even when decoding or I/O fails.
        parser.exit(1, "Configuration failed. Check the existing regular UTF-8 env file and its ownership; contents omitted.\n")
    if args.disable:
        print("Demo disabled in configuration. Recreate the API to apply.")
    else:
        print(f"Demo enabled until {result['WOOWANG_DEMO_EXPIRES_AT']} (UTC); "
              f"max devices {args.max_devices}; daily scans {args.daily_limit}.")
        print("Recreate the API to apply. Restarting it later will not extend this deadline.")
    print("Only demo settings were updated; no environment contents or credentials were printed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
