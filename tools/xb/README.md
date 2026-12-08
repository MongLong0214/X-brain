# xb — X bookmark knowledge DB

```sh
xb search "<query>" [-n 8]   # per hit: date @author [tags] summary + URL, then the original text and links
xb daily                     # fetch → classify → embed changed posts → export notes
xb fetch [--full]            # incremental; stops at the first page with nothing new
xb classify [--all|--limit N]
xb embed [--all|--limit N]   # incremental local BGE-M3 index (ollama pull bge-m3); --all rebuilds
xb export | xb check | xb stats | xb import <capture.json>
xb hook-review [-n 500]      # what the prompt hook attached in real use (local log, no prompt text)
xb tags [--merge OLD NEW]    # category/tag counts; fold a duplicate tag into another
```

- Vault layout (`$XB_VAULT`): `Home.md` dashboard, `X Bookmarks.base` (views: 최근 저장, 분류별, 안 읽음, 카드, 이 분류), `categories/<category>.md` one MOC per category, `posts/` one note per bookmark. Everything below `## 메모` in a post, and its `read`/`rating` properties, belong to the owner and survive re-export.
- `xb export` also merges vault settings key by key (core plugins, property types, graph colours per category, the `x-bookmarks` CSS snippet, a bookmark to Home). It never replaces a settings file, and it re-applies anything Obsidian rewrote while open. `xb check` lists unresolved links, orphan posts and posts with no category, and also asks the official Obsidian CLI for its unresolved count. Category notes that lose all their posts are deleted. `xb hook` (UserPromptSubmit; injects only when rare query words cover ≥20% of the prompt, Latin words matched whole-word) and `xb mcp` (stdio MCP, tool `xb_search`) are the lookup paths agents use. `daily` runs the check after every sync.
- Lookup: lexical retrieval plus local BGE-M3 embeddings when an index exists (two 1,024-dim vectors per post and cached tokens, in a sidecar table of the same SQLite DB). Score = cosine + at most 0.10 lexical bonus, minimum 0.62; one embedding request may take up to 1.5 s, and on failure or timeout lookup falls back to lexical. Stale rows are detected by source fingerprint; bump `INDEX_VERSION` when the embedding text changes. Lookup never writes the index. The hook skips conversational, status and operational prompts (heuristic intent filter) and attaches one reference by default; `XB_HOOK_MAX` (0-20) and `XB_HOOK_RELATIVE` (0-1, default 0.7) tune it.
- Classification: one fixed category per post (`tags[0]`) plus however many specific tags are useful (none is fine). Image-only posts skip the model.
- Writers take `xb.lock`; a second fetch/classify/export exits at once.
- Data stays out of git: `xb.sqlite` and `daily.log` in `$XB_DATA` (default `~/.local/share/xb`); one note per post in `$XB_VAULT` (default `~/xb-vault`).
- Credentials: macOS keychain items `<XB_KC_PREFIX><name>` (default prefix `xb.x.`, account `XB_KC_ACCOUNT`, default `$USER`). Each fetch refreshes the OAuth2 token and writes the rotated refresh token back right away, because X invalidates the old one. If refresh fails, the app needs re-authorisation. Item names: `client_id`, `client_secret`, `user_refresh`, `user_access`; the first authorisation (scopes `tweet.read users.read bookmark.read offline.access`) is done outside this tool, see the root README.
- Classification uses only the local Ollama (`XB_MODEL`, default `qwen3:32b`); the script refuses a non-local `XB_OLLAMA`.
- Schedule: run `xb-daily.sh` every 12 h from launchd or cron (not installed by this repo). It starts `ollama serve` only if Ollama is not already running and stops only the server it started.
- The bookmarks endpoint returns only the most recent bookmarks (a few hundred), so older posts exist only in the DB.

Install: symlink `xb.sh` somewhere on PATH, e.g. `ln -s "$PWD/xb.sh" ~/.local/bin/xb`.

## Environment variables

| Variable | Default | Meaning |
|---|---|---|
| `XB_DATA` | `~/.local/share/xb` | DB, raw pages, lock, logs |
| `XB_VAULT` | `~/xb-vault` | Obsidian-style note vault |
| `XB_HOOK_MAX` | `1` | most references the hook attaches (0-20) |
| `XB_HOOK_RARITY` | `9.0` | rarity the shared words must reach when the score alone is not enough |
| `XB_HOOK_LOG` | `$XB_DATA/hook_log.jsonl` | prompt-hook usage log |
| `XB_OLLAMA` | `http://127.0.0.1:11434` | local Ollama URL (non-local is refused) |
| `XB_MODEL` | `qwen3:32b` | classification model |
| `XB_KC_PREFIX` | `xb.x.` | Keychain service-name prefix for X credentials |
| `XB_KC_ACCOUNT` | `$USER` | Keychain account name |
| `XB_OBSIDIAN_CLI` | `/Applications/Obsidian.app/Contents/MacOS/obsidian` | Obsidian CLI path |
| `XB_OLLAMA_BIN` | `ollama` | binary `xb-daily.sh` uses to start Ollama |

## Tests

`cd tools/xb && python3 -m unittest` (offline, synthetic data; no Ollama needed since embedding calls are mocked). `npm test` at the repository root runs the same suite, so CI covers it.
