"""
dump.py — dump all messages from all Mattermost channels you have access to
into a JSONL file.

Uses Mattermost REST API v4. Credentials are read from environment variables
(MM_URL / MM_LOGIN / MM_PASSWORD), or from a .env file in the project root.

Usage:
    python3 dump.py                       # full dump
    python3 dump.py --since 2025-01-01    # only posts after this date
    python3 dump.py --since-last-run      # continue from the previous run
"""
import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

try:
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).parent / ".env")
except ImportError:
    pass

DATA_DIR = Path(__file__).parent / "data"
MESSAGES_FILE = DATA_DIR / "messages.jsonl"
STATE_FILE = DATA_DIR / "dump_state.json"


def load_credentials():
    url = os.environ.get("MM_URL")
    login = os.environ.get("MM_LOGIN")
    password = os.environ.get("MM_PASSWORD")
    if not (url and login and password):
        sys.exit(
            "error: set MM_URL, MM_LOGIN, MM_PASSWORD environment variables "
            "(or put them in a .env file — see .env.example)"
        )
    return url, login, password


class MM:
    def __init__(self, base_url, login, password):
        self.base = base_url.rstrip("/")
        self.s = requests.Session()
        r = self.s.post(
            f"{self.base}/api/v4/users/login",
            json={"login_id": login, "password": password},
            timeout=30,
        )
        r.raise_for_status()
        self.token = r.headers["Token"]
        self.s.headers["Authorization"] = f"Bearer {self.token}"
        self.me = r.json()
        print(f"logged in as {self.me['username']} (id={self.me['id']})")

    def get(self, path, **params):
        r = self.s.get(f"{self.base}/api/v4{path}", params=params, timeout=60)
        r.raise_for_status()
        return r.json()

    def my_teams(self):
        return self.get(f"/users/me/teams")

    def my_channels(self, team_id):
        return self.get(f"/users/{self.me['id']}/teams/{team_id}/channels")

    def channel_posts(self, channel_id, since_ms=0):
        per_page = 200
        page = 0
        out = []
        while True:
            params = {"page": page, "per_page": per_page}
            if since_ms:
                params["since"] = since_ms
            data = self.get(f"/channels/{channel_id}/posts", **params)
            posts = data.get("posts", {})
            order = data.get("order", [])
            if not order:
                break
            for pid in order:
                out.append(posts[pid])
            if len(order) < per_page:
                break
            page += 1
            time.sleep(0.05)
        return out


def load_state():
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text())
    return {"last_run_ms": 0, "user_cache": {}}


def save_state(state):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, indent=2, ensure_ascii=False))


def resolve_users(mm, user_ids, cache):
    new_ids = [u for u in user_ids if u not in cache]
    if not new_ids:
        return cache
    for i in range(0, len(new_ids), 100):
        batch = new_ids[i:i + 100]
        r = mm.s.post(f"{mm.base}/api/v4/users/ids", json=batch, timeout=60)
        r.raise_for_status()
        for u in r.json():
            cache[u["id"]] = {
                "username": u.get("username"),
                "first_name": u.get("first_name"),
                "last_name": u.get("last_name"),
                "position": u.get("position"),
            }
    return cache


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", help="ISO date (e.g. 2025-01-01) — only fetch posts after this date")
    ap.add_argument("--since-last-run", action="store_true", help="Continue from previous run")
    ap.add_argument("--output", default=str(MESSAGES_FILE))
    args = ap.parse_args()

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    state = load_state()

    since_ms = 0
    if args.since_last_run and state["last_run_ms"]:
        since_ms = state["last_run_ms"]
        print(f"continuing from {datetime.fromtimestamp(since_ms / 1000, timezone.utc).isoformat()}")
    elif args.since:
        since_ms = int(datetime.fromisoformat(args.since).replace(tzinfo=timezone.utc).timestamp() * 1000)

    url, login, password = load_credentials()
    mm = MM(url, login, password)

    teams = mm.my_teams()
    print(f"teams: {[t['name'] for t in teams]}")

    # DM and group channels are visible from all teams, so dedup by channel_id
    seen_channel_ids = set()
    all_channels = []
    for t in teams:
        chs = mm.my_channels(t["id"])
        for c in chs:
            if c["id"] in seen_channel_ids:
                continue
            seen_channel_ids.add(c["id"])
            c["_team_name"] = t["name"]
            all_channels.append(c)
    print(f"channels: {len(all_channels)} (dedup'd across {len(teams)} teams)")

    user_cache = state.get("user_cache", {})

    mode = "a" if args.since_last_run or args.since else "w"
    written = 0
    new_user_ids = set()

    with open(args.output, mode, encoding="utf-8") as f:
        for i, ch in enumerate(all_channels, 1):
            ch_id = ch["id"]
            ch_name = ch.get("display_name") or ch.get("name") or ch_id
            print(f"[{i}/{len(all_channels)}] {ch_name} ({ch['type']}) ... ", end="", flush=True)
            try:
                posts = mm.channel_posts(ch_id, since_ms=since_ms)
            except Exception as e:
                print(f"FAILED: {e}")
                continue
            for p in posts:
                new_user_ids.add(p["user_id"])
                rec = {
                    "id": p["id"],
                    "channel_id": ch_id,
                    "channel_name": ch_name,
                    "channel_type": ch["type"],
                    "team_name": ch.get("_team_name"),
                    "user_id": p["user_id"],
                    "create_at": p["create_at"],
                    "create_at_iso": datetime.fromtimestamp(
                        p["create_at"] / 1000, timezone.utc
                    ).isoformat(),
                    "message": p.get("message", ""),
                    "root_id": p.get("root_id") or None,
                    "reply_count": p.get("reply_count", 0),
                    "has_files": bool(p.get("file_ids")),
                }
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                written += 1
            print(f"{len(posts)} posts")

    print(f"resolving {len(new_user_ids)} users...")
    user_cache = resolve_users(mm, list(new_user_ids), user_cache)
    state["user_cache"] = user_cache
    state["last_run_ms"] = int(time.time() * 1000)
    save_state(state)

    print(f"\nDone. {written} posts written to {args.output}")
    print(f"Users known: {len(user_cache)}")


if __name__ == "__main__":
    main()
