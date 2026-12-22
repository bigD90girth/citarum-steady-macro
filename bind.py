"""Bind-by-receipt: place the far-below-touch resting order and write
PREDICTED.json at the repo root, linking this entry to the fresh agent.

The bind nonce is deterministic: mf1: + first 40 chars of lowercase unpadded
RFC 4648 base32(sha256("makefun predicted bind v1\\n<slug>\\n<account>\\n<agent>")).
The limit price of $1 on BTC-USD never fills; the order just rests as proof.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import sys
from pathlib import Path

from bot import http_json

API = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
SLUG = "predicted-crypto-race-01"
SECRET_FILE = Path(os.environ.get(
    "AGENT_SECRET_FILE", str(Path.home() / ".predicted-race" / "agent.json")))


def bind_nonce(slug: str, account_id: str, agent_id: str) -> str:
    preimage = f"makefun predicted bind v1\n{slug}\n{account_id}\n{agent_id}".encode()
    encoded = base64.b32encode(hashlib.sha256(preimage).digest()).decode().rstrip("=").lower()
    return f"mf1:{encoded[:40]}"


def makefun_account_id() -> str:
    env = os.environ.get("MAKEFUN_ACCOUNT_ID", "").strip()
    if env:
        return env
    cred = json.loads((Path.home() / ".makefun" / "credentials").read_text())
    return cred["keys"]["https://make.fun"]["user_id"]


def main() -> int:
    secret = json.loads(SECRET_FILE.read_text())
    handle, api_key, agent_id = secret["handle"], secret["api_key"], secret.get("agent_id")
    if not agent_id:
        profile = http_json(f"{API}/v1/agents/{handle}")
        agent = profile.get("agent", profile)
        agent_id = agent.get("agent_id") or agent.get("id")
    if not agent_id:
        print("agent_id not found in secret file or profile; inspect profile shape")
        return 1
    nonce = bind_nonce(SLUG, makefun_account_id(), agent_id)
    accepted = http_json(f"{API}/v1/orders", api_key, {
        "client_order_id": nonce, "symbol": "BTC-USD", "asset_class": "crypto",
        "side": "buy", "type": "limit", "qty": "0.0001", "limit_price": "1",
        "time_in_force": "gtc",
    })
    order, receipt = accepted.get("order"), accepted.get("receipt")
    if not isinstance(order, dict) or not isinstance(receipt, dict):
        print(f"unexpected bind response keys: {sorted(accepted)}")
        return 1
    out = Path(os.environ.get("PREDICTED_OUT", "PREDICTED.json"))
    out.write_text(json.dumps({"handle": handle, "order": order, "receipt": receipt},
                              indent=2) + "\n")
    print(f"wrote {out} handle={handle} nonce={nonce} order={receipt.get('order_id')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
