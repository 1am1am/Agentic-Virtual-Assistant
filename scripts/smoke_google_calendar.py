"""Verifies OAuth scopes, freeBusy.query and revoke on localhost (DEV-07).

Owner: M7 | Layer: edge | Status: implemented (T7.2)
Composition root / edge code.
Module doc: docs/modules/M07_Recommendation_and_Google_Calendar.md
"""

from __future__ import annotations

import argparse
import os
import sys
import time
import webbrowser
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse

from app.config import get_settings
from app.core import timeutil
from app.modules.calendar import google_client, oauth


def _run_fake_smoke() -> int:
    client = google_client.FakeGoogleClient()
    state = oauth.generate_state()
    verifier = oauth.generate_code_verifier()
    challenge = oauth.make_code_challenge(verifier)
    auth_url = client.authorization_url(state, challenge)
    tokens = client.exchange_code("fake-code", verifier)
    calendars = client.list_calendars(tokens.access_token)
    now = timeutil.now()
    busy = client.free_busy(tokens.access_token, ["primary"], now, now + timedelta(days=60))
    client.revoke(tokens.refresh_token)
    print(f"[fake] auth_url={auth_url}")
    print(f"[fake] scopes={tokens.scopes}")
    print(f"[fake] calendars={[c.name for c in calendars]}")
    print(f"[fake] busy_intervals={len(busy)}")
    for item in busy[:5]:
        print(f"  - {item.start.isoformat()} -> {item.end.isoformat()}")
    print("[fake] revoke=ok")
    return 0


def _capture_callback(redirect_uri: str, *, timeout_seconds: float = 180.0) -> dict[str, str]:
    parsed = urlparse(redirect_uri)
    host = parsed.hostname or "localhost"
    port = parsed.port or 8000
    expected_path = parsed.path or "/calendar/oauth/callback"
    captured: dict[str, str] = {}
    callback_received = False

    class CallbackHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            nonlocal callback_received
            req = urlparse(self.path)
            if req.path != expected_path:
                self.send_response(404)
                self.end_headers()
                return
            params = parse_qs(req.query)
            for key in ("code", "state", "error"):
                if key in params and params[key]:
                    captured[key] = params[key][0]
            callback_received = True
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(
                b"<html><body><h3>Da nhan phan hoi OAuth. Hay quay lai terminal.</h3></body></html>"
            )

        def log_message(self, format: str, *args: Any) -> None:
            del format, args

    server = HTTPServer((host, port), CallbackHandler)
    server.timeout = 1.0
    deadline = time.monotonic() + timeout_seconds
    try:
        while not callback_received and time.monotonic() < deadline:
            server.handle_request()
    finally:
        server.server_close()
    return captured


def _run_real_smoke(*, no_browser: bool = False) -> int:
    settings = get_settings()
    client_id = settings.google_oauth_client_id.strip()
    client_secret = settings.google_oauth_client_secret.get_secret_value().strip()
    redirect_uri = settings.google_oauth_redirect_uri.strip()
    if not client_id or not client_secret or not redirect_uri:
        print(
            "Missing GOOGLE_OAUTH_CLIENT_ID / GOOGLE_OAUTH_CLIENT_SECRET / GOOGLE_OAUTH_REDIRECT_URI in .env",
            file=sys.stderr,
        )
        return 1
    if redirect_uri.startswith("http://localhost"):
        os.environ.setdefault("OAUTHLIB_INSECURE_TRANSPORT", "1")
    client = google_client.RealGoogleClient(
        client_id=client_id,
        client_secret=client_secret,
        redirect_uri=redirect_uri,
    )

    state = oauth.generate_state()
    verifier = oauth.generate_code_verifier()
    challenge = oauth.make_code_challenge(verifier)
    auth_url = client.authorization_url(state, challenge)
    print(f"Open this URL in your browser:\n{auth_url}")
    if not no_browser:
        webbrowser.open(auth_url)

    captured = _capture_callback(redirect_uri)
    if captured.get("error"):
        print(f"OAuth denied/error: {captured['error']}", file=sys.stderr)
        return 1
    if not oauth.verify_state(captured.get("state"), state):
        print("OAuth state mismatch!", file=sys.stderr)
        return 1
    code = captured.get("code", "")
    tokens = client.exchange_code(code, verifier)
    print(f"Granted scopes: {tokens.scopes}")
    if (
        oauth.FREEBUSY_SCOPE not in tokens.scopes
        and oauth.READONLY_FALLBACK_SCOPE not in tokens.scopes
    ):
        print("Missing required free/busy calendar scope in Google token.", file=sys.stderr)
        try:
            client.revoke(tokens.refresh_token)
        except Exception as exc:
            print(f"Best-effort revoke failed: {type(exc).__name__}", file=sys.stderr)
        return 1

    calendars = client.list_calendars(tokens.access_token)
    print(f"Calendars ({len(calendars)}): {[c.name for c in calendars]}")

    now = timeutil.now()
    busy = client.free_busy(tokens.access_token, ["primary"], now, now + timedelta(days=60))
    print(f"Busy intervals on primary (60d): {len(busy)}")
    for item in busy:
        print(f"  - {item.start.isoformat()} -> {item.end.isoformat()}")

    client.revoke(tokens.refresh_token)
    print("Revoked test token successfully.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Verify Google Calendar OAuth, freeBusy, and revoke."
    )
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--fake", action="store_true", help="Run offline smoke check against FakeGoogleClient."
    )
    mode_group.add_argument(
        "--real", action="store_true", help="Run live smoke check against Google Calendar API."
    )
    parser.add_argument(
        "--no-browser", action="store_true", help="Do not launch browser automatically."
    )
    args = parser.parse_args(argv)
    if args.fake:
        return _run_fake_smoke()
    if not args.real and get_settings().google_calendar_mode == "fake":
        print(
            "[info] GOOGLE_CALENDAR_MODE=fake -> running fake smoke check (pass --real to test Google API)"
        )
        return _run_fake_smoke()
    return _run_real_smoke(no_browser=args.no_browser)


if __name__ == "__main__":
    raise SystemExit(main())
