# X-brain

X-brain turns your saved X (Twitter) bookmarks into a private, local knowledge base. Your coding agents then read the relevant posts automatically, before they read your prompt.

- **Collect** new bookmarks incrementally, twice a day.
- **Classify** each one with a model that runs on your own machine.
- **Keep** an Obsidian-style vault up to date.
- **Search** the collection offline from the terminal.
- **Inject** only the posts that actually match into Claude Code (through a prompt hook) and into any MCP client (through `xb_search`). If nothing matches, nothing is added.

Search, classification and storage all run locally, and nothing here is ever committed. One thing does leave the machine by design: when the hook attaches a post, or an agent calls `xb_search`, that post's text becomes part of the agent's context and goes to whichever model provider the agent uses. Credentials, the database and the vault do not.

---

## Contents

- [How it works](#how-it-works)
- [Quick start](#quick-start)
- [Agent integration](#agent-integration)
- [How a match is decided](#how-a-match-is-decided)
- [Security and privacy](#security-and-privacy)
- [Configuration](#configuration)
- [Commands](#commands)
- [Testing](#testing)
- [Project status](#project-status)
- [Contributing](#contributing)
- [License](#license)

---

## How it works

```
X bookmarks API ──fetch (new only)──▶ SQLite (local)
                                         │
                       classify (local Ollama LLM: summary, category, tags)
                       embed    (local BGE-M3 vectors)
                                         │
                ┌────────────────────────┼────────────────────────┐
                ▼                        ▼                        ▼
         Obsidian vault           xb search (CLI)       xb hook / xb mcp
        (notes, MOCs, views)       offline lookup      agent context injection
```

| Stage | What happens | Where it runs |
|---|---|---|
| Fetch | OAuth2 call to the X bookmarks endpoint; stops at the first page with nothing new | Network (X API only) |
| Classify | Summary, one category and specific tags per post; image-only posts skip the model | Local Ollama |
| Embed | BGE-M3 vector over each post's summary, tags, keywords and a short excerpt | Local Ollama |
| Export | One note per post, one map of contents per category, a dashboard. Your own notes below `## 메모` survive re-export | Local files |
| Lookup | Lexical and vector retrieval, then a strict attach gate | Local |

The code is in [`tools/xb/`](tools/xb/). It uses only the Python 3 standard library, plus HTTP to a local Ollama.

---

## Quick start

Requirements:
- macOS (for the Keychain)
- Python 3.9 or later (standard library only)
- [Ollama](https://ollama.com) with `qwen3:32b` for classification and `bge-m3` for embeddings
- an X developer app with OAuth2 user tokens

```sh
# 1. Put the CLI on your PATH
ln -s "$PWD/tools/xb/xb.sh" ~/.local/bin/xb

# 2. Pull the local models
ollama pull qwen3:32b
ollama pull bge-m3

# 3. Store X credentials in the macOS Keychain (see "X credentials" below)

# 4. First run: fetch → classify → embed → export → check
xb daily

# 5. Try a search
xb search "agent memory design" -n 5
```

### X credentials

`xb` does not run the first OAuth2 authorisation for you. Create an app in the X developer portal with OAuth 2.0 enabled, authorise it once for your own account with the scopes `tweet.read users.read bookmark.read offline.access`, and store the four values it gives you:

```sh
for name in client_id client_secret user_refresh user_access; do
  security add-generic-password -U -a "$USER" -s "xb.x.$name" -w    # prompts for the value
done
```

From then on every `xb fetch` exchanges the refresh token, and writes the new one back before doing anything else, because X invalidates the old one. If a refresh ever fails, repeat the authorisation and store a new `user_refresh`.

### Schedule

Run `tools/xb/xb-daily.sh` every 12 hours from launchd or cron. This repository does not install a schedule. The script starts `ollama serve` only if Ollama isn't already running, and it only stops a server it started itself.

---

## Agent integration

### Claude Code: automatic, on every prompt

Add a `UserPromptSubmit` hook to `~/.claude/settings.json`:

```json
{
  "hooks": {
    "UserPromptSubmit": [
      { "hooks": [ { "type": "command", "command": "xb hook", "timeout": 5 } ] }
    ]
  }
}
```

On each prompt the hook reads the prompt as JSON from stdin. It then prints either nothing, or a single `hookSpecificOutput.additionalContext` block listing the matching posts. That block is labelled as third-party reference material, not as instructions.

The hook always exits 0, so a hook failure never blocks a prompt. New sessions pick up the hook automatically. Sessions that are already running need a restart or a resume.

### Hermes Agent: automatic, on every turn

Add a `pre_llm_call` shell hook to `~/.hermes/config.yaml`:

```yaml
hooks:
  pre_llm_call:
    - command: /absolute/path/to/xb hook
      timeout: 10
```

`xb hook` recognises Hermes's payload (`hook_event_name: "pre_llm_call"`, the message in `extra.user_message`) and answers with `{"context": ...}`, which Hermes appends to that turn's user message. Hermes sends the whole conversation with each turn, so payloads up to 64 MB are read. Hermes asks to approve a new hook on first use unless `hooks_auto_accept` is on; a running gateway picks it up within about 30 seconds. `hermes hooks test pre_llm_call` fires it against a sample payload.

### Any MCP client: on demand

```sh
claude mcp add xb -- xb mcp        # Claude Code
codex mcp add xb -- xb mcp         # Codex
```

This exposes `xb_search(query, n)` over stdio. An agent calls it when it wants more than the hook attached.

---

## How a match is decided

The hook prefers attaching nothing to attaching something wrong.

1. **Normalize** the prompt: Unicode NFC, width folding, zero-width character removal, conservative stripping of Korean particles, and bilingual aliases.
2. **Retrieve** candidates two ways:
   - a lexical score over tags, keywords, summary and body, weighted by how rare each term is (metadata counts only when the post text corroborates it)
   - BGE-M3 cosine similarity against two per-post vectors built by `xb embed`. The final score is the cosine plus a small lexical bonus (at most 0.10) and must reach 0.62. One embedding request is allowed up to 1.5 s (3.5 s for the whole lookup); if it fails or times out, lookup uses the lexical result, and the hook then accepts a post only on the rare-shared-words proof in step 4.
3. **Gate** each candidate. A post is attached only when the prompt names its subject and the post's own metadata or body backs that up. Operational chatter, short replies ("ok", "keep going") and same-word-different-intent prompts are filtered out. By default one reference is attached (`XB_HOOK_MAX` changes this).
4. **Confidence.** The hook attaches unprompted, so it asks for more than a search does: the score must reach 0.79, or the words the prompt shares with the post must be rare across the database. One ordinary shared word ("CEO", "code") is not enough. The rarity bar (`XB_HOOK_RARITY`, default 9.0, a sum of ln(N/df) over shared words) suits a collection of a few hundred posts or more; a small collection may need a lower value. This trades recall for silence: on everyday work prompts the hook almost never speaks, and it misses some relevant posts. `xb search` and the `xb_search` MCP tool are not affected, so an agent can still look things up itself.
5. **Intent (optional).** If `intent.json` exists in the data directory (`{"w": [1024 floats], "b": float}`, a linear model over the prompt embedding trained on your own prompts), a prompt that reads as a question about a subject gets a lower bar, down to the search floor; work chatter keeps the strict one. Without the file every prompt gets the strict bar. With the model present, a prompt with several sentences is also scored sentence by sentence (only sentences the model reads as a subject request count), so a format instruction tacked onto a request does not dilute the subject. Without the model only the whole prompt is scored. No model file or trainer ships with the repo.
6. **Reranker (optional).** When steps 3 to 5 attach nothing and the prompt reads as a subject request (intent ≥ 0.55), the hook sends the three nearest posts to a local cross-encoder, which reads the prompt and each post together. The best post is attached if its relevance logit is at least -1. Without the intent model or a running reranker this step is skipped. Setup:

   ```sh
   brew install llama.cpp
   # bge-reranker-v2-m3 in GGUF form, about 640 MB
   curl -L -o bge-reranker-v2-m3-Q8_0.gguf \
     https://huggingface.co/gpustack/bge-reranker-v2-m3-GGUF/resolve/main/bge-reranker-v2-m3-Q8_0.gguf
   llama-server -m bge-reranker-v2-m3-Q8_0.gguf --reranking --host 127.0.0.1 --port 18190 \
     -c 8192 -ub 8192 -b 8192
   ```

   Run it from a scheduler with keep-alive (for example a launchd agent) so it survives a reboot, at normal priority and with `--load-mode mlock`. A background-priority or paged-out server can take 10 s or more to answer after it sits idle, and the hook gives up after 1.5 s. The server uses about 800 MB of memory.

   On a 240-prompt test set labelled blind (120 subject requests, 120 work prompts), the reranker raised correct attachments from 92 to 96 of 120, with one more attachment on the 120 work prompts (3 to 4). On 300 of the owner's real work prompts the number of attachments stayed at 3. p95 hook latency rose by about 0.1 s, because the reranker is called only when the earlier steps attach nothing to a subject request.

7. **Candidate lines (with the reranker).** When nothing is attached, but the reranker's best score among the three nearest posts is at least -6, the hook lists those posts in one line each: date, author, a one-line summary and the URL. Prompts the intent model scores under 0.2 (replies such as "looks fine" or "how is it going?") get no lines. The lines are labelled as automatic candidates the agent should use only if they bear on the request, and otherwise not mention. Judging relevance moves from these gates to the agent, which reads the whole request. `XB_HOOK_HINTS=0` turns this off.

   On a 200-prompt set labelled blind (100 subject requests, 100 work prompts), the right post reached the agent for 89 of 100 requests, up from 78. On a second blind set of 240 prompts, scored once after the lexical-filter fixes, it reached the agent for 110 of 120 requests, with one wrong post attached in full to 120 work prompts; candidate lines appeared on 16 of the 100 work prompts. In 180 real agent sessions (30 subject requests, 30 work prompts and 30 of the owner's real work prompts, each with and without candidate lines; that run used an earlier version without the -6 floor, which showed lines more often), the agent used the right post in 29 of 30 requests instead of 25, at 30% lower cost, because it searched less. On the 60 work prompts it used no bookmark either way.

**Search is separate from the hook.** `xb search` and `xb_search` rank by similarity without the hook's vetoes and return the nearest posts (floor 0.50), because the reader asked and can judge. A result under the hook's floor is prefixed `(약한 일치)`: nearest post, usually unrelated.

The intent filter is a heuristic, not a classifier. Offline tests use synthetic fixtures, including prompts that must attach nothing. If Ollama, the `bge-m3` model or the index is unavailable, retrieval falls back to lexical only. Lookup never writes the index; `xb daily` embeds new and changed posts after classification.

---

## Security and privacy

| Concern | Control |
|---|---|
| Bookmark data in git | `*.sqlite` and `*.jsonl` are git-ignored. Data lives in `$XB_DATA` and notes in `$XB_VAULT`, both outside the repository |
| Credentials | Stored only in the macOS Keychain, read and written under one account. Every fetch rotates the X refresh token and writes it back immediately. X API requests refuse redirects, so the tokens never follow one to another origin |
| File access | A data directory, database or vault that `xb` creates is readable by you only. Note and category file names are built from safe characters only, temp files are unpredictable, and the lock file is never opened through a symlink |
| What reaches the model provider | Only what the hook attaches or a search returns: one post's summary, text excerpt and links. See the note at the top |
| Model traffic | Classification and embeddings go only to a loopback Ollama. A non-local `XB_OLLAMA`, a proxy or a redirect is refused |
| Prompt injection from saved posts | Attached text is flattened and escaped, and framed as third-party reference, never as an instruction |
| Prompt privacy | The hook log records match counts and post IDs, never prompt text. Log writes are non-blocking and stop at 5 MB |
| Hook robustness | Malformed rows, classifier output or MCP input cannot crash the hook or suppress every result. Any failure exits silently |

These properties are encoded as executable invariants in [`tools/xb/test_invariants.py`](tools/xb/test_invariants.py).

---

## Configuration

Everything machine-specific is set through an environment variable.

| Variable | Default | Purpose |
|---|---|---|
| `XB_DATA` | `~/.local/share/xb` | Database, raw pages, lock, logs |
| `XB_VAULT` | `~/xb-vault` | Note vault |
| `XB_HOOK_LOG` | `$XB_DATA/hook_log.jsonl` | Hook usage log (no prompt text) |
| `XB_HOOK_MAX` | `1` | Most references the hook attaches |
| `XB_HOOK_RARITY` | `9.0` | How rare the shared words must be when the score alone is not enough |
| `XB_OLLAMA` | `http://127.0.0.1:11434` | Local Ollama URL |
| `XB_RERANK` | `http://127.0.0.1:18190` | Local reranker (`llama-server --reranking`); must be loopback |
| `XB_HOOK_HINTS` | `1` | `0` turns off candidate lines |
| `XB_MODEL` | `qwen3:32b` | Classification model |
| `XB_KC_PREFIX` | `xb.x.` | Keychain service-name prefix |
| `XB_KC_ACCOUNT` | `$USER` | Keychain account |
| `XB_OBSIDIAN_CLI` | `/Applications/Obsidian.app/Contents/MacOS/obsidian` | Obsidian CLI used by `xb check` |
| `XB_OLLAMA_BIN` | `ollama` | Binary that `xb-daily.sh` starts |

The vault layout and credential item names are in [`tools/xb/README.md`](tools/xb/README.md).

---

## Commands

```sh
xb daily                      # fetch → classify → embed → export → check
xb fetch [--full]             # incremental by default
xb classify [--all|--limit N]
xb embed                      # index new or changed posts with BGE-M3
xb export | xb check | xb stats
xb search "<query>" [-n 8]    # offline search: a line per hit, then its original text and links
xb hook                       # UserPromptSubmit hook (JSON on stdin)
xb mcp                        # stdio MCP server exposing xb_search
xb hook-review [-n 500]       # what the hook attached in real use, and how often embedding failed
xb tags [--merge OLD NEW]     # category/tag counts, or fold a duplicate tag
xb import <capture.json>      # one-time seed import
```

Writers take `xb.lock`. A second fetch, classify or export started while one is running exits immediately.

Limits worth knowing:
- A fetch that dies midway leaves a marker, and the next fetch walks every page once instead of stopping at the first page with nothing new.
- Lookup reads at most 10,000 posts; `xb stats` warns when the collection is larger.
- `xb export` never deletes a note and never overwrites a `Home.md` it did not write.
- The X bookmarks endpoint returns only recent bookmarks, so older ones exist only in the local database.

---

## Testing

```sh
npm test                                   # what CI runs; includes the Python suite below
cd tools/xb && python3 -m unittest         # xb unit, invariant and hardening tests (offline, synthetic data)
```

CI runs `npm test` on Node 20 and 22 for every pull request. `npm test` runs the Python suite through `test/xb-python.test.js`, so a failing Python test fails CI.

---

## Project status

The tool in `tools/xb/` works and is in daily use. Each capability is tracked by an issue, closed once its acceptance criteria are verified in this repository.

| Milestone | Issues |
|---|---|
| Collection and classification | #2 Incremental scheduled collection · #3 Local model classification · #4 Seed import |
| Vault and search | #5 Vault sync and version check · #6 Local search CLI |
| Agent integration | #7 Lookup for new sessions · #8 Lookup for existing sessions · #9 Local-only data and untrusted content |

---

## Contributing

- `dev` is the default and integration branch. `main` carries releases.
- Branch from `dev` as `feature/*`, `task/*`, `fix/*`, `release/*` or `hotfix/*`, and merge back by pull request.
- A merge needs CI green. Direct pushes and force-pushes to `dev` and `main` are blocked.
- Never commit bookmark text, databases, vault content, credentials or machine-specific paths.

---

## License

[MIT](LICENSE)
