"""
search.py — semantic search over the indexed Mattermost history.

Usage:
    python3 search.py "incident with video feed"
    python3 search.py "ssh creds" --top-k 10
    python3 search.py "timespent methodology" --channel <channel_id>
    python3 search.py "payroll" --author alice
    python3 search.py "push notifications" --since 2025-01-01
    python3 search.py "Claude context" --source claude_session
"""
import argparse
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
CHROMA_DIR = DATA_DIR / "chroma"

MODEL_NAME = "intfloat/multilingual-e5-base"
COLLECTION = "mattermost"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("query")
    ap.add_argument("--top-k", type=int, default=8)
    ap.add_argument("--channel", help="Filter by channel_id")
    ap.add_argument("--author", help="Filter by author username")
    ap.add_argument("--source", help="Filter by source: mattermost or claude_session")
    ap.add_argument("--since", help="ISO date — only posts after this date")
    ap.add_argument("--json", action="store_true", help="Output JSON instead of pretty")
    args = ap.parse_args()

    from sentence_transformers import SentenceTransformer
    import chromadb

    model = SentenceTransformer(MODEL_NAME)
    client = chromadb.PersistentClient(path=str(CHROMA_DIR))
    coll = client.get_collection(name=COLLECTION)

    # e5 models expect "query: " prefix at query time
    q_emb = model.encode([f"query: {args.query}"], normalize_embeddings=True)[0].tolist()

    where = {}
    if args.channel:
        where["channel_id"] = args.channel
    if args.author:
        where["author"] = args.author
    if args.source:
        where["source"] = args.source
    if args.since:
        since_ms = int(datetime.fromisoformat(args.since).replace(tzinfo=timezone.utc).timestamp() * 1000)
        where["create_at"] = {"$gte": since_ms}
    if len(where) > 1:
        where = {"$and": [{k: v} for k, v in where.items()]}

    res = coll.query(
        query_embeddings=[q_emb],
        n_results=args.top_k,
        where=where or None,
    )

    hits = []
    for i in range(len(res["ids"][0])):
        hits.append({
            "id": res["ids"][0][i],
            "score": 1 - res["distances"][0][i],
            "message": res["documents"][0][i],
            **res["metadatas"][0][i],
        })

    if args.json:
        print(json.dumps(hits, ensure_ascii=False, indent=2))
        return

    mm_url = (os.environ.get("MM_URL") or "").rstrip("/")
    team = os.environ.get("MM_TEAM_NAME") or "main"

    print(f"\nQuery: {args.query}\nResults: {len(hits)}\n")
    for h in hits:
        if h.get("source") == "claude_session":
            link = f"(claude session {h.get('channel_name', '')})"
        elif mm_url:
            link = f"{mm_url}/{team}/pl/{h['id']}"
        else:
            link = h["id"]
        print(f"━━━ score={h['score']:.3f}  @{h['author']}  in {h['channel_name']} ({h['channel_type']})")
        print(f"    {h['create_at_iso']}")
        print(f"    {link}")
        msg = h["message"].replace("\n", "\n    ")
        if len(msg) > 600:
            msg = msg[:600] + "..."
        print(f"\n    {msg}\n")


if __name__ == "__main__":
    main()
