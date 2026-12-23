#!/usr/bin/env python3
"""
Run this once each trading morning (Upstox access tokens expire daily at
3:30 AM IST). It opens your browser to the Upstox login page, catches the
redirect locally, exchanges the authorization code for an access token,
and writes UPSTOX_ACCESS_TOKEN into your .env file for you.

Requires in your environment (or .env): UPSTOX_API_KEY, UPSTOX_API_SECRET,
UPSTOX_REDIRECT_URI (must exactly match the redirect URI configured on
your Upstox developer app — e.g. http://127.0.0.1:3000/callback).

Usage:
    python scripts/get_access_token.py
"""
from __future__ import annotations

import http.server
import os
import re
import sys
import threading
import urllib.parse
import webbrowser

import requests

try:
    from dotenv import load_dotenv, set_key
    load_dotenv()
except ImportError:
    def set_key(path, key, value):
        lines = []
        if os.path.exists(path):
            with open(path) as f:
                lines = f.readlines()
        lines = [l for l in lines if not l.startswith(f"{key}=")]
        lines.append(f"{key}={value}\n")
        with open(path, "w") as f:
            f.writelines(lines)

AUTH_URL = "https://api.upstox.com/v2/login/authorization/dialog"
TOKEN_URL = "https://api.upstox.com/v2/login/authorization/token"
ENV_PATH = os.path.join(os.path.dirname(__file__), "..", ".env")

_auth_code: dict[str, str] = {}


class CallbackHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        qs = urllib.parse.urlparse(self.path).query
        params = urllib.parse.parse_qs(qs)
        if "code" in params:
            _auth_code["code"] = params["code"][0]
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"<h2>Logged in. You can close this tab and return to the terminal.</h2>")
        else:
            self.send_response(400)
            self.end_headers()
            self.wfile.write(b"No authorization code received.")

    def log_message(self, *a):
        pass  # keep stdout clean


def main():
    api_key = os.environ.get("UPSTOX_API_KEY")
    api_secret = os.environ.get("UPSTOX_API_SECRET")
    redirect_uri = os.environ.get("UPSTOX_REDIRECT_URI")
    if not all([api_key, api_secret, redirect_uri]):
        print("Set UPSTOX_API_KEY, UPSTOX_API_SECRET and UPSTOX_REDIRECT_URI "
              "(in your environment or .env) first.", file=sys.stderr)
        sys.exit(1)

    m = re.match(r"https?://([^:/]+):?(\d+)?", redirect_uri)
    host, port = m.group(1), int(m.group(2) or 80)

    server = http.server.HTTPServer((host, port), CallbackHandler)
    t = threading.Thread(target=server.handle_request, daemon=True)
    t.start()

    url = (f"{AUTH_URL}?response_type=code&client_id={api_key}"
           f"&redirect_uri={urllib.parse.quote(redirect_uri, safe='')}")
    print(f"Opening browser for Upstox login:\n{url}\n")
    webbrowser.open(url)

    t.join(timeout=180)
    if "code" not in _auth_code:
        print("Timed out waiting for login. Try again.", file=sys.stderr)
        sys.exit(1)

    resp = requests.post(TOKEN_URL, headers={"accept": "application/json"}, data={
        "code": _auth_code["code"], "client_id": api_key, "client_secret": api_secret,
        "redirect_uri": redirect_uri, "grant_type": "authorization_code",
    })
    resp.raise_for_status()
    data = resp.json()
    token = data.get("access_token")
    if not token:
        print(f"No access_token in response: {data}", file=sys.stderr)
        sys.exit(1)

    set_key(ENV_PATH, "UPSTOX_ACCESS_TOKEN", token)
    print(f"\nAccess token saved to {ENV_PATH}.\n"
          f"It expires at 3:30 AM IST tomorrow — re-run this script each trading morning.")


if __name__ == "__main__":
    main()
