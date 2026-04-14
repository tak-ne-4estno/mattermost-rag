"""
mcp_server.py — expose the semantic search as an MCP tool that can be
called from Claude Code, Claude Desktop, or any MCP-aware client.

Register in your MCP config (e.g. ~/.claude.json for Claude Code):

    "mattermost_rag": {
      "type": "stdio",
      "command": "/path/to/mattermost-rag/.venv/bin/python",
      "args": ["-u", "/path/to/mattermost-rag/mcp_server.py"]
    }

Then in any Claude session you can ask:
    "rag_search what were the recent incidents with video"
"""
import json
from pathlib import Path

from mcp.server.fastmcp import FastMCP

DATA_DIR = Path(__file__).parent / "data"
CHROMA_DIR = DATA_DIR / "chroma"
MODEL_NAME = "intfloat/multilingual-e5-base"
COLLECTION = "mattermost"

_model = None
_collection = None


def _get_model():
    global _model
    if _model is None:
        from sentence_transformers import SentenceTransformer
        _model = SentenceTransformer(MODEL_NAME)
    return _model


def _get_collection():
    global _collection
    if _collection is None:
        import chromadb
        client = chromadb.PersistentClient(path=str(CHROMA_DIR))
        _collection = client.get_collection(name=COLLECTION)
    return _collection


mcp = FastMCP("mattermost-rag")


@mcp.tool()
def rag_search(
    query: str,
    top_k: int = 8,
    source: str = "",
    author: str = "",
    since: str = "",
) -> str:
    """Semantic search over indexed Mattermost history (and optionally
    Claude Code sessions).

    Args:
        query: natural-language query (any language the embedder supports)
        top_k: number of results (default 8)
        source: filter by "mattermost" or "claude_session" (empty = all)
        author: filter by author username
        since: ISO date — only posts after this date (e.g. 2025-04-01)
    """
    from datetime import datetime, timezone

    model = _get_model()
    coll = _get_collection()

    q_emb = model.encode(
        [f"query: {query}"], normalize_embeddings=True
    )[0].tolist()

    where = {}
    if source:
        where["source"] = source
    if author:
        where["author"] = author
    if since:
        since_ms = int(
            datetime.fromisoformat(since)
            .replace(tzinfo=timezone.utc)
            .timestamp() * 1000
        )
        where["create_at"] = {"$gte": since_ms}
    if len(where) > 1:
        where = {"$and": [{k: v} for k, v in where.items()]}

    res = coll.query(
        query_embeddings=[q_emb],
        n_results=top_k,
        where=where or None,
    )

    hits = []
    for i in range(len(res["ids"][0])):
        meta = res["metadatas"][0][i]
        src = meta.get("source", "mattermost")
        msg = res["documents"][0][i]
        if len(msg) > 800:
            msg = msg[:800] + "..."

        hits.append({
            "score": round(1 - res["distances"][0][i], 3),
            "source": src,
            "author": meta.get("author", ""),
            "channel": meta.get("channel_name", ""),
            "date": meta.get("create_at_iso", ""),
            "message": msg,
        })

    return json.dumps(hits, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    mcp.run(transport="stdio")
