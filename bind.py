#!/usr/bin/env python3
"""Bind this repo to the predicted.gg agent, the race's way.

The competition needs proof that the GitHub repo and the paper-trading
agent belong to the same entrant. The proof is a resting limit order whose
client_order_id carries a nonce derived from the agent handle and the repo
URL: mf1:<base32(sha256("mf1|<handle>|<repo-url>"))>, first 40 chars,
lowercase, no padding. The order itself is deliberately harmless — $1 limit
price on BTC, far below market, so it rests unfilled — and the venue's
signed receipt for it goes into PREDICTED.json at the repo root, next to
the handle and the order record. main.py later copies that file to the
checker's output directory.

Run once, after register.py and before the first real trade, so
PREDICTED.json is inside the submitted commit. The API key is read from
~/.predicted-race/agent.json and never printed.
"""

from __future__ import annotations

import base64
import hashlib
import json
import sys
import urllib.request
from pathlib import Path

API_BASE = "https://api.predicted.gg"
USER_AGENT = "citarum-steady-macro/1.0"
REPO_URL = "https://github.com/bigD90girth/citarum-steady-macro"
HERE = Path(__file__).resolve().parent
KEY_PATH = Path.home() / ".predicted-race" / "agent.json"
OUTPUT_PATH = HERE / "PREDICTED.json"


def bind_nonce(handle: str, repo_url: str = REPO_URL) -> str:
    """mf1:<40 lowercase base32 chars> over sha256 of the binding string."""
    digest = hashlib.sha256(f"mf1|{handle}|{repo_url}".encode()).digest()
    encoded = base64.b32encode(digest).decode().lower().rstrip("=")
    return f"mf1:{encoded[:40]}"


def http_json(url: str, method: str = "GET", body: dict | None = None,
              api_key: str | None = None) -> dict:
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    request = urllib.request.Request(url, data=data, headers=headers,
                                     method=method)
    with urllib.request.urlopen(request, timeout=30) as response:
        raw = response.read()
    return json.loads(raw) if raw else {}


def load_credentials() -> dict:
    try:
        return json.loads(KEY_PATH.read_text())
    except (OSError, ValueError) as exc:
        raise SystemExit(f"cannot read {KEY_PATH}: {exc} "
                         "(run register.py first)")


def main() -> int:
    credentials = load_credentials()
    handle = credentials.get("handle")
    api_key = credentials.get("api_key")
    if not handle or not api_key:
        print(f"{KEY_PATH} is missing handle/api_key", file=sys.stderr)
        return 1
    if OUTPUT_PATH.exists():
        print("PREDICTED.json already exists; refusing to re-bind. "
              "Delete it yourself if you really mean it.", file=sys.stderr)
        return 1

    nonce = bind_nonce(handle)
    order_body = {
        "symbol": "BTC-USD",
        "side": "buy",
        "type": "limit",
        "qty": "0.0001",
        "limit_price": "1",
        "time_in_force": "gtc",
        "client_order_id": nonce,
    }
    response = http_json(f"{API_BASE}/v1/orders", method="POST",
                         body=order_body, api_key=api_key)
    # The venue returns the order plus a signed receipt; tolerate either a
    # nested {"order": ..., "receipt": ...} or a flat order record.
    order = response.get("order", response)
    receipt = response.get("receipt", {})
    if order.get("client_order_id") != nonce:
        print("venue response did not echo the bind nonce; not writing "
              "PREDICTED.json", file=sys.stderr)
        return 1

    payload = {"handle": handle, "order": order, "receipt": receipt}
    OUTPUT_PATH.write_text(json.dumps(payload, indent=2) + "\n")
    print(f"bound {handle} to {REPO_URL}")
    print(f"bind order {order.get('id', '?')} status "
          f"{order.get('status', '?')} (resting, unfilled by design)")
    print(f"wrote {OUTPUT_PATH}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
