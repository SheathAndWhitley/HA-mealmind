"""Pluggable LLM backend: ask for a JSON object, get a dict back.

Callers don't care which model answers. Pick it with env vars (see .env.example):

    LLM_BACKEND   ollama (default) | claude | claude_bridge
    LLM_FALLBACK  ollama (default) | none   -- used when the main backend fails

Backends:
- ollama         local Ollama (OLLAMA_HOST, OLLAMA_MODEL). Fully offline.
- claude         runs `claude -p` (Claude Code headless) in this process. Use it when the code
                 runs directly on the machine where Claude Code is installed and logged in.
- claude_bridge  POSTs to tools/claude_bridge.py running on the host (CLAUDE_BRIDGE_URL).
                 Use it from the Docker containers: they don't have Claude Code or its login.

The output is untrusted: anything that isn't a JSON object raises LLMError, and callers treat
that as "reject" (see CLAUDE.md).
"""

import json
import logging
import os
import subprocess
import tempfile
import urllib.error
import urllib.request

log = logging.getLogger(__name__)

DEFAULT_OLLAMA_MODEL = "hf.co/mistralai/Ministral-3-8B-Instruct-2512-GGUF:Q4_K_M"
DEFAULT_CLAUDE_MODEL = "haiku"     # cheap and fast; the checks are short yes/no judgements
DEFAULT_BRIDGE_URL = "http://127.0.0.1:8765"
CLAUDE_TIMEOUT_S = 120
JSON_ONLY = "Respond with one JSON object only: no prose, no code fences."


class LLMError(RuntimeError):
    pass


def _env(name: str, default: str) -> str:
    return (os.getenv(name) or default).strip()


def parse_json_object(text: str) -> dict:
    """First JSON object in `text` (tolerates code fences or chatter around it)."""
    text = (text or "").strip()
    start = text.find("{")
    while start != -1:
        try:
            value, _ = json.JSONDecoder().raw_decode(text, start)
        except json.JSONDecodeError:
            start = text.find("{", start + 1)
            continue
        if isinstance(value, dict):
            return value
        start = text.find("{", start + 1)
    raise LLMError(f"no JSON object in LLM output: {text[:200]!r}")


# --------------------------------------------------------------------------- #
# Backends
# --------------------------------------------------------------------------- #

def _ollama(prompt: str, options: dict | None, keep_alive: str | None) -> dict:
    import ollama  # only needed for this backend

    response = ollama.chat(
        model=_env("OLLAMA_MODEL", DEFAULT_OLLAMA_MODEL),
        format="json",
        messages=[{"role": "user", "content": prompt}],
        options=options or {},
        keep_alive=keep_alive,
    )
    return parse_json_object(response.message.content)


def claude_command(model: str) -> list[str]:
    """`claude -p` with no tools, no MCP servers and no saved session: the prompt contains
    scraped recipe text, so the model must not be able to do anything but answer."""
    return [_env("CLAUDE_BIN", "claude"), "-p",
            "--output-format", "json",
            "--model", model,
            "--tools", "",
            "--strict-mcp-config",
            "--no-session-persistence",
            "--system-prompt", "You are a helper inside a recipe app. " + JSON_ONLY]


def run_claude(prompt: str, model: str, timeout: float = CLAUDE_TIMEOUT_S) -> str:
    """Run Claude Code headless and return its answer text. Shared with tools/claude_bridge.py."""
    # Empty working dir: no CLAUDE.md or project settings get pulled into the call.
    with tempfile.TemporaryDirectory(prefix="mealmind-llm-") as cwd:
        try:
            proc = subprocess.run(claude_command(model), input=prompt, capture_output=True,
                                  text=True, timeout=timeout, cwd=cwd)
        except FileNotFoundError as e:
            raise LLMError("claude not found (set CLAUDE_BIN)") from e
        except subprocess.TimeoutExpired as e:
            raise LLMError(f"claude timed out after {timeout:.0f}s") from e
    try:
        out = json.loads(proc.stdout)
    except json.JSONDecodeError as e:
        raise LLMError(f"claude exited {proc.returncode}: {(proc.stderr or proc.stdout)[:300]}") from e
    if proc.returncode != 0 or out.get("is_error"):
        raise LLMError(f"claude error: {str(out.get('result') or proc.stderr)[:300]}")
    return str(out.get("result") or "")


def _claude(prompt: str) -> dict:
    return parse_json_object(run_claude(prompt, _env("CLAUDE_MODEL", DEFAULT_CLAUDE_MODEL)))


def _claude_bridge(prompt: str) -> dict:
    url = _env("CLAUDE_BRIDGE_URL", DEFAULT_BRIDGE_URL).rstrip("/") + "/v1/complete"
    body = json.dumps({"prompt": prompt, "model": _env("CLAUDE_MODEL", DEFAULT_CLAUDE_MODEL)})
    headers = {"Content-Type": "application/json"}
    if token := os.getenv("CLAUDE_BRIDGE_TOKEN"):
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=body.encode(), headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=CLAUDE_TIMEOUT_S + 10) as resp:
            data = json.loads(resp.read())
    except urllib.error.HTTPError as e:
        raise LLMError(f"bridge HTTP {e.code}: {e.read()[:300]!r}") from e
    except (urllib.error.URLError, OSError, json.JSONDecodeError) as e:
        raise LLMError(f"bridge unreachable at {url}: {e}") from e
    return parse_json_object(data.get("text", ""))


# --------------------------------------------------------------------------- #
# Public API
# --------------------------------------------------------------------------- #

def backend_name() -> str:
    return _env("LLM_BACKEND", "ollama").lower()


def _call(backend: str, prompt: str, options, keep_alive) -> dict:
    if backend == "ollama":
        return _ollama(prompt, options, keep_alive)
    if backend == "claude":
        return _claude(prompt)
    if backend == "claude_bridge":
        return _claude_bridge(prompt)
    raise LLMError(f"unknown LLM_BACKEND {backend!r}")


def complete_json(prompt: str, *, ollama_options: dict | None = None,
                  keep_alive: str | None = None) -> dict:
    """Send `prompt`, return the JSON object the model answered with.

    Tries LLM_BACKEND, then LLM_FALLBACK (default ollama) if that is different and not "none".
    Raises LLMError (or the backend's exception) when every option failed.
    """
    primary = backend_name()
    fallback = _env("LLM_FALLBACK", "ollama").lower()
    try:
        return _call(primary, prompt, ollama_options, keep_alive)
    except Exception:
        if fallback in ("", "none", primary):
            raise
        log.warning("LLM backend %s failed, falling back to %s", primary, fallback, exc_info=True)
    return _call(fallback, prompt, ollama_options, keep_alive)
