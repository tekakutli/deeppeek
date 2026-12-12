"""llm_scripts._comfy_common — shared comfy_server bridge, requests shim,
image resolution, and retry helpers for comfy image scripts.
"""
from __future__ import annotations

import base64 as _b64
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

_HERE = Path(__file__).resolve().parent
PROMPT_GUI_PATH = _HERE / "comfy_prompt_gui.py"

# Same hardcoded-scripts-dir convention as _caption_common.BRIDGE_PATH.
SCRIPTS_DIR = Path(
    "/home/tekakutli/files/org/dotfiles/input_controller/krita_plugin/"
    "kritomatic/kritomatic_xremap/scripts"
)
COMFY_BRIDGE_PATH = SCRIPTS_DIR / "comfy_bridge.py"
COMFY_SERVER_PATH = SCRIPTS_DIR / "comfy_server.py"


# ============================================
# REQUESTS SHIM (comfy_server.py imports requests at top level)
# ============================================

class _ShimResponse:
    def __init__(self, status_code: int, text: str, url: str = ""):
        self.status_code = status_code
        self.text = text
        self.url = url

    def json(self):
        return json.loads(self.text)


def _build_requests_shim() -> types.ModuleType:
    """Minimal requests-compatible shim backed by urllib."""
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

    def _http_call(method, url, *, json_payload=None, timeout=30.0):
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

    def get(url, timeout=30.0, **_):
        return _http_call("GET", url, timeout=timeout)

    def post(url, json=None, timeout=120.0, **_):
        return _http_call("POST", url, json_payload=json, timeout=timeout)

    req_mod.get = get
    req_mod.post = post
    return req_mod


def ensure_requests_available() -> None:
    """Ensure `requests` is importable, with safe fallbacks (mirror of caption's)."""
    if "requests" in sys.modules:
        return
    try:
        import requests  # noqa: F401
        return
    except ImportError:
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


# ============================================
# VENV BOOTSTRAP (mirror of nautilus_scripts/comfy.py)
# ============================================
#
# `comfy_workflow_to_api_converter.py` shells out to `comfy`, the
# console script from comfy-cli. That tool lives in the project's
# venv, several directories above SCRIPTS_DIR. The browser-side
# native host runs under the system python with the system PATH, so
# the venv is invisible to the converter's `shutil.which("comfy")`
# fallback. Nautilus does not hit this because nautilus_scripts/comfy.py
# walks up from its own location and prepends the venv's bin/ to PATH
# at import time. We do the same here, anchored on SCRIPTS_DIR (where
# the converter lives) rather than on this file — _comfy_common.py is
# several trees away from the venv.
#
# We do NOT add site-packages to sys.path: this module uses system
# gi / system requests, and letting a venv shadow those would be
# surprising. The venv only needs to provide the `comfy` executable;
# its own deps resolve via its own shebang.

_VENV_DIR_NAMES = (".venv", "venv", "env")
_venv_bootstrapped = False


def _bootstrap_comfy_venv() -> None:
    """Prepend the project venv's bin/ to PATH if a `comfy` executable is found.

    Walks up from SCRIPTS_DIR looking for `.venv` / `venv` / `env`
    directories that contain an executable `comfy`. Idempotent; safe
    no-op if no venv is present.
    """
    global _venv_bootstrapped
    if _venv_bootstrapped:
        return
    _venv_bootstrapped = True

    for parent in (SCRIPTS_DIR, *SCRIPTS_DIR.parents):
        for name in _VENV_DIR_NAMES:
            candidate = parent / name
            bin_dir = candidate / "bin"
            if not bin_dir.is_dir():
                continue
            exe = bin_dir / "comfy"
            if not (exe.is_file() and os.access(str(exe), os.X_OK)):
                continue
            bin_str = str(bin_dir)
            path_parts = os.environ.get("PATH", "").split(os.pathsep)
            if bin_str not in path_parts:
                os.environ["PATH"] = bin_str + os.pathsep + os.environ.get("PATH", "")
            os.environ.setdefault("VIRTUAL_ENV", str(candidate))
            return


# ============================================
# MODULE LOADING
# ============================================

def _ensure_scripts_on_path() -> None:
    scripts_str = str(SCRIPTS_DIR)
    if scripts_str not in sys.path:
        sys.path.insert(0, scripts_str)


def load_comfy_bridge():
    """Load comfy_bridge.py as a module."""
    ensure_requests_available()
    _bootstrap_comfy_venv()
    _ensure_scripts_on_path()
    spec = importlib.util.spec_from_file_location(
        "kritomatic_comfy_bridge", str(COMFY_BRIDGE_PATH)
    )
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load comfy_bridge from {COMFY_BRIDGE_PATH}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules.setdefault(spec.name, mod)
    spec.loader.exec_module(mod)
    return mod


def load_comfy_server():
    """Load comfy_server.py as a module.

    comfy_server.py's own `sys.path.insert(0, Path(__file__).parent)`
    makes its `from comfy_bridge import ...` resolve, provided the
    scripts dir is on sys.path when we exec it.
    """
    ensure_requests_available()
    _bootstrap_comfy_venv()
    _ensure_scripts_on_path()
    spec = importlib.util.spec_from_file_location(
        "kritomatic_comfy_server", str(COMFY_SERVER_PATH)
    )
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load comfy_server from {COMFY_SERVER_PATH}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules.setdefault(spec.name, mod)
    spec.loader.exec_module(mod)
    return mod


# ============================================
# GUI
# ============================================

def prompt_via_gui(image_label: str) -> tuple[str | None, str | None]:
    """Launch comfy_prompt_gui.py and return (workflow_label, text_prompt)."""
    if not PROMPT_GUI_PATH.is_file():
        return None, None
    py_bin = "/usr/bin/python3" if os.path.isfile("/usr/bin/python3") else (shutil.which("python3") or sys.executable)
    env = os.environ.copy()
    env.setdefault("DISPLAY", ":0")
    proc = subprocess.run(
        [py_bin, str(PROMPT_GUI_PATH), image_label],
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
    try:
        data = json.loads(lines[-1])
    except json.JSONDecodeError:
        return None, None
    if not data.get("submitted"):
        return None, None
    return data.get("workflow"), (data.get("text") or "").strip() or None


# ============================================
# IMAGE RESOLUTION
# ============================================

_B64_EXT = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/gif": ".gif",
    "image/webp": ".webp",
    "image/bmp": ".bmp",
}

_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"}


def _materialize_base64_image(b64: str, mime: str, dest_dir: Path) -> Path:
    ext = _B64_EXT.get(mime, ".img")
    data = _b64.b64decode(b64)
    dest_dir.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(data).hexdigest()[:12]
    out = dest_dir / f"comfy_input_{digest}{ext}"
    if not out.exists():
        out.write_bytes(data)
    return out


def download_to_tmp(url: str, dest_dir: Path, referer: str | None = None) -> Path:
    """Download a URL to a temp file. Mirror of _caption_common.download_to_tmp.

    Reuses an existing file with the same URL digest (idempotent across
    runs of the same image URL). Raises on hard failures.
    """
    dest_dir.mkdir(parents=True, exist_ok=True)
    parsed = urllib.parse.urlparse(url)
    ext = Path(parsed.path).suffix.lower()
    if ext not in _IMAGE_EXTS:
        ext = ".img"
    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:12]
    out_path = dest_dir / f"comfy_input_{digest}{ext}"
    if out_path.exists() and out_path.stat().st_size > 0:
        return out_path

    headers = {
        "User-Agent": (
            "Mozilla/5.0 (X11; Linux x86_64; rv:128.0) "
            "Gecko/20100101 Firefox/128.0"
        ),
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
                    f"HTTP 429 rate-limited downloading {url} in Python "
                    f"because the browser's download did not produce a "
                    f"usable file (check <all_urls> permission and "
                    f"browser.downloads availability on the extension)."
                ) from exc
            raise

    if last_429 is not None:
        raise last_429
    return out_path


def resolve_input_image(input_value, ctx: dict) -> Path | None:
    """Locate the input image on disk.

    Priority:
      1. ctx["downloadPath"] — extension's browser-downloaded file
         (set when the native host propagates it verbatim)
      2. ctx["image_path"]   — common context field; the host maps
         extension payloads onto this when a generic builder is used
      3. ctx["imageBase64"]  — browser-side base64 fallback bytes
      4. input_value as a local file path (CLI / editor usage)
      5. ctx["image_url"]    — download to temp (this is what the
         caption pipeline does; we mirror it)
      6. input_value-as-URL  — same as (5), for callers that pass the
         URL as the text argument

    Returns None only when every route fails. The caller raises a
    FileNotFoundError with the ctx keys in the message.
    """
    # 1. Extension's explicit download path.
    dl = ctx.get("downloadPath")
    if dl:
        p = Path(os.path.expanduser(str(dl)))
        if p.is_file():
            return p

    # 2. Common context field — host may have put the file here.
    ip = ctx.get("image_path")
    if ip:
        p = Path(os.path.expanduser(str(ip)))
        if p.is_file():
            return p

    # 3. Browser-side fallback bytes.
    b64 = ctx.get("imageBase64")
    if b64:
        dest_dir = Path(ctx.get("session_dir") or "/tmp") / "comfy_input"
        try:
            return _materialize_base64_image(
                b64, ctx.get("imageMime", ""), dest_dir
            )
        except Exception:
            pass

    # 4. input_value as a local file path.
    if isinstance(input_value, str) and input_value.strip():
        cand = input_value.strip()
        if not cand.startswith(("http://", "https://")):
            p = Path(os.path.expanduser(cand))
            if p.is_file():
                return p

    # 5./6. URL fallback — ctx["image_url"] first, then input_value if
    # it looks like a URL.
    url = ctx.get("image_url") or (
        input_value.strip()
        if isinstance(input_value, str)
        and input_value.strip().startswith(("http://", "https://"))
        else None
    )
    if url:
        session_dir = Path(ctx.get("session_dir") or "/tmp")
        try:
            return download_to_tmp(
                url,
                session_dir / "comfy_input",
                referer=ctx.get("page_url"),
            )
        except Exception:
            return None

    return None


# ============================================
# CLI FLAGS
# ============================================

def register_comfy_flags(parser) -> None:
    parser.add_argument(
        "--comfy-workflow",
        default=None,
        metavar="LABEL",
        help="comfy_server workflow label (opens GUI if not given)",
    )
    parser.add_argument(
        "--comfy-text",
        default=None,
        metavar="TEXT",
        help="text prompt for workflows that require it",
    )
    parser.add_argument(
        "--comfy-url",
        default=None,
        metavar="URL",
        help="ComfyUI base URL (default: comfy_server.COMFYUI_URL)",
    )
    parser.add_argument(
        "--open-emacs",
        action="store_true",
        default=True,
        help="open result in a running Emacs buffer (default: true)",
    )
    parser.add_argument(
        "--no-open-emacs",
        dest="open_emacs",
        action="store_false",
        help="do not open an Emacs buffer",
    )


def ctx_from_comfy_args(args) -> dict:
    return {
        "comfy_workflow": getattr(args, "comfy_workflow", None),
        "comfy_text": getattr(args, "comfy_text", None),
        "comfy_url": getattr(args, "comfy_url", None),
        "open_emacs": bool(getattr(args, "open_emacs", True)),
    }


# ============================================
# EXECUTION
# ============================================

def run_comfy_on_response(response: str, ctx: dict) -> str:
    """Run the comfy workflow on the resolved image and return the output path."""
    server = load_comfy_server()
    bridge = load_comfy_bridge()

    img_path = ctx.get("_resolved_image_path")
    if not img_path:
        raise FileNotFoundError(
            f"Could not resolve input image from ctx (keys: {list(ctx.keys())})"
        )

    workflow = ctx.get("_resolved_workflow")
    if not workflow:
        raise ValueError("No workflow selected (ctx[_resolved_workflow] empty)")

    text_prompt = ctx.get("_resolved_text_prompt")
    comfy_url = (
        ctx.get("_resolved_comfy_url")
        or getattr(server, "COMFYUI_URL", "http://127.0.0.1:8188")
    )
    log_path = getattr(server, "RESULT_LOG_PATH", bridge.DEFAULT_COMFY_LOG_PATH)

    try:
        output_info = server.run_workflow_for_image(
            str(img_path), workflow,
            text_prompt=text_prompt,
            comfy_url=comfy_url,
        )
    except Exception as e:
        output_info = f"{bridge.ERROR_SENTINEL} {e}"

    try:
        server.append_result_log(
            output_info, str(img_path), workflow,
            text_prompt=text_prompt, log_path=log_path,
        )
    except Exception:
        # Logging is best-effort; never fail the pipeline over it.
        pass

    if ctx.get("open_emacs", True):
        try:
            bridge.open_results_in_emacs([(str(img_path), workflow, output_info)])
        except Exception:
            pass

    return output_info
