# X-brain

X-brain turns your saved X (Twitter) bookmarks into a private, local knowledge base that your coding agents can read.

Most bookmarks are one line above the thing worth saving: a linked page, a quoted post, a diagram with the text inside the picture. X-brain reads those too, so "how does a bloom filter work" finds the post whose image explains it.

- **Collect** new bookmarks on a schedule, within a spend cap you set. A run cut short continues where it stopped.
- **Read** what each post points to: linked pages, quoted posts, X articles and the text inside images.
- **Classify** each one with a model that runs on your own machine.
- **Search** it all offline, open one post in full, or list every post that matches a filter.
- **Offer** a matching post to Claude Code, Codex or Hermes when a prompt calls for it, once per session. Otherwise stay silent.
- **Keep** an Obsidian vault up to date.

Search, classification, image reading and storage all run locally, and none of your data is ever committed. Two things leave the machine by design. Reading a linked page requests that public address, without cookies or credentials. And when the hook shows a post, or an agent asks for one, that text becomes part of the prompt and goes to whichever model provider your agent uses.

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
X bookmarks API ──fetch──▶ SQLite (local) ◀──enrich── linked pages, quoted posts, text in images
                               │
             classify (local LLM: summary, category, tags)
             embed    (local BGE-M3 vectors, per post and per passage)
                               │
          ┌────────────────────┼─────────────────────┐
          ▼                    ▼                     ▼
   Obsidian vault     xb search · show · list    xb hook · xb mcp
```

| Stage | What happens | Where it runs |
|---|---|---|
| Fetch | Walks bookmarks newest first until it reaches posts an earlier *completed* run covered. If the spend cap or the network stops it, the next run picks up from there | X API |
| Enrich | Linked pages (a repository's README for GitHub), quoted posts and author names (X's public embed endpoint, free), X articles, and text in images through the macOS Vision framework | Public web, then local |
| Classify | Summary, one category and specific tags per post. A post with little text of its own is judged by what it points to | Local Ollama |
| Embed | Three BGE-M3 vectors per post, one per passage of long text and linked content, and a word index | Local Ollama |
| Export | One note per post, one map of contents per category, a dashboard. Your own notes below `## 메모` survive re-export | Local files |
| Backup | A checked copy of the database per day, five kept. X only returns recent bookmarks, so older ones exist nowhere else | Local files |

Every step runs even when an earlier one fails, and `xb daily` still exits non-zero so the scheduler notices. If nothing has been collected for two days, search results say so.

The code is in [`tools/xb/`](tools/xb/). It uses only the Python 3 standard library, plus HTTP to a local Ollama.

---

## Quick start

Requirements:
- macOS (for the Keychain)
- Python 3.9 or later (standard library only)
- [Ollama](https://ollama.com) with `qwen3:8b` for classification and `bge-m3` for embeddings
- an X developer app with OAuth2 user tokens
- optional: the Swift compiler (`xcode-select --install`), to read text in images

```sh
# 1. Put the CLI on your PATH
ln -s "$PWD/tools/xb/xb.sh" ~/.local/bin/xb

# 2. Pull the local models
ollama pull qwen3:8b
ollama pull bge-m3

# 3. Store X credentials in the macOS Keychain (see "X credentials" below)

# 4. First run: fetch → enrich → classify → embed → export → check → backup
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

Run `tools/xb/xb-daily.sh` once or twice a day from launchd or cron. This repository does not install a schedule. The script starts `ollama serve` only if Ollama isn't already running, and it only stops a server it started itself.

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

Keep the timeout at 5 seconds or more. The hook allows up to 1.5 seconds for the embedding and 2.5 for the reranker, and Claude Code drops the answer of a hook that runs over its timeout, so with a shorter one posts go missing without a message.

On each prompt the hook reads the prompt as JSON from stdin. It then prints either nothing, or a single `hookSpecificOutput.additionalContext` block listing the matching posts. That block is labelled as third-party reference material, not as instructions. Messages relayed from other agents get nothing, and neither does a run a program started (`claude -p`, the Agent SDK). Of a prompt over 3,000 characters only its two ends are read, because what is asked stands before or after the pasted material.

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

This exposes three read-only tools over stdio:

| Tool | For |
|---|---|
| `xb_search(query, n)` | the posts nearest to a question, with the passage that matched |
| `xb_get(id)` | one post in full: text, view and save counts, linked pages, quoted post, text in images |
| `xb_list(match, tag, author, since, sort, n)` | every post that fits a filter, for questions about the collection as a whole |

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
6. **Reranker (optional).** The steps above decide *whether* a post belongs in this prompt. *Which* one is decided by the search behind `xb search`: it picks five posts by meaning and words, and a local cross-encoder reads the prompt together with each, or with the passage of linked content that matched. If it prefers another post to the one the steps chose, that one is attached. If the steps chose none and the prompt reads as a subject request (intent ≥ 0.55), the best post is attached when its relevance logit is at least -1. Without the intent model or a running reranker the earlier steps stand alone. Setup:

   ```sh
   brew install llama.cpp
   # bge-reranker-v2-m3 in GGUF form, about 640 MB
   curl -L -o bge-reranker-v2-m3-Q8_0.gguf \
     https://huggingface.co/gpustack/bge-reranker-v2-m3-GGUF/resolve/main/bge-reranker-v2-m3-Q8_0.gguf
   llama-server -m bge-reranker-v2-m3-Q8_0.gguf --reranking --host 127.0.0.1 --port 18190 \
     -c 8192 -ub 8192 -b 8192 -t 2 -tb 2
   ```

   On Apple silicon the model runs on the GPU. With the default thread count the processor spends seven times as much work waiting for it (3.0 against 0.4 CPU seconds per request, both answering in 0.42 s).

   Run it from a scheduler with keep-alive (for example a launchd agent) so it survives a reboot, at normal priority and with `--load-mode mlock`. A background-priority or paged-out server can take 10 s or more to answer after it sits idle, and the hook gives up after 1.5 s. The server uses about 800 MB of memory.

   On a 240-prompt test set labelled blind (120 subject requests, 120 work prompts), the reranker raised correct attachments from 92 to 96 of 120, with one more attachment on the 120 work prompts (3 to 4). On 300 of the owner's real work prompts the number of attachments stayed at 3. p95 hook latency rose by about 0.1 s, because the reranker is called only when the earlier steps attach nothing to a subject request.

7. **Candidate lines (with the reranker).** Beside an attached post, up to two others that score at least -2.5 are named in one line each: when the wrong post is attached, the right one is usually next in line. When nothing is attached but the reranker's best score is at least -2.5, the hook lists the nearest posts in one line each and leaves the judgement to the agent. The bar comes from use: over 14 days the earlier one (-6) showed candidates 346 times and 8 were cited, 6 of them scoring -2.2 or better.
8. **Asking for something saved.** "the thumbnail list I bookmarked", "…있었는데" and "읽었던 글" ask for the collection itself. For these the hook runs a full search, whatever the filters above say.
9. **Once per session.** A post already shown in a session is not shown again. Session ids are stored hashed in the hook log.

**Search is separate from the hook.** `xb search` and `xb_search` have no vetoes, because the reader asked and can judge. Three signals decide:

1. *Meaning*: the question's vector against the post's vectors and its passages.
2. *Words*: BM25 over everything stored about a post (SQLite FTS5), at most .07. Vectors blur names, so a product mentioned in the post and in the question used to be missed.
3. *A second reading*: the local reranker reads the question against the ten best posts and orders them.

A result the reranker thinks little of is prefixed `(약한 일치)`; 2 to 8% of those were right in tests. Without the reranker the first two signals stand, and without Ollama the words do.

**How well it works.** The questions were written without sight of the code. "Vectors only" is the version before words and the reranker joined the search, over the same collection of about 1,300 posts.

| | Vectors only | Now |
|---|---|---|
| Search, 243 new questions scored once: right post in the top five | 94% | 99% |
| Search, 560 questions used in tuning, answer in the post itself | 96% | 99% |
| Search, 80 questions used in tuning, answer only in linked content | 91% | 94% |
| Hook, 92 new prompts scored once: right post shown | 76% | 91% |
| Hook, 560 prompts used in tuning, answer in the post itself | 87% | 94% |
| Hook, 80 prompts used in tuning, answer only in linked content | 64% | 83% |
| Hook, 620 test prompts that need no bookmark: anything shown | 5% | 7% |
| Hook, 813 real prompts from work sessions: anything shown | 3.4% | 3.8% |

The intent filter is a heuristic, not a classifier. Offline tests use synthetic fixtures, including prompts that must attach nothing. If Ollama, the `bge-m3` model or the index is unavailable, retrieval falls back to lexical only. Lookup never writes the index; `xb daily` embeds new and changed posts after classification.

---

## Security and privacy

| Concern | Control |
|---|---|
| Bookmark data in git | `*.sqlite` and `*.jsonl` are git-ignored. Data lives in `$XB_DATA` and notes in `$XB_VAULT`, both outside the repository |
| Credentials | Stored only in the macOS Keychain, read and written under one account. Every fetch rotates the X refresh token and writes it back immediately. X API requests refuse redirects, so the tokens never follow one to another origin |
| Requests to saved links | Only http(s) on standard ports to public addresses. Loopback, private and link-local targets are refused, on redirects too. No cookies, no credentials, size and time limits. `XB_ENRICH=0` turns it off |
| File access | A data directory, database or vault that `xb` creates is readable by you only. Note and category file names are built from safe characters only, temp files are unpredictable, and the lock file is never opened through a symlink |
| What reaches the model provider | Only what the hook attaches or a search returns: one post's summary, text excerpt and links. See the note at the top |
| Model traffic | Classification and embeddings go only to a loopback Ollama. A non-local `XB_OLLAMA`, a proxy or a redirect is refused |
| Prompt injection from saved posts | Attached text is flattened and escaped, and framed as third-party reference, never as an instruction |
| Prompt privacy | The hook log records match counts, post IDs and a hash of the session id, never prompt text. Log writes are non-blocking; the daily run rotates the file |
| Hook robustness | Malformed rows, classifier output or MCP input cannot crash the hook or suppress every result. Any failure exits silently |

These properties are encoded as executable invariants in [`tools/xb/test_invariants.py`](tools/xb/test_invariants.py).

---

## Configuration

Settings are environment variables. Put them in `~/.config/xb/config.json` and every caller (hook, MCP server, scheduler, shell) sees the same ones; a variable set in the environment wins.

```json
{ "XB_DATA": "~/bookmarks", "XB_VAULT": "~/Documents/Vault/X Bookmarks", "XB_MONTH_CAP_USD": 5 }
```

| Variable | Default | Purpose |
|---|---|---|
| `XB_DATA` | `~/.local/share/xb` | Database, raw pages, lock, logs |
| `XB_VAULT` | `~/xb-vault` | Note vault |
| `XB_CONFIG` | `~/.config/xb/config.json` | Settings file |
| `XB_MONTH_CAP_USD`, `XB_DAY_CAP_USD` | `5`, `1` | Most the X API may cost. A bookmark read costs $0.001; a request that could pass a cap is not sent |
| `XB_SCHEDULED_ONLY` | unset | `1` allows X API reads only when `XB_SCHEDULED=1` is set, as in a launchd job |
| `XB_ENRICH` | `1` | `0` keeps `xb enrich` off the network |
| `XB_HOOK_LOG` | `$XB_DATA/hook_log.jsonl` | Hook usage log (no prompt text) |
| `XB_HOOK_MAX` | `1` | Most references the hook attaches |
| `XB_HOOK_RARITY` | `9.0` | How rare the shared words must be when the score alone is not enough |
| `XB_OLLAMA` | `http://127.0.0.1:11434` | Local Ollama URL |
| `XB_RERANK` | `http://127.0.0.1:18190` | Local reranker (`llama-server --reranking`); must be loopback |
| `XB_HOOK_HINTS` | `1` | `0` turns off candidate lines |
| `XB_MODEL` | `qwen3:8b` | Classification model |
| `XB_KC_PREFIX` | `xb.x.` | Keychain service-name prefix |
| `XB_KC_ACCOUNT` | `$USER` | Keychain account |
| `XB_OBSIDIAN_CLI` | `/Applications/Obsidian.app/Contents/MacOS/obsidian` | Obsidian CLI used by `xb check` |
| `XB_OLLAMA_BIN` | `ollama` | Binary that `xb-daily.sh` starts |

The vault layout and credential item names are in [`tools/xb/README.md`](tools/xb/README.md).

---

## Commands

```sh
xb search "<query>" [-n 8]    # nearest posts, with their text and the passage that matched
xb show <id or URL>           # one post in full, with everything it points to
xb list [--match REGEX] [--tag T] [--author A] [--since YYYY-MM-DD]
        [--sort saved|date|views|likes|bookmarks|reposts|replies] [-n 50] [--json]
xb daily                      # fetch → enrich → classify → embed → export → check → backup
xb fetch [--full]             # incremental by default
xb enrich | xb classify [--all|--limit N] | xb embed [--all]
xb export | xb check | xb backup | xb stats
xb hook                       # prompt hook (JSON on stdin)
xb mcp                        # stdio MCP server
xb hook-review [-n 500]       # what the hook showed in real use, how fast, and how often embedding failed
xb tags [--normalize] [--merge OLD NEW]
xb import <capture.json>      # one-time seed import
```

Writers take `xb.lock`. A second fetch, classify or export started while one is running exits immediately.

Limits worth knowing:
- Text in images needs macOS with Swift. Handwriting is mostly unreadable to it, and such results are dropped rather than stored.
- A linked page that needs a login, or builds itself with JavaScript, yields little more than its title and description.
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
