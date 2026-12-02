"""llm_scripts.caption_image — caption an image via caption_server.py,
append to /tmp/captions.txt, and open the result in a running Emacs buffer.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import time
import types
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

NAME = "caption_image"
DESCRIPTION = "Caption an image via caption_server.py, log it, and open in Emacs"
requires_llm = False

_HERE = Path(__file__).resolve().parent
_PROMPT_GUI_PATH = _HERE / "caption_prompt_gui.py"
_BRIDGE_PATH = Path(
    "/home/tekakutli/files/org/dotfiles/input_controller/krita_plugin/"
    "kritomatic/kritomatic_xremap/scripts/caption_bridge.py"
)


class _ShimResponse:
    def __init__(self, status_code: int, text: str, url: str = ""):
        self.status_code = status_code
        self.text = text
        self.url = url

    def json(self):
        return json.loads(self.text)


def _build_requests_shim() -> types.ModuleType:
    """Minimal requests-compatible shim backed by urllib when requests is absent."""
    exc_mod = types.ModuleType("requests.exceptions")

    class RequestException(Exception):
        pass

    class Timeout(RequestException):
        pass

    class ConnectionError(RequestException):
        pass

    exc_mod.RequestException = RequestException
    exc_mod.Timeout = Timeout
    exc_mod.ConnectionError = ConnectionError

    req_mod = types.ModuleType("requests")
    req_mod.exceptions = exc_mod

    def _http_call(method: str, url: str, *, json_payload=None, timeout: float = 30.0) -> _ShimResponse:
        headers = {"Accept": "application/json"}
        data = None
        if json_payload is not None:
            data = json.dumps(json_payload).encode("utf-8")
            headers["Content-Type"] = "application/json"

        http_req = urllib.request.Request(url, data=data, headers=headers, method=method.upper())
        try:
            with urllib.request.urlopen(http_req, timeout=timeout) as resp:
                body = resp.read().decode("utf-8", errors="replace")
                return _ShimResponse(getattr(resp, "status", 200), body, url=url)
        except urllib.error.HTTPError as exc:
            err_body = ""
            try:
                err_body = exc.read().decode("utf-8", errors="replace")
            except Exception:
                pass
            return _ShimResponse(exc.code, err_body or str(exc), url=url)
        except TimeoutError as exc:
            raise Timeout(str(exc)) from exc
        except urllib.error.URLError as exc:
            if isinstance(exc.reason, TimeoutError):
                raise Timeout(str(exc.reason)) from exc
            raise ConnectionError(str(exc.reason or exc)) from exc
        except OSError as exc:
            raise ConnectionError(str(exc)) from exc

    def get(url: str, timeout: float = 30.0, **_) -> _ShimResponse:
        return _http_call("GET", url, timeout=timeout)

    def post(url: str, json=None, timeout: float = 120.0, **_) -> _ShimResponse:
        return _http_call("POST", url, json_payload=json, timeout=timeout)

    req_mod.get = get
    req_mod.post = post
    return req_mod


def _ensure_requests_available() -> None:
    """Ensure `requests` is importable in the current interpreter, with safe fallbacks."""
    if "requests" in sys.modules:
        return
    try:
        import requests  # noqa: F401
        return
    except ModuleNotFoundError:
        pass

    candidate_pythons = ["/usr/bin/python3", shutil.which("python3") or ""]
    for py_bin in dict.fromkeys(p for p in candidate_pythons if p and os.path.isfile(p)):
        try:
            site_dir = subprocess.check_output(
                [
                    py_bin,
                    "-c",
                    "import site, sysconfig; "
                    "paths = list(dict.fromkeys((site.getsitepackages() or []) + "
                    "[sysconfig.get_paths().get('purelib', ''), sysconfig.get_paths().get('platlib', '')])); "
                    "print('\\n'.join(p for p in paths if p))",
                ],
                text=True,
                timeout=3,
                stderr=subprocess.DEVNULL,
            )
            for sp in site_dir.splitlines():
                sp = sp.strip()
                if sp and os.path.isdir(os.path.join(sp, "requests")) and sp not in sys.path:
                    sys.path.append(sp)
            import requests  # noqa: F401
            return
        except Exception:
            continue

    shim = _build_requests_shim()
    sys.modules["requests"] = shim
    sys.modules["requests.exceptions"] = shim.exceptions


def _load_bridge():
    _ensure_requests_available()
    spec = importlib.util.spec_from_file_location("kritomatic_caption_bridge", str(_BRIDGE_PATH))
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load caption_bridge from {_BRIDGE_PATH}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules.setdefault(spec.name, mod)
    spec.loader.exec_module(mod)
    return mod


def _prompt_via_gui(image_label: str) -> tuple[str | None, str | None]:
    """Launch caption_prompt_gui.py and return (prompt_label, question_text)."""
    if not _PROMPT_GUI_PATH.is_file():
        return None, None
    py_bin = "/usr/bin/python3" if os.path.isfile("/usr/bin/python3") else (shutil.which("python3") or sys.executable)
    env = os.environ.copy()
    env.setdefault("DISPLAY", ":0")
    proc = subprocess.run(
        [py_bin, str(_PROMPT_GUI_PATH), image_label],
        capture_output=True,
        text=True,
        timeout=120,
        env=env,
        check=False,
    )
    if proc.returncode != 0:
        return None, None
    lines = [line.strip() for line in (proc.stdout or "").splitlines() if line.strip()]
    if not lines:
        return None, None
    data = json.loads(lines[-1])
    if not data.get("submitted"):
        return None, None
    return data.get("prompt"), (data.get("question") or "").strip() or None


def _resolve_model(server, ctx: dict) -> str:
    default_model = getattr(server, "DEFAULT_MODEL", "qwen3-vl-8b-abliterated")
    ctx_model = (ctx.get("model") or "").strip()
    if not ctx_model:
        return default_model
    if "vl" in ctx_model.lower() or "vision" in ctx_model.lower():
        return ctx_model
    return default_model


def _call_caption_with_429_retry(server, img_path: str, prompt_text: str, model: str, max_retries: int = 3) -> str:
    caption = ""
    for attempt in range(max_retries + 1):
        caption = server.caption_image_via_server(img_path, prompt_text, model=model)
        if not isinstance(caption, str) or "429" not in caption:
            return caption
        if attempt < max_retries:
            time.sleep(2.0 * (attempt + 1))
    return caption


def register_flags(parser):
    parser.add_argument(
        "--caption-prompt",
        default=None,
        metavar="LABEL",
        help="caption_server prompt label (default: caption_server DEFAULT_PROMPT_LABEL)",
    )
    parser.add_argument(
        "--question",
        default=None,
        metavar="TEXT",
        help="question text for Questionary / Interpretation prompts",
    )
    parser.add_argument(
        "--open-emacs",
        action="store_true",
        default=True,
        help="open caption in a running Emacs buffer (default: true)",
    )
    parser.add_argument(
        "--no-open-emacs",
        dest="open_emacs",
        action="store_false",
        help="do not open an Emacs buffer",
    )


def ctx_from_args(args):
    return {
        "caption_prompt": getattr(args, "caption_prompt", None),
        "caption_question": getattr(args, "question", None),
        "open_emacs": bool(getattr(args, "open_emacs", True)),
    }


def _download_to_tmp(url: str, dest_dir: Path, referer: str | None = None) -> Path:
    dest_dir.mkdir(parents=True, exist_ok=True)
    parsed = urllib.parse.urlparse(url)
    ext = Path(parsed.path).suffix.lower()
    if ext not in {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"}:
        ext = ".img"
    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:12]
    out_path = dest_dir / f"deeppeek_img_{digest}{ext}"
    if out_path.exists() and out_path.stat().st_size > 0:
        return out_path

    headers = {
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64; rv:128.0) Gecko/20100101 Firefox/128.0",
        "Accept": "image/avif,image/webp,image/png,image/jpeg,*/*;q=0.8",
    }
    if referer:
        headers["Referer"] = referer

    last_429 = None
    for attempt in range(3):
        req = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp, open(out_path, "wb") as fh:
                fh.write(resp.read())
            return out_path
        except urllib.error.HTTPError as exc:
            if exc.code == 429:
                last_429 = exc
                if attempt < 2:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                raise RuntimeError(
                    f"HTTP 429 rate-limited downloading {url} in Python because no "
                    "browser image bytes reached host.py (check <all_urls> permission on "
                    "temporary extension)"
                ) from exc
            raise

    if last_429 is not None:
        raise last_429
    return out_path


def _resolve_image_path(input_value, ctx: dict) -> Path:
    if ctx.get("image_path"):
        p = Path(os.path.expanduser(str(ctx["image_path"])))
        if p.is_file():
            return p

    if isinstance(input_value, str) and input_value.strip():
        cand = input_value.strip()
        if not cand.startswith(("http://", "https://")):
            p = Path(os.path.expanduser(cand))
            if p.is_file():
                return p

    url = ctx.get("image_url") or (
        input_value.strip()
        if isinstance(input_value, str) and input_value.strip().startswith(("http://", "https://"))
        else None
    )
    if url:
        session_dir = Path(ctx.get("session_dir") or "/tmp")
        return _download_to_tmp(url, session_dir / "images", referer=ctx.get("page_url"))

    raise FileNotFoundError(f"Could not resolve an image file from input: {input_value!r}")


def build_prompt(input_value, ctx: dict) -> str:
    bridge = _load_bridge()
    server = bridge.load_caption_server()

    img_path = _resolve_image_path(input_value, ctx)
    ctx["_resolved_image_path"] = str(img_path)

    label = (ctx.get("caption_prompt") or "").strip() or None
    question = (ctx.get("caption_question") or "").strip() or None

    if label is None:
        gui_label, gui_question = _prompt_via_gui(img_path.name)
        if gui_label:
            label = gui_label
            if gui_question:
                question = gui_question
        else:
            label = getattr(server, "DEFAULT_PROMPT_LABEL", "Descriptive")

    prompt_text = server.get_prompt_text(label, question=question)
    if prompt_text is None:
        raise ValueError(f"Prompt {label!r} requires a question (--question)")

    ctx["_resolved_prompt_label"] = label
    ctx["_resolved_question"] = question
    ctx["_resolved_model"] = _resolve_model(server, ctx)
    return prompt_text


def on_response(response: str, ctx: dict) -> str:
    bridge = _load_bridge()
    server = bridge.load_caption_server()

    img_path = ctx.get("_resolved_image_path")
    if not img_path:
        img_path = str(_resolve_image_path("", ctx))

    label = ctx.get("_resolved_prompt_label") or getattr(
        server, "DEFAULT_PROMPT_LABEL", "Descriptive"
    )
    question = ctx.get("_resolved_question")
    model = ctx.get("_resolved_model") or _resolve_model(server, ctx)
    prompt_text = response or server.get_prompt_text(label, question=question) or ""

    caption = _call_caption_with_429_retry(server, img_path, prompt_text, model=model)
    log_path = getattr(server, "CAPTION_LOG_PATH", bridge.DEFAULT_CAPTION_LOG_PATH)
    server.append_caption_log(
        caption,
        img_path,
        label,
        question=question,
        log_path=log_path,
    )

    if ctx.get("open_emacs", True):
        bridge.open_captions_in_emacs([(img_path, label, caption)])

    return caption
