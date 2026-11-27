# /// script
# requires-python = ">=3.12"
# dependencies = ["telethon"]
# ///
"""Print the quiz group's members as JSON {user_id: display name}.

The Bot API cannot list members, so this reads them through the host's own Telegram
account (a Telethon session). Paths come from state/members.env (not in git):
  TG_ENV=<file with TG_API_ID=… and TG_API_HASH=…>
  TG_SESSION=<path to a logged-in .session file>
It works on a copy of the session file so it never locks the original.
"""

import asyncio
import json
import os
import shutil
import sys
from pathlib import Path

from telethon import TelegramClient

ROOT = Path(__file__).resolve().parent.parent
COPY = ROOT / f"state/tg-members-{os.getpid()}.session"  # per run: two refreshes must not share one copy
AVATARS = ROOT / "state/avatars"


async def main() -> None:
    def kv(path: Path) -> dict:
        return dict(line.split("=", 1) for line in path.read_text().split() if "=" in line)

    paths = kv(ROOT / "state/members.env")
    env = kv(Path(paths["TG_ENV"]).expanduser())
    cfg = json.loads((ROOT / "state/config.group.json").read_text())
    AVATARS.mkdir(parents=True, exist_ok=True)
    shutil.copy(Path(paths["TG_SESSION"]).expanduser(), COPY)
    COPY.chmod(0o600)
    out = {}
    try:
        client = TelegramClient(str(COPY.with_suffix("")), int(env["TG_API_ID"]), env["TG_API_HASH"])
        await client.connect()
        async for u in client.iter_participants(int(cfg["chat_id"])):
            if u.bot:
                continue
            name = " ".join(x for x in (u.first_name, u.last_name) if x) or (u.username or str(u.id))
            av = AVATARS / f"{u.id}.jpg"
            if u.photo and not av.exists():
                try:
                    await client.download_profile_photo(u, file=str(av), download_big=False)
                except Exception:  # noqa: BLE001 - an avatar is a nicety
                    pass
            out[str(u.id)] = {"name": name, "username": u.username, "avatar": av.exists()}
        await client.disconnect()
    finally:
        COPY.unlink(missing_ok=True)  # a copy of a login session must not linger in the quiz folder
    json.dump(out, sys.stdout, ensure_ascii=False)


asyncio.run(main())
