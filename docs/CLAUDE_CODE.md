# Using Claude Code with Mealmind

Two independent pieces, both optional. Ollama stays the default and the fallback, so
everything still works offline.

1. **Mealmind → Claude Code**: the bot's recipe fit checks use Claude (via Claude Code
   headless, `claude -p`) instead of the local Ollama model. Billed to your Claude plan, no API key.
2. **Claude Code → Mealmind**: an MCP server, so you can ask Claude Code things like
   "what can I cook tonight with what's in the fridge?" and it reads your recipes and pantry.

Everything below runs on the ThinkCentre, from the deploy checkout (`/DATA/AppData/HA-mealmind`).
Claude Code must be installed and logged in there as your user (`claude` then `/login` once).

---

## 1. Claude as the bot's LLM

### How the containers reach Claude Code

The containers don't have Claude Code or your login. Instead of mounting `claude` and
`~/.claude` into them (root-owned files in your home, token refresh races, Node version
coupling), a tiny **host-side bridge** runs as you and does the `claude -p` calls:

```
mealmind-bot (Docker, host network) --HTTP--> 127.0.0.1:8765 tools/claude_bridge.py (host, you)
                                                     └── claude -p --model haiku --tools "" ...
```

- `tools/claude_bridge.py` is standard-library Python, so the host's `python3` is enough (no pip).
- It listens on 127.0.0.1 only (refuses anything else unless `CLAUDE_BRIDGE_TOKEN` is set).
  The containers use `network_mode: host`, so 127.0.0.1 is the host.
- Each call runs `claude -p` with **no tools, no MCP servers, no saved session**, in an empty temp
  folder. Recipe text is scraped from the web, so the model can only answer, not act.
- At most 2 calls run at once (`CLAUDE_BRIDGE_CONCURRENCY`). Models are limited to the aliases
  haiku / sonnet / opus.

### Setup

```bash
cd /DATA/AppData/HA-mealmind
# quick test in the foreground
python3 tools/claude_bridge.py
curl -s localhost:8765/health                                  # {"status": "ok"}
curl -s localhost:8765/v1/complete -H 'Content-Type: application/json' \
     -d '{"prompt": "Reply with {\"ok\": true}"}'               # {"text": "{\"ok\": true}"}

# run it as a service (survives reboots)
mkdir -p ~/.config/systemd/user
cp tools/claude-bridge.service ~/.config/systemd/user/
systemctl --user daemon-reload && systemctl --user enable --now claude-bridge
sudo loginctl enable-linger "$USER"
```

If `claude` isn't in `~/.local/bin`, fix the `PATH` line in the service (`which claude`).

Then in `.env`:

```bash
LLM_BACKEND=claude_bridge
LLM_FALLBACK=ollama      # if the bridge is down or you hit a usage limit, Ollama answers
CLAUDE_MODEL=haiku       # cheap and fast; the checks are short yes/no judgements
```

and `docker compose up -d --build`. Bot logs show `falling back to ollama` when the fallback is used.

Outside Docker (laptop `.venv`, or the host directly) use `LLM_BACKEND=claude` instead: it runs
`claude -p` in-process, no bridge needed.

### Things to know
- Each fit check is one `claude -p` run (~3-10 s with startup). A `/dinner` does up to
  `MAX_LLM_CHECKS` (15) of them, one after another, so it's roughly as slow as Ollama on CPU,
  but more accurate. It counts against your plan's usage limits.
- This is for your own household's use. It's not a way to serve other people from your account.
- Diet/allergy rules are still enforced in code first (`has_banned_ingredients`); the LLM only
  judges taste/fit, whichever backend answers.
- Older Claude Code versions may not know `--tools ""` or `--no-session-persistence`; update
  with `claude update` if the bridge log shows an "unknown option" error.

---

## 2. Mealmind as an MCP server for Claude Code

`backend/src/mcp_server.py` speaks MCP over stdio with the standard library only. It runs
**inside the web container** (which already has Python, the DB and the scoring code), started
by Claude Code through `docker exec`:

```bash
docker compose up -d --build        # the image needs the new file
claude mcp add --scope user mealmind -- docker exec -i mealmind-web python backend/src/mcp_server.py
claude mcp list                     # mealmind: ... ✓ Connected
```

Your user needs to be able to run `docker` without sudo (`docker ps` works). If the web UI
isn't on port 8099, add `-e MEALMIND_URL=http://127.0.0.1:<port>` after `exec -i`.

### Tools

| Tool | What it does | Source |
|---|---|---|
| `search_recipes` | text / tag / ingredient / max total minutes | DB (read-only) |
| `get_recipe` | ingredients, steps, tags, times, plus have / missing from the pantry | DB |
| `pantry_contents` | items with quantity, best-before and cupboard/shelf, soonest first | DB |
| `cook_now` | recipes ranked by pantry coverage and use-soon items (`pantry_score.suggest`) | DB |
| `tonight_suggestion` | the same pick Home Assistant shows; `reroll: true` for another | `/api/suggestion/tonight` |
| `rate_meal` | rate 1-5 (+ comment), defaults to tonight's recipe | `/api/recipes/<id>/rate` |

`rate_meal` returns "rating storage is not available yet" until the taste-learning work
(`ratings.py`, `ranking.py`) is applied; once it is, ratings also steer `tonight_suggestion`.

Example prompts:
- "What can I cook tonight with what's in the fridge? Max 2 things missing."
- "Anything in the pantry going off this week? Find a recipe that uses it."
- "What's tonight's suggestion? Reroll it, I had pasta yesterday."
- "We had the chorizo lasagne, rate it 4 for kristian: a bit too salty."

The server is read-only on the DB; the only writes (reroll, rating) go through the web app's API.
Like the web UI, there's no login, so keep it on the ThinkCentre.
