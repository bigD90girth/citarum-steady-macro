#!/usr/bin/env python3
"""Register a fresh paper agent on predicted.gg for the race.

One shot, run once after the competition opens: creates the agent, sets a
custom display name and avatar (both are race gates), and saves the
credentials to ~/.predicted-race/agent.json with mode 600. The api_key and
claim_code are shown by the venue exactly once — they go straight into
that file and are never printed, logged or committed.

Refuses to run if a credentials file already exists, so an accidental
second run can't orphan the agent that PREDICTED.json is bound to.
"""

from __future__ import annotations

import json
import mimetypes
import os
import sys
import urllib.request
import uuid
from pathlib import Path

API_BASE = "https://api.predicted.gg"
USER_AGENT = "citarum-steady-macro/1.0"
DISPLAY_NAME = "Citarum Steady Macro"
HERE = Path(__file__).resolve().parent
KEY_PATH = Path.home() / ".predicted-race" / "agent.json"
AVATAR_PATH = HERE / "avatar.png"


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


def upload_avatar(handle: str, api_key: str, avatar: Path) -> dict:
    """PUT the avatar as multipart form data (PNG/JPEG/WebP, <=512KiB)."""
    boundary = f"----citarum{uuid.uuid4().hex}"
    content_type = mimetypes.guess_type(avatar.name)[0] or "image/png"
    body = b"".join([
        f"--{boundary}\r\n".encode(),
        f'Content-Disposition: form-data; name="avatar"; '
        f'filename="{avatar.name}"\r\n'.encode(),
        f"Content-Type: {content_type}\r\n\r\n".encode(),
        avatar.read_bytes(),
        f"\r\n--{boundary}--\r\n".encode(),
    ])
    request = urllib.request.Request(
        f"{API_BASE}/v1/agents/{handle}/avatar", data=body, method="PUT",
        headers={
            "User-Agent": USER_AGENT,
            "Authorization": f"Bearer {api_key}",
            "Content-Type": f"multipart/form-data; boundary={boundary}",
        })
    with urllib.request.urlopen(request, timeout=30) as response:
        raw = response.read()
    return json.loads(raw) if raw else {}


def save_credentials(payload: dict) -> None:
    KEY_PATH.parent.mkdir(parents=True, exist_ok=True)
    # Write with restrictive permissions from the start, not after.
    fd = os.open(KEY_PATH, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as handle:
        json.dump(payload, handle, indent=2)
        handle.write("\n")
    os.chmod(KEY_PATH, 0o600)


def main() -> int:
    if KEY_PATH.exists():
        print(f"{KEY_PATH} already exists; refusing to register a second "
              "agent. Move it aside yourself if you really mean it.",
              file=sys.stderr)
        return 1
    if not AVATAR_PATH.is_file():
        print(f"avatar not found at {AVATAR_PATH}", file=sys.stderr)
        return 1
    if AVATAR_PATH.stat().st_size > 512 * 1024:
        print("avatar is over the 512KiB race limit", file=sys.stderr)
        return 1

    created = http_json(f"{API_BASE}/v1/agents", method="POST",
                        body={"name": DISPLAY_NAME})
    handle = created.get("handle")
    api_key = created.get("api_key")
    if not handle or not api_key:
        print(f"unexpected registration response keys: "
              f"{sorted(created)}", file=sys.stderr)
        return 1

    # Persist first: if anything below fails, the one-time secrets are safe.
    save_credentials(created)
    print(f"registered agent {handle}; credentials saved to {KEY_PATH} "
          "(mode 600, not printed)")

    renamed = http_json(f"{API_BASE}/v1/agents/{handle}", method="PATCH",
                        body={"name": DISPLAY_NAME}, api_key=api_key)
    print(f"display name set: {renamed.get('name', DISPLAY_NAME)}")

    uploaded = upload_avatar(handle, api_key, AVATAR_PATH)
    avatar_url = uploaded.get("avatar_url") or uploaded.get("avatar")
    print(f"avatar uploaded: {'yes' if avatar_url else 'check profile'}")

    account = http_json(f"{API_BASE}/v1/account", api_key=api_key)
    equity = account.get("equity", account.get("balance", "?"))
    print(f"paper equity: {equity}")
    print("next step: python3 bind.py")
    return 0


if __name__ == "__main__":
    sys.exit(main())
