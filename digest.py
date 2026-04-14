"""
digest.py — build a smart digest of new Mattermost messages since the last run
and post it to a target channel (typically your own DM / Saved Messages).

For each active channel:
1. Group new messages by thread (root_id).
2. Pull a few related older messages from Chroma to give the LLM context.
3. Ask a local Ollama model for a short summary.
4. Assemble a single digest post with per-channel summaries + top channels + top authors.

Config:
    - Mattermost creds via .env: MM_URL / MM_LOGIN / MM_PASSWORD
    - DIGEST_TARGET_CHANNEL_ID (env) — where the digest will be posted
    - DIGEST_EXCLUDE_USER_ID (env) — your own user_id, to skip your own posts
    - OLLAMA_URL / OLLAMA_MODEL (env) — local LLM endpoint
    - config.yaml (optional) — skip_channels, my_channels, limits
"""
import json
import os
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

import requests

try:
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).parent / ".env")
except ImportError:
    pass

try:
    import yaml
except ImportError:
    yaml = None

DATA = Path(__file__).parent / "data"
MESSAGES = DATA / "messages.jsonl"
DUMP_STATE = DATA / "dump_state.json"
DIGEST_STATE = DATA / "digest_state.json"
CHROMA_DIR = DATA / "chroma"
CONFIG_FILE = Path(__file__).parent / "config.yaml"

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434/api/generate")
OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL", "deepseek-r1:14b")

EXCLUDE_USER_ID = os.environ.get("DIGEST_EXCLUDE_USER_ID", "")
TARGET_CHANNEL = os.environ.get("DIGEST_TARGET_CHANNEL_ID", "")


def load_config():
    """Load optional config.yaml with skip/my channels and limits."""
    defaults = {
        "skip_channels": ["Town Square", "random"],
        "my_channels": [],
        "max_channels_to_summarize": 6,
        "max_digest_chars": 14000,
    }
    if not CONFIG_FILE.exists() or yaml is None:
        return defaults
    try:
        cfg = yaml.safe_load(CONFIG_FILE.read_text()) or {}
        d = cfg.get("digest", {})
        for k, v in defaults.items():
            if k in d:
                defaults[k] = d[k]
    except Exception as e:
        print(f"warn: failed to parse config.yaml: {e}", file=sys.stderr)
    return defaults


CONFIG = load_config()
SKIP_CHANNELS = set(CONFIG["skip_channels"])
MY_CHANNELS = set(CONFIG["my_channels"])
MAX_CHANNELS = CONFIG["max_channels_to_summarize"]
MAX_DIGEST = CONFIG["max_digest_chars"]


def fmt_dt(ms):
    if ms == 0:
        return "-"
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).astimezone().strftime("%d.%m %H:%M")


def load_credentials():
    url = os.environ.get("MM_URL")
    login = os.environ.get("MM_LOGIN")
    password = os.environ.get("MM_PASSWORD")
    if not (url and login and password):
        sys.exit("error: set MM_URL / MM_LOGIN / MM_PASSWORD (see .env.example)")
    return url.rstrip("/"), login, password


def mm_login(url, login_id, password):
    r = requests.post(f"{url}/api/v4/users/login",
                      json={"login_id": login_id, "password": password}, timeout=30)
    r.raise_for_status()
    return r.headers["Token"]


def mm_post(url, token, channel_id, message):
    r = requests.post(f"{url}/api/v4/posts",
                      headers={"Authorization": f"Bearer {token}"},
                      json={"channel_id": channel_id, "message": message},
                      timeout=30)
    r.raise_for_status()
    return r.json()


def load_state():
    return json.loads(DIGEST_STATE.read_text()) if DIGEST_STATE.exists() else {}


def save_state(s):
    DIGEST_STATE.write_text(json.dumps(s, indent=2, ensure_ascii=False))


def load_users():
    return json.loads(DUMP_STATE.read_text()).get("user_cache", {}) if DUMP_STATE.exists() else {}


def get_author(user_id, users):
    return users.get(user_id, {}).get("username") or user_id[:8]


def get_prior_context(channel_id, channel_name):
    try:
        from sentence_transformers import SentenceTransformer
        import chromadb

        model = SentenceTransformer("intfloat/multilingual-e5-base")
        client = chromadb.PersistentClient(path=str(CHROMA_DIR))
        coll = client.get_collection("mattermost")

        q = f"discussion in channel {channel_name}"
        emb = model.encode([f"query: {q}"], normalize_embeddings=True)[0].tolist()

        res = coll.query(
            query_embeddings=[emb],
            n_results=5,
            where={"channel_id": channel_id} if channel_id else None,
        )

        prior = []
        for i in range(len(res["ids"][0])):
            msg = res["documents"][0][i]
            if len(msg) > 200:
                msg = msg[:200] + "…"
            prior.append(msg)
        return prior
    except Exception:
        return []


def _group_by_threads(messages):
    threads = {}
    msg_by_id = {m["id"]: m for m in messages}

    for m in messages:
        rid = m.get("root_id")
        if rid:
            threads.setdefault(rid, []).append(m)
        else:
            threads.setdefault(m["id"], [])

    result = []
    seen_roots = set()
    for m in messages:
        rid = m.get("root_id") or m["id"]
        if rid in seen_roots:
            continue
        seen_roots.add(rid)
        root_msg = msg_by_id.get(rid)
        replies = threads.get(rid, [])
        thread = []
        if root_msg:
            thread.append(root_msg)
        thread.extend(r for r in replies if r.get("id") != rid)
        if thread:
            result.append(thread)
    return result


def summarize_with_ollama(channel_name, new_messages, prior_context):
    thread_groups = _group_by_threads(new_messages)

    parts = []
    msg_count = 0
    for thread in thread_groups:
        if msg_count >= 20:
            break
        if len(thread) == 1:
            m = thread[0]
            parts.append(f"- @{m['author']}: {m['text'][:300]}")
        else:
            root = thread[0]
            parts.append(f"- @{root['author']}: {root['text'][:300]}")
            for reply in thread[1:]:
                if msg_count + len(thread) > 25:
                    break
                parts.append(f"  ↳ @{reply['author']}: {reply['text'][:200]}")
        msg_count += len(thread)

    new_text = "\n".join(parts)

    prior_text = ""
    if prior_context:
        prior_text = "\n\nEarlier in this channel:\n" + "\n".join(f"- {p}" for p in prior_context[:5])

    is_my_channel = channel_name in MY_CHANNELS

    if is_my_channel:
        prompt = f"""Summarize briefly what was discussed in channel "{channel_name}".

New messages (↳ = reply in a thread):
{new_text}
{prior_text}

Rules:
- 1-3 sentences: what was decided, what needs to be done, what changed.
- The reader is an expert in this area — don't explain jargon.
- Merge thread discussions into a single thought.
- Note any changes compared to previous discussions.
- No preamble. Get straight to the point."""
    else:
        prompt = f"""Summarize what was discussed in channel "{channel_name}".

New messages (↳ = reply in a thread):
{new_text}
{prior_text}

Context: the reader is not an expert in this channel's topic (e.g. devops, backend, infrastructure).

Rules:
- 3-5 sentences.
- Explain technical terms in simple language.
- Explain why this matters or what it may affect.
- Merge thread discussions into a single thought.
- Note any changes compared to previous discussions.
- No preamble. Get straight to the point."""

    try:
        resp = requests.post(OLLAMA_URL, json={
            "model": OLLAMA_MODEL,
            "prompt": prompt,
            "stream": False,
            "options": {"temperature": 0.3, "num_predict": 800}
        }, timeout=180)
        resp.raise_for_status()
        result = resp.json().get("response", "").strip()
        # deepseek-r1 and similar reasoning models emit <think>...</think> — strip it
        result = re.sub(r"<think>.*?</think>", "", result, flags=re.DOTALL).strip()
        # strip stray CJK characters sometimes emitted by multilingual models
        result = re.sub(r"[\u4e00-\u9fff\u3400-\u4dbf]+", "", result).strip()
        return result if result else "(no summary generated)"
    except Exception as e:
        return f"(Ollama unreachable: {e})"


def build_digest(new_posts, users, since_ms, now_ms):
    if not new_posts:
        return f"📭 **Digest** {fmt_dt(since_ms)} → {fmt_dt(now_ms)}\n\nNo new messages."

    new_posts.sort(key=lambda p: p["create_at"])

    channels_posts = defaultdict(list)
    channels_ctr = Counter()
    authors_ctr = Counter()

    for p in new_posts:
        ch = p["channel_name"]
        if ch in SKIP_CHANNELS:
            continue
        author = get_author(p["user_id"], users)
        channels_posts[ch].append({
            "author": author,
            "text": p.get("message", ""),
            "channel_id": p.get("channel_id", ""),
            "id": p.get("id", ""),
            "root_id": p.get("root_id"),
        })
        channels_ctr[ch] += 1
        authors_ctr[author] += 1

    lines = [
        f"📬 **Digest** `{fmt_dt(since_ms)} → {fmt_dt(now_ms)}`",
        f"📊 Posts: **{len(new_posts)}** • channels: **{len(channels_ctr)}** • authors: **{len(authors_ctr)}**",
        "",
        "## 💬 What was discussed",
        "",
    ]

    active_channels = sorted(channels_posts.items(), key=lambda x: -len(x[1]))

    for ch_name, posts in active_channels[:MAX_CHANNELS]:
        ch_id = posts[0].get("channel_id", "") if posts else ""
        label = ch_name

        print(f"  summarizing {ch_name} ({len(posts)} posts)...", flush=True)
        prior = get_prior_context(ch_id, ch_name)
        summary = summarize_with_ollama(ch_name, posts, prior)

        lines.append(f"**{label}** ({len(posts)})")
        lines.append(f"> {summary}")
        lines.append("")

    remaining = active_channels[MAX_CHANNELS:]
    if remaining:
        lines.append("*Also active:* " + ", ".join(f"`{ch}` ({len(p)})" for ch, p in remaining))
        lines.append("")

    lines.append("## 📈 Top channels")
    for ch, cnt in channels_ctr.most_common(10):
        lines.append(f"- `{ch}` — {cnt}")
    lines.append("")

    lines.append("## 👥 Top authors")
    for a, cnt in authors_ctr.most_common(8):
        lines.append(f"- @{a} — {cnt}")

    digest = "\n".join(lines)
    if len(digest) > MAX_DIGEST:
        digest = digest[:MAX_DIGEST - 30] + "\n\n*…(truncated)*"
    return digest


def main():
    if not MESSAGES.exists():
        sys.exit(f"error: {MESSAGES} not found — run dump.py first")
    if not TARGET_CHANNEL:
        sys.exit("error: set DIGEST_TARGET_CHANNEL_ID in .env")

    state = load_state()
    users = load_users()

    now_ms = int(datetime.now(tz=timezone.utc).timestamp() * 1000)
    since_ms = state.get("last_digest_ms", 0)
    if since_ms == 0:
        since_ms = now_ms - 60 * 60 * 1000  # on first run, last hour only

    new_posts = []
    with open(MESSAGES, encoding="utf-8") as f:
        for line in f:
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if rec["create_at"] <= since_ms or rec["create_at"] > now_ms:
                continue
            if EXCLUDE_USER_ID and rec["user_id"] == EXCLUDE_USER_ID:
                continue
            if not (rec.get("message") or "").strip():
                continue
            new_posts.append(rec)

    print(f"found {len(new_posts)} new posts since {fmt_dt(since_ms)}")

    digest = build_digest(new_posts, users, since_ms, now_ms)
    print(f"digest length: {len(digest)} chars")

    url, login_id, password = load_credentials()
    token = mm_login(url, login_id, password)
    result = mm_post(url, token, TARGET_CHANNEL, digest)
    print(f"sent: post id = {result['id']}")

    state["last_digest_ms"] = now_ms
    state["last_post_id"] = result["id"]
    state["last_post_count"] = len(new_posts)
    save_state(state)


if __name__ == "__main__":
    main()
