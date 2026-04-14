"""
dump_sessions.py — optional companion to dump.py that extracts Claude Code
conversation messages from ~/.claude/projects/<flattened-home>/*.jsonl into
the same JSONL format, so they can be indexed alongside Mattermost posts.

Useful if you want a single semantic index that covers both your team chat
and your past Claude Code conversations.

Usage:
    python3 dump_sessions.py                       # all sessions
    python3 dump_sessions.py --since 2025-01-01    # only new ones

Set CLAUDE_SESSIONS_DIR to override the default session path.
"""
import argparse
import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path

try:
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).parent / ".env")
except ImportError:
    pass

DATA_DIR = Path(__file__).parent / "data"
OUTPUT_FILE = DATA_DIR / "sessions.jsonl"


def detect_sessions_dir() -> Path:
    """Find the Claude Code sessions directory.

    Claude Code stores sessions under ~/.claude/projects/<flattened>/, where
    <flattened> is the absolute home path with slashes replaced by dashes
    (e.g. /Users/alice -> -Users-alice).
    """
    override = os.environ.get("CLAUDE_SESSIONS_DIR")
    if override:
        return Path(override).expanduser()

    home = Path.home()
    flattened = str(home).replace("/", "-")
    return home / ".claude" / "projects" / flattened


def extract_text(content):
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        texts = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                texts.append(block.get("text", ""))
        return "\n".join(texts).strip()
    return ""


def process_session(session_file, since_ms=0):
    records = []
    session_id = session_file.stem

    with open(session_file, encoding="utf-8") as f:
        for line in f:
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue

            rec_type = rec.get("type")
            if rec_type not in ("user", "assistant"):
                continue

            msg = rec.get("message", {})
            if not isinstance(msg, dict):
                continue

            content = extract_text(msg.get("content", ""))
            if len(content) < 5:
                continue

            role = rec_type
            timestamp = rec.get("timestamp", 0)
            if isinstance(timestamp, str):
                try:
                    timestamp = int(timestamp)
                except (ValueError, TypeError):
                    timestamp = 0

            if since_ms and timestamp and timestamp < since_ms:
                continue

            uuid = rec.get("uuid", "")
            doc_id = f"cs_{hashlib.md5(f'{session_id}_{uuid}'.encode()).hexdigest()[:16]}"

            ts_iso = ""
            if timestamp:
                ts_iso = datetime.fromtimestamp(
                    timestamp / 1000, timezone.utc
                ).isoformat()

            records.append({
                "id": doc_id,
                "source": "claude_session",
                "session_id": session_id,
                "role": role,
                "message": content,
                "create_at": timestamp,
                "create_at_iso": ts_iso,
            })

    return records


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", help="ISO date — only messages after this date")
    ap.add_argument("--sessions-dir", help="Override Claude Code sessions directory")
    ap.add_argument("--output", default=str(OUTPUT_FILE))
    args = ap.parse_args()

    DATA_DIR.mkdir(parents=True, exist_ok=True)

    sessions_dir = Path(args.sessions_dir).expanduser() if args.sessions_dir else detect_sessions_dir()
    if not sessions_dir.exists():
        print(f"Claude sessions dir not found: {sessions_dir}")
        print("If you don't use Claude Code, you can skip this script.")
        return

    since_ms = 0
    if args.since:
        since_ms = int(
            datetime.fromisoformat(args.since)
            .replace(tzinfo=timezone.utc)
            .timestamp() * 1000
        )

    session_files = sorted(sessions_dir.glob("*.jsonl"))
    print(f"Found {len(session_files)} session files in {sessions_dir}")

    total = 0
    with open(args.output, "w", encoding="utf-8") as f:
        for sf in session_files:
            records = process_session(sf, since_ms)
            for rec in records:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            if records:
                print(f"  {sf.name}: {len(records)} messages")
            total += len(records)

    print(f"\nDone. {total} messages written to {args.output}")


if __name__ == "__main__":
    main()
