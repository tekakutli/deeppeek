"""
llm.client — LLM client with health probe, per-call timeout, and
live-call logging.

STABLE.  Only changes when the wire format for the OpenAI-compatible
endpoint changes.

The default constants live here so a caller that omits `url` /
`model` / `timeout` still gets something sensible.  Change them in
this file if your local server's defaults differ.

Model-name namespace (2026-12-04)
---------------------------------
`DEFAULT_LLM_MODEL` is a *llama-swap model name* — it must match an
entry in llama-swap's `models:` block in
`~/files/org/dotfiles/llama-swap/config.yaml`.  This is a different
namespace from the web-chat routing keys in `daemon/models.py`
(`"deepseek"`, `"gemini"`), which route to chat.deepseek.com /
gemini.google.com through the deeppeek daemon.  Both namespaces
happen to travel in the same `"model"` JSON field on the wire, but
they target different servers and are owned by different
components:

    · DEFAULT_LLM_MODEL  →  llama-swap (localhost:6006 by default)
    · daemon/models.py   →  deeppeek daemon (localhost:8766 by default)

Do NOT unify them.  An earlier change imported `daemon/models.py`'s
`DEFAULT_MODEL` here, which silently routed the extension's context
menu and `deeppeek editor` to a web-chat routing key that llama-swap
had never heard of.  Reverted 2026-12-04.

Users can override this per-invocation with `--model`, and the
extension's Options page overrides it at runtime (via
`browser.storage.local.llmModel`, which `bg-contextmenu.js` reads
on every click).

Model override persistence (2026-12-12)
---------------------------------------
Besides the per-invocation `--model` flag and the extension's
`browser.storage.local.llmModel`, the effective *default* model can
be set at runtime by a GUI (`llm_scripts/select_model`) and shared
by every deeppeek process (CLI, editor framework, native host)
within the login session.  Resolution ladder (highest wins):

    1. LLMClient(model="…") / client.model = "…"   (explicit)
    2. DEEPPEEK_LLM_MODEL environment variable
    3. runtime-file override  →  $XDG_RUNTIME_DIR/deeppeek/model_override
    4. DEFAULT_LLM_MODEL                           (last resort)

The runtime file lives under `$XDG_RUNTIME_DIR` (fallback: `/tmp`),
so it is wiped by `pam_systemd` on logout — it survives browser
restarts, daemon restarts, and tab reloads, but not a reboot.
That is intentional: the dropdown is a *session* setting, not a
configuration file.  `set_default_model(None)` clears it.

The `LLMClient.model` attribute is now a property that re-reads
the ladder on every access, so a long-lived client (daemon,
editor framework) observes a dropdown change *after* construction.
`_cache_path` hashes `self.model`, so different override models
produce distinct cache entries automatically.

Tab hints (2026-11-23)
----------------------
`call()` accepts an optional `deeppeek_hints` dict that is merged
into the request body under the key `"deeppeek"`.  Non-deeppeek
servers (llama.cpp, llama-swap pass-through, OpenAI) ignore unknown
body fields, so this is safe against any backend.  The deeppeek
daemon reads `deeppeek.tab` to override its per-request tab
behaviour (container, reuse, tab_id).

Probe short-circuit (2026-11-23)
--------------------------------
The deeppeek daemon's `/v1/chat/completions` triggers a full
browser cycle (open tab, submit, stream).  That makes the probe —
whose job is only to confirm the endpoint is up — expensive and
observable (opens a tab!).  The client now sends an
`X-Deeppeek-Probe: 1` header on the probe POST; a deeppeek daemon
sees it and returns a stub completion without touching the
browser.  Standard OpenAI-compatible backends (llama-swap,
llama.cpp, vLLM, ollama) ignore unknown headers, so the probe
behaves exactly as before against them — cold-start warmup intact.

If llama-swap (or another proxy) is in front of the deeppeek
daemon, the header passes through unchanged and the daemon still
short-circuits.

API key (2026-11-29)
--------------------
`__init__` accepts an optional `api_key`.  When set, every
`probe()` and `call()` request sends `Authorization: Bearer <key>`.
This is what the DSX browser extension's options page wires
through the native host so remote endpoints behind auth work
identically from the CLI and from the context menu.  Default
(None) preserves the old behaviour: no Authorization header.

Error reporting (2026-11-29)
----------------------------
`call()` and `probe()` now populate `self.last_error` with a
human-readable failure cause whenever they return None/False.
This is what lets `extension/native/host.py` surface a useful
message to the extension toast (connection refused, timeout,
HTTP error, SSE error frame) instead of the old catch-all
"LLM returned None (see native host stderr)" — which was useless
because native-host stderr is invisible to the extension user.
`editor.py` uses the same attribute to replace its equally opaque
"LLM returned None" stage error.
"""

import hashlib
import json
import os
import socket
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Optional


# ---------------------------------------------------------------------------
# Defaults
# ---------------------------------------------------------------------------

# llama-swap endpoint (see ~/files/org/dotfiles/llama-swap/config.yaml).
# llama-swap lazy-loads models on first request, so the first call after
# startup can block for 30–90s while the gguf mmaps and CUDA context warms.
DEFAULT_LLM_URL = "http://localhost:6006/v1/chat/completions"

# Model key — must match a `models:` entry in llama-swap's config.yaml
# exactly, not the gguf filename.  This is a llama-swap model name, NOT
# a web-chat routing key.  See "Model-name namespace" in the module
# docstring.
# DEFAULT_LLM_MODEL = "qwen3.5-35b-heretic-mtp-mini"
# DEFAULT_LLM_MODEL = "deepseek"
DEFAULT_LLM_MODEL = "qwen4-35b-a3b-unbound-non-thinking"

# Per-call timeout in seconds.  None = no timeout — wait however long the
# model needs for cold-start + generation.
DEFAULT_LLM_TIMEOUT = None

# Health-probe timeout.  Deliberately generous so a cold-start warmup on
# the first probe doesn't false-negative.  A truly-down endpoint still
# fails fast because the TCP connect is refused immediately.
DEFAULT_PROBE_TIMEOUT = 180


# ---------------------------------------------------------------------------
# Model override persistence
# ---------------------------------------------------------------------------
#
# A runtime-file override lets a GUI (`llm_scripts/select_model`) change
# the effective default model for the whole login session — visible to
# every deeppeek process (CLI, editor framework, native host) — without
# persisting across reboots and without a config file.
#
# Priority:  explicit ctor/property > DEEPPEEK_LLM_MODEL env >
#            runtime file > DEFAULT_LLM_MODEL

_RUNTIME_DIR = Path(
    os.environ.get("XDG_RUNTIME_DIR") or "/tmp"
) / "deeppeek"
_MODEL_OVERRIDE_PATH = _RUNTIME_DIR / "model_override"


def set_default_model(model: Optional[str]) -> None:
    """Set or clear the effective default-model override.

    Pass None to clear.  Silent on missing file when clearing.
    Writes a runtime file that every deeppeek process resolves
    through `get_default_model()`; no config file is touched, and
    the override is wiped on logout by `pam_systemd`.
    """
    if model is None:
        try:
            _MODEL_OVERRIDE_PATH.unlink()
        except FileNotFoundError:
            pass
        return
    _RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    _MODEL_OVERRIDE_PATH.write_text(model.strip() + "\n")


def get_default_model() -> str:
    """Resolve the effective default model.

    `DEEPPEEK_LLM_MODEL` env var wins (escape hatch for CI / one-off
    runs).  Otherwise a runtime-file override beats `DEFAULT_LLM_MODEL`.
    """
    env = os.environ.get("DEEPPEEK_LLM_MODEL")
    if env and env.strip():
        return env.strip()
    try:
        override = _MODEL_OVERRIDE_PATH.read_text().strip()
    except OSError:
        override = ""
    return override or DEFAULT_LLM_MODEL


def _http_error_body(e: urllib.error.HTTPError) -> str:
    """Return the response body of an HTTPError as text, or '' on failure."""
    try:
        return e.read().decode("utf-8", "replace")
    except Exception:
        return ""


def _describe_network_error(reason, url: str, timeout) -> str:
    """Turn a urllib URLError.reason into a human-readable hint.

    Covers the three cases users actually hit: server not running
    (connection refused), DNS failure (typo'd hostname), and timeout.
    Anything else falls through to the raw reason text.
    """
    if isinstance(reason, ConnectionRefusedError):
        return (f"connection refused at {url} — is the LLM server "
                f"(llama-swap / deeppeek daemon) running?")
    if isinstance(reason, (socket.timeout, TimeoutError)):
        return (f"timed out after {timeout}s waiting for {url}"
                if timeout is not None
                else f"timed out waiting for {url}")
    if isinstance(reason, socket.gaierror):
        return f"DNS lookup failed for host in {url}: {reason}"
    return f"cannot reach {url}: {reason}"


class LLMClient:
    def __init__(self, url: str = DEFAULT_LLM_URL,
                 model: Optional[str] = None,
                 cache_dir: Optional[Path] = None,
                 max_calls: Optional[int] = None,
                 timeout: Optional[int] = DEFAULT_LLM_TIMEOUT,
                 stream: bool = True,
                 api_key: Optional[str] = None):
        self.url = url
        # Explicit override, or None to resolve dynamically via the
        # `model` property below.  Do NOT collapse this into a plain
        # attribute: the property is what lets a long-lived client
        # (daemon, editor framework) see a runtime override set *after*
        # construction.
        self._explicit_model = model
        self.cache_dir = cache_dir
        self.max_calls = max_calls
        self.timeout = timeout
        self.stream_default = stream
        self.api_key = api_key
        # Populated by call()/probe() with a human-readable cause when
        # they return None/False.  Reset at the start of each call so
        # a stale message never leaks into a fresh failure.
        self.last_error: Optional[str] = None
        self.calls_made = 0
        self.calls_cached = 0
        self.calls_refused = 0
        if cache_dir:
            cache_dir.mkdir(parents=True, exist_ok=True)

    @property
    def model(self) -> str:
        """Effective model for this client.

        Explicit (`LLMClient(model="...")` or `client.model = "..."`)
        wins.  Otherwise resolves dynamically so an override set
        *after* construction still takes effect — important for
        long-lived clients that outlive the dropdown click.  See the
        "Model override persistence" section in the module docstring
        for the full priority ladder.
        """
        return self._explicit_model or get_default_model()

    @model.setter
    def model(self, value: Optional[str]) -> None:
        self._explicit_model = value

    def _auth_header(self) -> Optional[str]:
        if not self.api_key:
            return None
        return f"Bearer {self.api_key}"

    def _cache_path(self, prompt: str) -> Optional[Path]:
        if not self.cache_dir:
            return None
        h = hashlib.sha256(
            (self.model + "\n" + prompt).encode()
        ).hexdigest()[:16]
        return self.cache_dir / f"{h}.json"

    def probe(self, probe_timeout: int = DEFAULT_PROBE_TIMEOUT) -> bool:
        """Quick health check; bypasses cache so it reflects current
        reachability.

        Sends `X-Deeppeek-Probe: 1`.  A deeppeek daemon sees the
        header and returns a stub completion without opening a
        browser tab; other backends ignore the header and this
        behaves as the historical cold-start warmup POST.
        """
        self.last_error = None
        body = {
            "model": self.model,
            "messages": [{"role": "user", "content": "hi"}],
            "max_tokens": 1,
            "temperature": 0,
            "chat_template_kwargs": {"enable_thinking": False},
        }
        headers = {
            "Content-Type": "application/json",
            "X-Deeppeek-Probe": "1",
        }
        auth = self._auth_header()
        if auth:
            headers["Authorization"] = auth
        req = urllib.request.Request(
            self.url,
            data=json.dumps(body).encode(),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=probe_timeout) as resp:
                resp.read()
            return True
        except urllib.error.HTTPError as e:
            detail = _http_error_body(e)
            self.last_error = (
                f"HTTP {e.code} {e.reason} from {self.url}"
                + (f": {detail[:300]}" if detail else ""))
            print(f"  [LLM] probe failed: {self.last_error}",
                  file=sys.stderr)
            return False
        except urllib.error.URLError as e:
            self.last_error = _describe_network_error(
                getattr(e, "reason", e), self.url, probe_timeout)
            print(f"  [LLM] probe failed: {self.last_error}",
                  file=sys.stderr)
            return False
        except Exception as e:
            self.last_error = f"{type(e).__name__}: {e}"
            print(f"  [LLM] probe failed: {self.last_error}",
                  file=sys.stderr)
            return False

    def _stream_call(self, req, tag: str):
        """Execute a streaming (SSE) POST; print deltas to stderr live.

        Returns (content, dt) on success, or (None, dt) on failure.
        A failure is either an HTTP-level error already raised by
        urlopen, or an SSE `data: {"error": ...}` frame received from
        the server with no accompanying content chunks.  An *empty*
        successful reply (chunks received but all empty) returns
        ("", dt) — that's a legitimate (if unhelpful) result, not an
        error.

        Wire-format notes:

          · Lines starting with `:` are SSE comments / keepalives and
            are skipped silently (spec: RFC-style comment lines).
          · `data:` with no trailing space and with a single space
            are both accepted.
          · `data: [DONE]` terminates the stream.
          · `data: {"error": {...}}` marks a server-side failure;
            the client keeps reading until [DONE] to drain the
            connection, then reports failure if no content was
            received.
        """
        t0 = time.monotonic()
        chunks: list[str] = []
        started = False
        first_chunk_at: Optional[float] = None
        total_lines = 0
        data_lines = 0
        keepalive_lines = 0
        saw_error: Optional[dict] = None

        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            while True:
                raw = resp.readline()
                if not raw:
                    break
                total_lines += 1
                line = raw.decode("utf-8", "replace").rstrip("\r\n")
                if not line:
                    continue
                if line.startswith(":"):
                    keepalive_lines += 1
                    continue
                if not line.startswith("data:"):
                    continue
                payload = line[len("data:"):].strip()
                if payload == "[DONE]":
                    break
                data_lines += 1
                try:
                    obj = json.loads(payload)
                except json.JSONDecodeError as e:
                    print(
                        f"  [LLM:{tag or '?'}] WARN: bad SSE payload "
                        f"({e}): {payload[:120]!r}",
                        file=sys.stderr,
                    )
                    continue
                # Server-side error frame — remember it, keep draining
                # so the connection closes cleanly.
                err = obj.get("error")
                if err:
                    saw_error = err if isinstance(err, dict) else {
                        "message": str(err)}
                    print(
                        f"  [LLM:{tag or '?'}] SSE error: "
                        f"{saw_error.get('type', '?')}: "
                        f"{saw_error.get('message', saw_error)}",
                        file=sys.stderr,
                    )
                    continue
                choices = obj.get("choices") or []
                if not choices:
                    continue
                delta = choices[0].get("delta") or {}
                piece = delta.get("content")
                if piece is None:
                    msg = choices[0].get("message") or {}
                    piece = msg.get("content")
                if not piece:
                    continue
                if not started:
                    first_chunk_at = time.monotonic()
                    elapsed = first_chunk_at - t0
                    sys.stderr.write(
                        f"\n  [LLM:{tag or '?'}] first chunk after "
                        f"{elapsed:.1f}s > "
                    )
                    started = True
                sys.stderr.write(piece)
                sys.stderr.flush()
                chunks.append(piece)

        if started:
            sys.stderr.write("\n")
            sys.stderr.flush()

        dt = time.monotonic() - t0
        content = "".join(chunks)

        if not content and total_lines > 0 and data_lines == 0:
            print(
                f"  [LLM:{tag or '?'}] WARN: received {total_lines} "
                f"lines, {keepalive_lines} keepalives, 0 data: frames "
                f"— SSE format mismatch? try --no-stream",
                file=sys.stderr,
            )
        if saw_error and not content:
            etype = saw_error.get("type", "error")
            emsg = saw_error.get("message", str(saw_error))
            self.last_error = f"LLM server returned {etype}: {emsg}"
            return None, dt
        return content, dt

    def call(self, prompt: str, max_tokens: int = 512,
             temperature: float = 0.2,
             tag: str = "",
             stream: Optional[bool] = None,
             deeppeek_hints: Optional[dict] = None) -> Optional[str]:
        if stream is None:
            stream = self.stream_default
        # Clear the previous failure cause so a fresh failure never
        # inherits an old message.
        self.last_error = None

        cp = self._cache_path(prompt)
        if cp and cp.exists():
            try:
                data = json.loads(cp.read_text())
                self.calls_cached += 1
                return data.get("content")
            except Exception:
                pass

        if self.max_calls is not None and self.calls_made >= self.max_calls:
            self.calls_refused += 1
            self.last_error = f"max_calls={self.max_calls} reached"
            print(f"  [LLM:{tag or '?'}] refused: {self.last_error}",
                  file=sys.stderr)
            return None

        stream_note = ", streaming" if stream else ""
        print(f"  [LLM:{tag or '?'}] live call {self.calls_made + 1} "
              f"(prompt {len(prompt)} chars{stream_note})",
              file=sys.stderr)

        body = {
            "model": self.model,
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": max_tokens,
            "temperature": temperature,
            "chat_template_kwargs": {"enable_thinking": False},
        }
        if deeppeek_hints:
            body["deeppeek"] = deeppeek_hints
        if stream:
            body["stream"] = True

        headers = {"Content-Type": "application/json"}
        auth = self._auth_header()
        if auth:
            headers["Authorization"] = auth

        req = urllib.request.Request(
            self.url,
            data=json.dumps(body).encode(),
            headers=headers,
            method="POST",
        )
        try:
            t0 = time.monotonic()
            if stream:
                content, dt = self._stream_call(req, tag)
                if content is None:
                    # _stream_call already set self.last_error.
                    return None
            else:
                with urllib.request.urlopen(
                        req, timeout=self.timeout) as resp:
                    data = json.loads(resp.read())
                dt = time.monotonic() - t0
                content = data["choices"][0]["message"]["content"]
            self.calls_made += 1
            print(f"  [LLM:{tag or '?'}] ok ({dt:.1f}s, "
                  f"{len(content)} chars)", file=sys.stderr)
            if cp:
                cp.write_text(json.dumps({"content": content}))
            return content
        except urllib.error.HTTPError as e:
            # HTTP 4xx / 5xx from the server.  HTTPError must be caught
            # before URLError because it is a subclass of it.
            detail = _http_error_body(e)
            self.last_error = (
                f"HTTP {e.code} {e.reason} from {self.url}"
                + (f": {detail[:300]}" if detail else ""))
            print(f"  [LLM:{tag or '?'}] call failed: {self.last_error}",
                  file=sys.stderr)
            return None
        except urllib.error.URLError as e:
            # Connection refused, DNS failure, and timeouts that
            # urlopen wraps during connect land here.
            self.last_error = _describe_network_error(
                getattr(e, "reason", e), self.url, self.timeout)
            print(f"  [LLM:{tag or '?'}] call failed: {self.last_error}",
                  file=sys.stderr)
            return None
        except Exception as e:
            # Mid-stream failures (socket.timeout on readline,
            # ConnectionResetError, …) and anything unexpected.
            self.last_error = f"{type(e).__name__}: {e}"
            print(f"  [LLM:{tag or '?'}] call failed: {self.last_error}",
                  file=sys.stderr)
            return None
