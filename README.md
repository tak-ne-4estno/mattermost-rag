# mattermost-rag

Build a **local semantic index** over your Mattermost history, then search it
from the command line or from any **MCP-compatible client** (Claude Code,
Claude Desktop, etc.). Optionally, generate a **daily digest** of new messages
using a local LLM (Ollama) and post it back to a channel.

Everything runs on your machine. No data leaves your box unless you configure
the digest step to call a remote LLM.

## What it does

1. **`dump.py`** — pulls every message from every channel you can read via
   the Mattermost REST API into `data/messages.jsonl`. Supports incremental
   pulls (`--since-last-run`).
2. **`index.py`** — embeds messages with
   [`intfloat/multilingual-e5-base`](https://huggingface.co/intfloat/multilingual-e5-base)
   (good across English, Russian, and most European languages) and stores
   vectors in a local [Chroma](https://www.trychroma.com/) collection.
3. **`search.py`** — CLI for semantic search, with filters by channel, author,
   source, and date.
4. **`mcp_server.py`** — exposes the search as an MCP tool so that Claude Code
   / Claude Desktop can cite exact quotes from your chat history.
5. **`digest.py`** *(optional)* — summarizes new messages per channel with a
   local Ollama model and posts the digest to a channel of your choice
   (e.g. your own DM / Saved Messages).
6. **`dump_sessions.py`** *(optional)* — pulls messages from your
   [Claude Code](https://claude.com/claude-code) conversation history so they
   can be indexed alongside chat. Useful if you want to search across both.

## Why

If your team lives in Mattermost, a lot of tribal knowledge ends up in chat:
who-decided-what, incident timelines, credentials-you-should-have-bookmarked,
half-remembered debates about a metric definition. Mattermost's built-in
search is keyword-only and slow. This repo gives you:

- **Fast fuzzy recall** — "the thing about timespent we argued about in
  January" actually finds the thread.
- **Exact citations from an AI assistant** — via the MCP server, Claude can
  ground its answers in real quotes from your chat instead of hallucinating.
- **Self-hosted and private** — the embedder and vector store run locally.

## Requirements

- Python 3.10+
- A Mattermost account (URL, login, password)
- ~2 GB free disk for the embedding model + index (for a few hundred thousand
  messages)
- First run downloads the embedder (~500 MB) — needs internet once
- *Optional:* [Ollama](https://ollama.com) with `deepseek-r1:14b` (or any other
  local model) if you want the digest step

## Install

```bash
git clone https://github.com/YOUR/mattermost-rag.git
cd mattermost-rag

python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env
# Edit .env with your MM_URL / MM_LOGIN / MM_PASSWORD
```

## Usage

```bash
# 1. Dump all messages (first run takes a few minutes — scales with history size)
python3 dump.py

# 2. Build the index (first run downloads the model ~500 MB)
python3 index.py

# 3. Search
python3 search.py "incident with video feed"
python3 search.py "ssh credentials" --top-k 5
python3 search.py "onboarding process" --channel <channel_id>
python3 search.py "migration plan" --author alice --since 2025-01-01
```

### Incremental updates

```bash
python3 dump.py --since-last-run   # only new posts
python3 index.py --incremental     # only new embeddings
```

### Scheduled updates (macOS launchd)

See [`examples/com.mattermost-rag.plist`](examples/com.mattermost-rag.plist)
for a ready-to-edit LaunchAgent that runs the pipeline three times a day.
On Linux you can use a cron entry:

```cron
0 8,14,17 * * * cd /path/to/mattermost-rag && .venv/bin/bash run_pipeline.sh
```

### MCP integration (Claude Code / Claude Desktop)

Add to `~/.claude.json` (Claude Code) or
`~/Library/Application Support/Claude/claude_desktop_config.json` (Claude Desktop):

```json
"mattermost_rag": {
  "type": "stdio",
  "command": "/absolute/path/to/mattermost-rag/.venv/bin/python",
  "args": ["-u", "/absolute/path/to/mattermost-rag/mcp_server.py"]
}
```

Restart Claude and you'll have a `rag_search` tool that returns real quotes
with author, channel, date, and a relevance score.

### Digest (optional)

```bash
# One-off
python3 digest.py

# In .env, at minimum:
#   DIGEST_TARGET_CHANNEL_ID=<channel id where the digest should be posted>
#   DIGEST_EXCLUDE_USER_ID=<your own user id, to skip your own posts>
```

Copy `config.example.yaml` to `config.yaml` to tune which channels to skip,
which you're an expert in (short summary), and soft limits.

The digest uses two prompts:
- a **short** one for channels you already understand ("what was decided,
  what changed"),
- a **longer, term-explaining** one for channels outside your area ("Redis is
  an in-memory database used for caching…").

Thread structure is preserved so the model can tell a reply from a new topic.

## Example output

`search.py`:

```
$ python3 search.py "postgres upgrade timeline"

Query: postgres upgrade timeline
Results: 3

━━━ score=0.812  @alice  in platform-ops (O)
    2025-02-18T14:22:10+00:00
    https://chat.example.com/main/pl/h7f3k2m9qj5btyfx8e

    Team — we're targeting the PG15 upgrade window for the weekend of March 8.
    Maintenance banner goes up Friday EOD. Read-only window ~45 min, full
    downtime ~10 min for the switch...

━━━ score=0.779  @bob  in platform-ops (O)
    2025-02-20T09:05:44+00:00
    https://chat.example.com/main/pl/k2d9n4p1rs7cwtxfq3

    Pushed the migration runbook to the wiki. Please review by EOD Friday —
    especially section 4 (replication slots) which is the step that bit us
    last year.

━━━ score=0.744  @carol  in platform-ops (O)
    2025-02-22T11:41:02+00:00
    https://chat.example.com/main/pl/m8q7t3w0ek1hdxpvnb

    Ran the upgrade on staging twice. Both passed. One caveat: pg_stat_statements
    needs to be reinstalled post-upgrade, it silently loses its history.
```

Digest post (what `digest.py` puts in your DM / Saved Messages):

```
📬 Digest  18.03 08:00 → 18.03 13:30
📊 Posts: 47 • channels: 8 • authors: 14

## 💬 What was discussed

platform-ops (12)
> Postgres 15 upgrade scheduled for the weekend of March 8: maintenance banner
> goes up Friday EOD, read-only window ~45 min, full downtime ~10 min. Runbook
> updated on the wiki — section 4 (replication slots) specifically flagged as
> the risky step.

frontend (8)
> The new onboarding flow shipped to 10% of users. Early metrics: +14%
> completion, -6s on step 2. Two bug reports about the phone-number field in
> Safari, fix in review.

incidents (5)
> Brief spike in 5xx from the /checkout endpoint around 09:40 — root cause
> was a bad cache key introduced in yesterday's deploy. Reverted, retros
> tomorrow.

Also active: `general` (7), `random` (4), `design-review` (3)

## 📈 Top channels
- `platform-ops` — 12
- `frontend` — 8
- `incidents` — 5
...
```

*Names, channels, and IDs above are illustrative.*

## Search tips

- `e5` models expect specific prefixes (`query:` / `passage:`) — the code
  handles that for you.
- For short, exact matches (ticket IDs, usernames, file paths), plain
  Mattermost search is still better. This tool shines for fuzzy, cross-channel
  recall.
- You can upgrade to `intfloat/multilingual-e5-large` (~2 GB) by editing
  `MODEL_NAME` in `index.py`, `search.py`, and `mcp_server.py`. Usually buys
  +5-10% quality.

## Project layout

```
mattermost-rag/
├── dump.py              # pull messages via Mattermost REST API
├── dump_sessions.py     # (optional) pull Claude Code session transcripts
├── index.py             # build the Chroma index
├── search.py            # CLI search
├── mcp_server.py        # MCP server exposing `rag_search`
├── digest.py            # optional: LLM digest → Mattermost channel
├── run_pipeline.sh      # end-to-end pipeline, used by launchd/cron
├── requirements.txt
├── .env.example         # copy to .env
├── config.example.yaml  # copy to config.yaml (digest tuning)
├── examples/
│   └── com.mattermost-rag.plist
└── data/                # gitignored — all local state lives here
    ├── messages.jsonl
    ├── sessions.jsonl
    ├── chroma/
    ├── dump_state.json
    └── digest_state.json
```

## What it deliberately does NOT do

- **No attachment/file ingestion.** Text messages only.
- **No reranker.** Pure dense retrieval. Cheap and usually good enough.
- **No hybrid (BM25+dense) search.** Planned; PRs welcome.
- **No data is sent anywhere by default.** The digest step is the one exception,
  and it only posts to the channel you explicitly configure.

## Security notes

- Your Mattermost password sits in `.env` in plaintext. Protect it the same
  way you'd protect any local config file.
- The dump contains the entire visible chat history. `data/` is gitignored but
  consider encryption at rest if your laptop isn't already.
- The MCP server doesn't authenticate callers — it trusts whoever launched it.
  Don't expose it over the network.

## License

MIT — see [LICENSE](LICENSE).

## Credits

- Embedder: [`intfloat/multilingual-e5-base`](https://huggingface.co/intfloat/multilingual-e5-base)
- Vector store: [Chroma](https://www.trychroma.com/)
- MCP server: [`modelcontextprotocol/python-sdk`](https://github.com/modelcontextprotocol/python-sdk)
- Digest uses [Ollama](https://ollama.com) for local LLM inference.
