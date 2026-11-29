"""Native messaging host for the DSX browser extension.

Speaks Firefox's native-messaging protocol (4-byte LE length prefix,
then UTF-8 JSON) on stdin/stdout, one request per process launch
(Firefox's `browser.runtime.sendNativeMessage` spawns a fresh host
per call — no persistent connection).

Request shape:

    {"action": "<llm_script_name>", "text": "<selection>",
     "llm": {"url": ..., "model": ..., "apiKey": ..., "timeoutMs": ...}}

    plus the reserved ping request
    {"action": "__ping__"}

The `llm` field is optional.  Any missing/empty key falls back to
the module defaults from llm/client.py, so an extension with an
unconfigured options page behaves exactly like `deeppeek editor
--script <name> --file <tmp>` with no flags.  When the options page
*is* configured, those values override the defaults per call — the
same endpoint, model, and timeout the user sees in the options UI.

Response shape:

    {"success": true,
     "reply":  "<raw LLM output>",
     "output": "<on_response result, or reply if none>",
     "script": "<name>"}

    {"success": false, "reason": "<human-readable>", ...}

    On LLM-call failure, `reason` is taken verbatim from
    `LLMClient.last_error`, so the extension toast explains the
    actual cause (connection refused, timeout, HTTP 4xx/5xx, SSE
    error frame) instead of the old catch-all "LLM returned None
    (see native host stderr)" — which was useless because native-
    host stderr is invisible to the extension user.

The pipeline run here is identical to `deeppeek editor --script
<name> --file <tmp>`:

    build_prompt(text, ctx)
        → LLMClient.call(prompt, max_tokens=2048, temperature=0.2)
        → on_response(reply, ctx)

The max_tokens/temperature literals below mirror editor.py's
argparse defaults.  If you change one, change the other.

Caveat: `ctx_from_args` is NOT called here, because there are no
CLI args to derive a ctx from.  Scripts that rely on flags
installed by `register_flags`/`ctx_from_args` (e.g. complete_paths's
--paths_absolute) currently only work via `deeppeek editor`, not
the right-click menu.  Add per-action argument plumbing here if
that becomes a problem.
"""
from __future__ import annotations

import inspect
import json
import struct
import sys
import traceback
from pathlib import Path


# ---- protocol ----------------------------------------------------

def _read_message():
    raw = sys.stdin.buffer.read(4)
    if len(raw) < 4:
        return None
    (length,) = struct.unpack("<I", raw)
    payload = sys.stdin.buffer.read(length)
    if len(payload) < length:
        return None
    return json.loads(payload.decode("utf-8"))


def _write_message(obj):
    payload = json.dumps(obj, default=str).encode("utf-8")
    sys.stdout.buffer.write(struct.pack("<I", len(payload)))
    sys.stdout.buffer.write(payload)
    sys.stdout.buffer.flush()


# ---- ctx construction --------------------------------------------

def _build_ctx(llm_scripts, script_name, client):
    """Build a ctx dict the same way editor.py does for a one-shot
    run.  If llm_scripts.build_ctx isn't importable or its signature
    drifts, fall back to a plain dict that covers the current
    llm_scripts.
    """
    wants = {
        "script": script_name,
        "model": client.model,
        "session_dir": Path("/tmp"),
        "stage_index": 0,
        "stage_total": 1,
        "is_first": True,
        "is_last": True,
        "input_kind": "selection",
        "_llm_client": client,
    }
    try:
        sig = inspect.signature(llm_scripts.build_ctx)
        kwargs = {}
        accepts_kwargs = any(
            p.kind == inspect.Parameter.VAR_KEYWORD
            for p in sig.parameters.values())
        for k, v in wants.items():
            if accepts_kwargs or k in sig.parameters:
                kwargs[k] = v
        return llm_scripts.build_ctx(**kwargs)
    except Exception:
        return dict(wants)


# ---- LLM client from per-request config --------------------------

def _build_client(request):
    """Build an LLMClient from the extension's per-request config.

    The extension reads llmUrl / llmModel / llmApiKey / llmTimeoutMs
    from browser.storage.local and passes them in `request.llm`.  Any
    missing or empty key falls back to the module defaults, so an
    unconfigured extension behaves exactly like a bare
    `deeppeek editor --script …`.
    """
    from deeppeek.llm import LLMClient

    cfg = (request or {}).get("llm") or {}

    kwargs = {}

    url = (cfg.get("url") or "").strip()
    if url:
        kwargs["url"] = url

    model = (cfg.get("model") or "").strip()
    if model:
        kwargs["model"] = model

    api_key = cfg.get("apiKey") or ""
    if api_key:
        kwargs["api_key"] = api_key

    # The extension stores the timeout in ms; LLMClient expects
    # seconds.  Omitted → module default (None = wait indefinitely).
    timeout_ms = cfg.get("timeoutMs")
    if timeout_ms:
        kwargs["timeout"] = float(timeout_ms) / 1000.0

    return LLMClient(**kwargs)


# ---- request handling --------------------------------------------

def _handle(request):
    action = (request or {}).get("action")

    if action == "__ping__":
        return {"success": True, "pong": True}

    text = (request or {}).get("text") or ""
    if not action:
        return {"success": False, "reason": "missing 'action'"}
    if not text:
        return {"success": False, "reason": "empty selection"}

    try:
        from deeppeek import llm_scripts
        from deeppeek.llm import DEFAULT_LLM_MODEL, DEFAULT_LLM_TIMEOUT
    except ImportError as e:
        return {"success": False,
                "reason": f"deeppeek not importable by this Python: {e}"}
    # (DEFAULT_LLM_MODEL / DEFAULT_LLM_TIMEOUT are imported for
    # documentation parity with editor.py; _build_client uses
    # LLMClient's own defaults when the request carries nothing.)

    if not llm_scripts.is_script(action):
        return {"success": False,
                "reason": f"unknown llm_script {action!r}"}

    try:
        mod = llm_scripts.load_script(action)
    except Exception as e:
        return {"success": False,
                "reason": f"load_script({action!r}) threw: {e}"}

    try:
        client = _build_client(request)
    except Exception as e:
        return {"success": False,
                "reason": f"LLMClient init threw: {e}",
                "traceback": traceback.format_exc()}

    ctx = _build_ctx(llm_scripts, action, client)

    try:
        prompt = mod.build_prompt(text, ctx)
    except Exception as e:
        return {"success": False,
                "reason": f"build_prompt threw: {e}",
                "traceback": traceback.format_exc()}

    try:
        if getattr(mod, "requires_llm", True):
            reply = client.call(
                prompt,
                max_tokens=2048,           # matches editor.py default
                temperature=0.2,           # matches editor.py default
                tag=f"native:{action}",
            )
            if reply is None:
                # client.call() stores a human-readable cause on
                # last_error whenever it returns None — connection
                # refused, timeout, HTTP error, SSE error frame, etc.
                # Surface it verbatim so the extension toast actually
                # explains what went wrong.
                reason = (client.last_error
                          or f"LLM returned no reply from {client.url}")
                return {"success": False,
                        "reason": reason,
                        "url": client.url}
        else:
            reply = ""
    except Exception as e:
        return {"success": False,
                "reason": f"LLM call threw: {e}",
                "traceback": traceback.format_exc()}

    output = reply
    on_response = getattr(mod, "on_response", None)
    if callable(on_response):
        try:
            result = on_response(reply, ctx)
            if result is not None:
                output = result
        except Exception as e:
            return {"success": False,
                    "reason": f"{action}.on_response threw: {e}",
                    "reply": reply,
                    "traceback": traceback.format_exc()}

    if not isinstance(output, str):
        try:
            output = json.dumps(output, default=str)
        except Exception:
            output = str(output)

    return {"success": True,
            "script": action,
            "reply": reply,
            "output": output}


# ---- main loop ---------------------------------------------------

def main():
    while True:
        try:
            msg = _read_message()
        except Exception:
            return
        if msg is None:
            return
        try:
            resp = _handle(msg)
        except Exception as e:
            resp = {"success": False,
                    "reason": f"host uncaught: {e}",
                    "traceback": traceback.format_exc()}
        try:
            _write_message(resp)
        except Exception:
            return


if __name__ == "__main__":
    main()