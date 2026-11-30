#!/usr/bin/env python3
"""Host-side bridge so the Mealmind containers can use Claude Code as their LLM.

Runs on the ThinkCentre host as your own user (where `claude` is installed and logged in),
with the system python3 only (no pip needed). The containers use host networking, so they
reach it at http://127.0.0.1:8765 with LLM_BACKEND=claude_bridge.

    python3 tools/claude_bridge.py            # foreground, Ctrl+C to stop
    # or as a service: see tools/claude-bridge.service and docs/CLAUDE_CODE.md

    POST /v1/complete  {"prompt": str, "model": str?}  -> {"text": str}
    GET  /health                                       -> {"status": "ok"}

Why a bridge instead of mounting `claude` into the containers: the login stays in your home
directory, owned by you, and only this one small process can spend your Claude plan.

Env: CLAUDE_BRIDGE_HOST (127.0.0.1), CLAUDE_BRIDGE_PORT (8765), CLAUDE_BRIDGE_TOKEN (optional,
then clients must send "Authorization: Bearer <token>"), CLAUDE_BIN, CLAUDE_MODEL (haiku),
CLAUDE_BRIDGE_CONCURRENCY (2).
"""

import hmac
import json
import logging
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend" / "src"))
from llm import DEFAULT_CLAUDE_MODEL, LLMError, run_claude  # noqa: E402

MAX_BODY = 64 * 1024         # a recipe check is ~2 KB; refuse anything silly
ALLOWED_MODELS = {"haiku", "sonnet", "opus"}   # aliases only, so a client can't pick anything

HOST = os.getenv("CLAUDE_BRIDGE_HOST", "127.0.0.1")
PORT = int(os.getenv("CLAUDE_BRIDGE_PORT", "8765"))
TOKEN = os.getenv("CLAUDE_BRIDGE_TOKEN", "")
DEFAULT_MODEL = os.getenv("CLAUDE_MODEL", DEFAULT_CLAUDE_MODEL)
# Bound parallel `claude` processes (each one is a Node process plus a request to your plan).
_slots = threading.BoundedSemaphore(int(os.getenv("CLAUDE_BRIDGE_CONCURRENCY", "2")))

log = logging.getLogger("claude_bridge")


class Handler(BaseHTTPRequestHandler):
    server_version = "mealmind-claude-bridge/1"

    def _send(self, status: int, payload: dict) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _authorized(self) -> bool:
        if not TOKEN:
            return True
        given = self.headers.get("Authorization", "").removeprefix("Bearer ").strip()
        return hmac.compare_digest(given.encode(), TOKEN.encode())

    def do_GET(self):
        if self.path == "/health":
            return self._send(200, {"status": "ok"})
        self._send(404, {"error": "not found"})

    def do_POST(self):
        if self.path != "/v1/complete":
            return self._send(404, {"error": "not found"})
        if not self._authorized():
            return self._send(401, {"error": "bad or missing token"})
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = -1
        if not 0 < length <= MAX_BODY:
            return self._send(413, {"error": f"body must be 1..{MAX_BODY} bytes"})
        try:
            data = json.loads(self.rfile.read(length))
            prompt = data["prompt"]
            model = data.get("model") or DEFAULT_MODEL
            if not isinstance(prompt, str) or not prompt.strip() or not isinstance(model, str):
                raise ValueError
        except (ValueError, KeyError, TypeError, json.JSONDecodeError):
            return self._send(400, {"error": 'expected {"prompt": str, "model": str?}'})
        if model not in ALLOWED_MODELS:
            return self._send(400, {"error": f"model must be one of {sorted(ALLOWED_MODELS)}"})

        with _slots:
            try:
                text = run_claude(prompt, model)
            except LLMError as e:
                log.warning("claude call failed: %s", e)
                return self._send(502, {"error": str(e)})
        self._send(200, {"text": text})

    def log_message(self, fmt, *args):  # one line per request, no prompt contents
        log.info("%s %s", self.address_string(), fmt % args)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if HOST not in ("127.0.0.1", "localhost", "::1") and not TOKEN:
        sys.exit("Refusing to listen beyond localhost without CLAUDE_BRIDGE_TOKEN set.")
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    log.info("Claude bridge on http://%s:%d (default model %s)", HOST, PORT, DEFAULT_MODEL)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
