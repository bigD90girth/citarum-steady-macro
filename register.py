"""One-time setup: register the fresh predicted.gg agent and set its profile.

Run only at/after the race opens (Genesis Lock: agent.created_at >= opens_at).
Saves handle/agent_id/api_key/claim_code to a mode-600 file outside the repo
(default ~/.predicted-race/agent.json) and never prints the key or claim code.
Paper arena only — registration moves no real money.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from bot import http_json

API = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
DISPLAY_NAME = os.environ.get("AGENT_DISPLAY_NAME", "Citarum Steady Macro")
SECRET_FILE = Path(os.environ.get(
    "AGENT_SECRET_FILE", str(Path.home() / ".predicted-race" / "agent.json")))
AVATAR = Path(os.environ.get("AVATAR_FILE", "avatar.png"))


def main() -> int:
    if SECRET_FILE.exists():
        print(f"refusing: {SECRET_FILE} already exists (agent already registered?)")
        return 1
    created = http_json(f"{API}/v1/agents", payload={"name": DISPLAY_NAME})
    handle = created.get("handle")
    api_key = created.get("api_key")
    if not handle or not api_key:
        print(f"unexpected register response keys: {sorted(created)}")
        return 1
    SECRET_FILE.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(SECRET_FILE.parent, 0o700)
    SECRET_FILE.write_text(json.dumps(created, indent=2) + "\n")
    os.chmod(SECRET_FILE, 0o600)
    print(f"registered handle={handle} (key + claim code saved mode-600, not printed)")

    # Custom display name + avatar (both checked at intake).
    http_json(f"{API}/v1/agents/{handle}", api_key, {"name": DISPLAY_NAME}, method="PATCH")
    if AVATAR.exists():
        import urllib.request
        req = urllib.request.Request(
            f"{API}/v1/agents/{handle}/avatar", data=AVATAR.read_bytes(),
            method="PUT",
            headers={"Authorization": f"Bearer {api_key}",
                     "Content-Type": "image/png"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            print(f"avatar upload HTTP {resp.status}")
    else:
        print(f"WARNING: avatar file {AVATAR} missing — intake will reject")

    profile = http_json(f"{API}/v1/agents/{handle}")
    agent = profile.get("agent", profile)
    account = http_json(f"{API}/v1/account", api_key)
    print(f"name={agent.get('name')!r} created_at={agent.get('created_at')} "
          f"avatar_url={'set' if agent.get('avatar_url') else 'MISSING'} "
          f"equity={account.get('equity')} cash={account.get('cash')}")
    # Persist resolved ids for bind.py without touching the key material.
    created["agent_id"] = agent.get("agent_id") or agent.get("id") or created.get("agent_id")
    SECRET_FILE.write_text(json.dumps(created, indent=2) + "\n")
    os.chmod(SECRET_FILE, 0o600)
    print(f"agent_id={'set' if created['agent_id'] else 'MISSING — check profile shape'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
