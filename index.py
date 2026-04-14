"""
index.py — embed messages from data/messages.jsonl (and optionally
data/sessions.jsonl) into a local Chroma collection.

Uses sentence-transformers with intfloat/multilingual-e5-base — good quality
for many languages including English, Russian, German, Spanish, etc.
First run downloads the model (~500 MB).

Usage:
    python3 index.py                # full re-index
    python3 index.py --incremental  # only new posts (by id)
"""
import argparse
import json
import sys
from pathlib import Path

from tqdm import tqdm

DATA_DIR = Path(__file__).parent / "data"
MESSAGES_FILE = DATA_DIR / "messages.jsonl"
SESSIONS_FILE = DATA_DIR / "sessions.jsonl"
CHROMA_DIR = DATA_DIR / "chroma"
STATE_FILE = DATA_DIR / "dump_state.json"

MODEL_NAME = "intfloat/multilingual-e5-base"
COLLECTION = "mattermost"


def load_users():
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text()).get("user_cache", {})
    return {}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--incremental", action="store_true",
                    help="Only embed posts whose id is not in collection yet")
    ap.add_argument("--batch", type=int, default=128)
    ap.add_argument("--min-len", type=int, default=3,
                    help="Skip messages shorter than this many chars")
    args = ap.parse_args()

    if not MESSAGES_FILE.exists() and not SESSIONS_FILE.exists():
        sys.exit(
            f"error: neither {MESSAGES_FILE} nor {SESSIONS_FILE} found. "
            "Run dump.py (and optionally dump_sessions.py) first."
        )

    from sentence_transformers import SentenceTransformer
    import chromadb

    print(f"loading model {MODEL_NAME} (first run will download ~500 MB)...")
    model = SentenceTransformer(MODEL_NAME)

    print(f"opening chroma at {CHROMA_DIR}...")
    client = chromadb.PersistentClient(path=str(CHROMA_DIR))
    coll = client.get_or_create_collection(
        name=COLLECTION,
        metadata={"hnsw:space": "cosine"},
    )
    existing_ids = set()
    if args.incremental:
        try:
            existing_ids = set(coll.get(include=[])["ids"])
            print(f"already indexed: {len(existing_ids)}")
        except Exception:
            pass

    users = load_users()
    seen_in_run = set()

    def stream_records():
        if MESSAGES_FILE.exists():
            with open(MESSAGES_FILE, encoding="utf-8") as f:
                for line in f:
                    rec = json.loads(line)
                    if rec["id"] in seen_in_run:
                        continue
                    seen_in_run.add(rec["id"])
                    if args.incremental and rec["id"] in existing_ids:
                        continue
                    msg = (rec.get("message") or "").strip()
                    if len(msg) < args.min_len:
                        continue
                    rec["source"] = "mattermost"
                    yield rec
        if SESSIONS_FILE.exists():
            with open(SESSIONS_FILE, encoding="utf-8") as f:
                for line in f:
                    rec = json.loads(line)
                    if rec["id"] in seen_in_run:
                        continue
                    seen_in_run.add(rec["id"])
                    if args.incremental and rec["id"] in existing_ids:
                        continue
                    msg = (rec.get("message") or "").strip()
                    if len(msg) < args.min_len:
                        continue
                    yield rec

    batch_docs, batch_ids, batch_metas = [], [], []
    total = 0

    def flush():
        nonlocal total
        if not batch_docs:
            return
        # e5 models expect a "passage: " prefix at indexing time
        prefixed = [f"passage: {d}" for d in batch_docs]
        embs = model.encode(prefixed, normalize_embeddings=True, show_progress_bar=False)
        coll.add(
            ids=batch_ids,
            documents=batch_docs,
            metadatas=batch_metas,
            embeddings=embs.tolist(),
        )
        total += len(batch_docs)
        batch_docs.clear()
        batch_ids.clear()
        batch_metas.clear()

    for rec in tqdm(stream_records(), desc="indexing"):
        source = rec.get("source", "mattermost")
        if source == "mattermost":
            u = users.get(rec["user_id"], {})
            author_name = u.get("username") or rec["user_id"]
            meta = {
                "source": "mattermost",
                "channel_id": rec["channel_id"],
                "channel_name": rec["channel_name"],
                "channel_type": rec["channel_type"],
                "author": author_name,
                "create_at_iso": rec["create_at_iso"],
                "create_at": rec["create_at"],
                "root_id": rec.get("root_id") or "",
                "reply_count": rec.get("reply_count", 0),
            }
        else:
            meta = {
                "source": "claude_session",
                "channel_id": "",
                "channel_name": rec.get("session_id", ""),
                "channel_type": "claude",
                "author": rec.get("role", "assistant"),
                "create_at_iso": rec.get("create_at_iso", ""),
                "create_at": rec.get("create_at", 0),
                "root_id": "",
                "reply_count": 0,
            }
        batch_docs.append(rec["message"])
        batch_ids.append(rec["id"])
        batch_metas.append(meta)
        if len(batch_docs) >= args.batch:
            flush()
    flush()

    print(f"\nDone. Indexed {total} new messages. Collection size: {coll.count()}")


if __name__ == "__main__":
    main()
