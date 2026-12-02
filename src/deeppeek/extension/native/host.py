"""Native messaging host for the DSX browser extension."""
from __future__ import annotations

import base64
import hashlib
import inspect
import json
import os
import struct
import sys
import traceback
from pathlib import Path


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


def _mime_to_ext(mime_type: str | None) -> str:
    mapping = {
        "image/jpeg": ".jpg",
        "image/png": ".png",
        "image/gif": ".gif",
        "image/webp": ".webp",
        "image/bmp": ".bmp",
    }
    if not mime_type:
        return ".img"
    return mapping.get(mime_type.split(";")[0].strip().lower(), ".img")


def _materialize_image_path(req: dict) -> str | None:
    existing = req.get("imagePath") or req.get("image_path")
    if existing:
        p = Path(os.path.expanduser(str(existing)))
        if p.is_file():
            return str(p)

    b64 = req.get("imageBase64") or req.get("image_base64")
    if not b64:
        return None

    if "," in b64 and b64.lstrip().startswith("data:"):
        b64 = b64.split(",", 1)[1]

    raw = base64.b64decode(b64)
    if not raw:
        return None

    img_dir = Path("/tmp/deeppeek_native_images")
    img_dir.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(raw).hexdigest()[:12]
    ext = _mime_to_ext(req.get("imageMime") or req.get("image_mime"))
    out_path = img_dir / f"native_{digest}{ext}"
    out_path.write_bytes(raw)
    return str(out_path)


def _build_ctx(llm_scripts, script_name, client, request=None):
    req = request or {}
    image_path = _materialize_image_path(req)
    wants = {
        "script": script_name,
        "model": client.model,
        "session_dir": Path("/tmp"),
        "stage_index": 0,
        "stage_total": 1,
        "is_first": True,
        "is_last": True,
        "input_kind": "image" if req.get("imageUrl") or image_path else "selection",
        "image_url": req.get("imageUrl"),
        "page_url": req.get("pageUrl"),
        "image_path": image_path,
        "caption_prompt": req.get("captionPrompt"),
        "caption_question": req.get("captionQuestion"),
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


def _build_client(request):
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

    timeout_ms = cfg.get("timeoutMs")
    if timeout_ms:
        kwargs["timeout"] = float(timeout_ms) / 1000.0

    return LLMClient(**kwargs)


def _handle(request):
    req = request or {}
    action = req.get("action")

    if action == "__ping__":
        return {"success": True, "pong": True}

    text = req.get("text") or req.get("imageUrl") or req.get("imagePath") or ""
    if not action:
        return {"success": False, "reason": "missing 'action'"}
    if not text:
        return {"success": False, "reason": "empty selection"}

    try:
        from deeppeek import llm_scripts
        from deeppeek.llm import DEFAULT_LLM_MODEL, DEFAULT_LLM_TIMEOUT  # noqa: F401
    except ImportError as e:
        return {"success": False,
                "reason": f"deeppeek not importable by this Python: {e}"}

    if not llm_scripts.is_script(action):
        return {"success": False,
                "reason": f"unknown llm_script {action!r}"}

    try:
        mod = llm_scripts.load_script(action)
    except Exception as e:
        return {"success": False,
                "reason": f"load_script({action!r}) threw: {e}"}

    try:
        client = _build_client(req)
    except Exception as e:
        return {"success": False,
                "reason": f"LLMClient init threw: {e}",
                "traceback": traceback.format_exc()}

    ctx = _build_ctx(llm_scripts, action, client, req)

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
                max_tokens=2048,
                temperature=0.2,
                tag=f"native:{action}",
            )
            if reply is None:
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
