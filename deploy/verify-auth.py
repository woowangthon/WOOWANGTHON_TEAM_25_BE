"""User-run deployment check. Never prints passwords or bearer tokens.

--check-quota submits six minimal scans to a fresh test account. Those requests
contain no business data, page text or site observations, so external analysis
APIs have no input to query. Requests still count against the scan quota.
"""

import argparse
import getpass
import sys
import requests


def production_base_url(value):
    allowed = {
        "https://yeong.dev/woowang", "https://yeong.dev/woowang/",
        "https://yeong.dev:443/woowang", "https://yeong.dev:443/woowang/",
    }
    if value not in allowed:
        raise ValueError("Use the production API base https://yeong.dev/woowang")
    return "https://yeong.dev/woowang"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="https://yeong.dev/woowang")
    parser.add_argument("--username", required=True)
    parser.add_argument("--check-quota", action="store_true")
    args = parser.parse_args()
    try:
        base = production_base_url(args.base_url)
    except ValueError as error:
        parser.error(str(error))
    payload = {"url": "https://example.com", "business_info": {}}
    client = requests.Session()
    client.trust_env = False
    client.headers["Content-Type"] = "application/json"
    token = None
    try:
        response = client.post(base + "/api/v1/scan/", json=payload, timeout=15, allow_redirects=False)
        print(f"Unauthenticated scan: HTTP {response.status_code} (expected 401)")
        if response.status_code != 401:
            raise RuntimeError("Unauthenticated protection did not return 401")
        password = getpass.getpass("Account password (not echoed): ")
        response = client.post(base + "/api/v1/auth/login/", json={"username": args.username, "password": password}, timeout=15, allow_redirects=False)
        password = None
        print(f"Login: HTTP {response.status_code}")
        response.raise_for_status()
        token = response.json().get("token")
        if not isinstance(token, str) or not token:
            raise RuntimeError("Login returned no usable token")
        client.headers["Authorization"] = "Bearer " + token
        response = client.get(base + "/api/v1/auth/me/", timeout=15, allow_redirects=False)
        print(f"Authenticated identity check: HTTP {response.status_code} (expected 200)")
        if response.status_code != 200:
            raise RuntimeError("Authenticated identity check did not return 200")
        if args.check_quota:
            statuses = []
            for index in range(6):
                response = client.post(base + "/api/v1/scan/", json=payload, timeout=30, allow_redirects=False)
                statuses.append(response.status_code)
                retry = response.headers.get("Retry-After", "-")
                print(f"Minimal scan {index + 1}: HTTP {response.status_code}; Retry-After={retry}")
            if statuses != [200] * 5 + [429]:
                raise RuntimeError("Expected five 200 responses then 429; use an idle, fresh-quota test account and check global usage")
        response = client.post(base + "/api/v1/auth/logout/", json={}, timeout=15, allow_redirects=False)
        print(f"Logout: HTTP {response.status_code}")
        if response.status_code != 204:
            raise RuntimeError("Logout did not return 204")
        token = None
        response = client.get(base + "/api/v1/auth/me/", timeout=15, allow_redirects=False)
        print(f"Revoked token: HTTP {response.status_code} (expected 401)")
        if response.status_code != 401:
            raise RuntimeError("Logged-out token was accepted")
    except (requests.RequestException, ValueError, RuntimeError) as error:
        # Request exceptions can carry URLs or response objects. Do not print
        # their repr, response body, request headers or request body.
        print(f"Verification failed: {type(error).__name__}. Check server status and safe logs; secrets omitted.", file=sys.stderr)
        return 1
    finally:
        if token:
            try:
                client.post(base + "/api/v1/auth/logout/", json={}, timeout=15, allow_redirects=False)
            except requests.RequestException:
                pass
        client.headers.pop("Authorization", None)
        client.close()
    print("Verification passed. No password, token or API key was printed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
