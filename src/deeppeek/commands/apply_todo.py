"""`deeppeek apply_todo` — ensure llama-swap + deeppeek daemon are up,
then run the `apply_todo` editor pipeline end-to-end.

Equivalent to:

    llama-swap -config <CFG> --listen :6006 &
    deeppeek daemon &
    deeppeek editor --script apply_todo --dump \\
        --todo <TODO> --file <PROJECT> \\
        --model deeppeek_model --container depradev

...but with detection: if either daemon is already running, it is
reused.  Anything we start is stopped again when the editor finishes;
anything that was already running before this invocation is left
untouched.
"""
from __future__ import annotations

import argparse
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path


DEFAULT_LLAMA_SWAP_CONFIG = Path(
    "/home/tekakutli/files/org/dotfiles/llama-swap/config.yaml")
DEFAULT_LLAMA_SWAP_PORT    = 6006
DEFAULT_DEEPPEEK_PORT      = 8766
DEFAULT_DEEPPEEK_EXT_PORT  = 8767
DEFAULT_MODEL              = "deeppeek_model"
DEFAULT_CONTAINER          = "depradev"
DEFAULT_STARTUP_TIMEOUT    = 60.0


# ---- argparse ---------------------------------------------------------

def register(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser(
        "apply_todo",
        help="Ensure llama-swap + deeppeek daemon are running, then "
             "run `deeppeek editor --script apply_todo`",
        description=(
            "Wrapper that makes sure both daemons (llama-swap on "
            "--llama-swap-port, deeppeek daemon on --deeppeek-port) "
            "are running before invoking the apply_todo pipeline.  "
            "Already-running daemons are reused and left untouched.  "
            "Missing ones are started in a detached session, waited "
            "for, and stopped again when the editor exits."
        ),
    )
    p.add_argument("todo", type=Path, metavar="TODO_FILE",
                   help="path to the todo file (passed as --todo to "
                        "the apply_todo script)")
    p.add_argument("file", type=Path, metavar="PROJECT_FILE",
                   help="path to the project dump file (passed as "
                        "--file)")
    p.add_argument("--model", default=DEFAULT_MODEL,
                   help=f"LLM model name (default: {DEFAULT_MODEL})")
    p.add_argument("--container", default=DEFAULT_CONTAINER,
                   help=f"Firefox container for the tab (default: "
                        f"{DEFAULT_CONTAINER!r}); pass '' to disable")
    p.add_argument("--dump", action="store_true", default=True,
                   help="pass --dump to the apply_todo script "
                        "(default: on)")
    p.add_argument("--no-dump", dest="dump", action="store_false",
                   help="omit --dump")
    p.add_argument("--llm-url", default=None,
                   help="override the LLM URL (default: editor's own "
                        "default, which points at llama-swap)")
    p.add_argument("--llama-swap-bin", default=None,
                   help="path to llama-swap binary (default: search PATH)")
    p.add_argument("--llama-swap-config", type=Path,
                   default=DEFAULT_LLAMA_SWAP_CONFIG,
                   help=f"llama-swap config (default: "
                        f"{DEFAULT_LLAMA_SWAP_CONFIG})")
    p.add_argument("--llama-swap-port", type=int,
                   default=DEFAULT_LLAMA_SWAP_PORT,
                   help=f"llama-swap listen port (default: "
                        f"{DEFAULT_LLAMA_SWAP_PORT})")
    p.add_argument("--deeppeek-port", type=int,
                   default=DEFAULT_DEEPPEEK_PORT,
                   help=f"deeppeek daemon OpenAI port (default: "
                        f"{DEFAULT_DEEPPEEK_PORT})")
    p.add_argument("--deeppeek-ext-port", type=int,
                   default=DEFAULT_DEEPPEEK_EXT_PORT,
                   help=f"deeppeek daemon extension SSE port (default: "
                        f"{DEFAULT_DEEPPEEK_EXT_PORT})")
    p.add_argument("--startup-timeout", type=float,
                   default=DEFAULT_STARTUP_TIMEOUT, metavar="SECONDS",
                   help=f"per-daemon startup wait (default: "
                        f"{DEFAULT_STARTUP_TIMEOUT:.0f}s)")
    p.add_argument("--no-start", action="store_true",
                   help="only check; do not spawn a missing daemon "
                        "(fail with a clear error instead)")
    p.set_defaults(func=run)


# ---- probes -----------------------------------------------------------

def _port_open(host: str, port: int, timeout: float = 0.5) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _http_ok(url: str, timeout: float = 2.0) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=timeout):
            return True
    except (urllib.error.URLError, ConnectionRefusedError,
            ConnectionResetError, OSError):
        return False


def _wait_until(cond, timeout: float, interval: float = 0.5) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond():
            return True
        time.sleep(interval)
    return False


# ---- daemon ensureers -------------------------------------------------

def _ensure_llama_swap(args, timeout: float):
    port = args.llama_swap_port
    url  = f"http://127.0.0.1:{port}/v1/models"

    if _http_ok(url):
        print(f"[apply_todo] llama-swap already up on :{port}",
              file=sys.stderr)
        return None

    if _port_open("127.0.0.1", port):
        # Bound but not serving — probably still starting.  Wait
        # rather than try to double-bind.
        print(f"[apply_todo] port :{port} bound but /v1/models not "
              f"responding yet; waiting up to {timeout:.0f}s...",
              file=sys.stderr)
        if _wait_until(lambda: _http_ok(url), timeout):
            print(f"[apply_todo] llama-swap became ready on :{port}",
                  file=sys.stderr)
            return None
        raise RuntimeError(
            f"something is bound on :{port} but did not expose "
            f"/v1/models within {timeout:.0f}s")

    binary = args.llama_swap_bin or shutil.which("llama-swap")
    if not binary:
        raise RuntimeError(
            "llama-swap binary not found in PATH; install it or pass "
            "--llama-swap-bin /path/to/llama-swap")
    if not args.llama_swap_config.exists():
        raise RuntimeError(
            f"llama-swap config not found: {args.llama_swap_config}")
    if args.no_start:
        raise RuntimeError(
            "llama-swap is not running and --no-start was given")

    cmd = [binary, "-config", str(args.llama_swap_config),
           "--listen", f":{port}"]
    print(f"[apply_todo] starting: {' '.join(cmd)}", file=sys.stderr)
    proc = subprocess.Popen(
        cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        start_new_session=True)

    if not _wait_until(lambda: _http_ok(url), timeout):
        _quiet_term(proc)
        raise RuntimeError(
            f"llama-swap did not become ready on :{port} within "
            f"{timeout:.0f}s (check {args.llama_swap_config})")
    print(f"[apply_todo] llama-swap ready (pid {proc.pid})",
          file=sys.stderr)
    return proc


def _ensure_deeppeek_daemon(args, timeout: float):
    port, ext_port = args.deeppeek_port, args.deeppeek_ext_port
    url = f"http://127.0.0.1:{port}/v1/models"

    if _http_ok(url):
        print(f"[apply_todo] deeppeek daemon already up on :{port}",
              file=sys.stderr)
        return None

    # Either port bound ⇒ a daemon process exists.  It may still be
    # blocked in `wait_for_extension()` before it starts serving HTTP.
    if _port_open("127.0.0.1", port) or _port_open("127.0.0.1", ext_port):
        print(f"[apply_todo] daemon process detected (port {port} or "
              f"ext {ext_port} bound); waiting for OpenAI endpoint "
              f"up to {timeout:.0f}s...",
              file=sys.stderr)
        if _wait_until(lambda: _http_ok(url), timeout):
            print(f"[apply_todo] deeppeek daemon became ready on "
                  f":{port}", file=sys.stderr)
            return None
        raise RuntimeError(
            f"daemon process is bound but /v1/models on :{port} never "
            f"responded — is the deeppeek browser extension connected "
            f"and a chat.deepseek.com tab open?")

    if args.no_start:
        raise RuntimeError(
            "deeppeek daemon is not running and --no-start was given "
            "(start it with `deeppeek daemon`)")

    deeppeek_bin = shutil.which("deeppeek")
    if deeppeek_bin:
        cmd = [deeppeek_bin, "daemon",
               "--port", str(port), "--extension-port", str(ext_port)]
    else:
        cmd = [sys.executable, "-m", "deeppeek", "daemon",
               "--port", str(port), "--extension-port", str(ext_port)]
    print(f"[apply_todo] starting: {' '.join(cmd)}", file=sys.stderr)
    proc = subprocess.Popen(
        cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        start_new_session=True)

    if not _wait_until(lambda: _http_ok(url), timeout):
        _quiet_term(proc)
        raise RuntimeError(
            f"deeppeek daemon did not become ready on :{port} within "
            f"{timeout:.0f}s — is Zen open with the deeppeek "
            f"extension and a chat.deepseek.com tab?")
    print(f"[apply_todo] deeppeek daemon ready (pid {proc.pid})",
          file=sys.stderr)
    return proc


def _quiet_term(proc: subprocess.Popen, grace: float = 5.0) -> None:
    if proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=grace)
    except subprocess.TimeoutExpired:
        proc.kill()


def _cleanup(started: list[tuple[str, subprocess.Popen | None]]) -> None:
    for label, proc in started:
        if proc is None or proc.poll() is not None:
            continue
        print(f"[apply_todo] stopping {label} (pid {proc.pid})",
              file=sys.stderr)
        _quiet_term(proc)


# ---- main -------------------------------------------------------------

def run(args) -> int:
    if not args.todo.exists():
        print(f"error: todo file not found: {args.todo}",
              file=sys.stderr)
        return 1
    if not args.file.exists():
        print(f"error: project file not found: {args.file}",
              file=sys.stderr)
        return 1

    started: list[tuple[str, subprocess.Popen | None]] = []
    try:
        llama_proc  = _ensure_llama_swap(args, args.startup_timeout)
        started.append(("llama-swap", llama_proc))

        daemon_proc = _ensure_deeppeek_daemon(args, args.startup_timeout)
        started.append(("deeppeek daemon", daemon_proc))
    except RuntimeError as e:
        print(f"error: {e}", file=sys.stderr)
        # Tear down anything we managed to start before the failure,
        # so a partially-up stack doesn't linger.
        _cleanup(started)
        return 1

    # Build the editor invocation.
    if shutil.which("deeppeek"):
        editor_cmd = ["deeppeek", "editor"]
    else:
        editor_cmd = [sys.executable, "-m", "deeppeek", "editor"]
    editor_cmd += [
        "--script", "apply_todo",
        "--todo", str(args.todo),
        "--file", str(args.file),
        "--model", args.model,
    ]
    if args.llm_url:
        editor_cmd += ["--url", args.llm_url]
    if args.container:
        editor_cmd += ["--container", args.container]
    if args.dump:
        editor_cmd.append("--dump")

    print(f"[apply_todo] exec: {' '.join(editor_cmd)}", file=sys.stderr)
    try:
        return subprocess.call(editor_cmd)
    except KeyboardInterrupt:
        print("\n[apply_todo] interrupted", file=sys.stderr)
        return 130
    finally:
        # Always stop whatever we started.  Daemons that were already
        # running before this invocation are not in `started` and are
        # therefore left untouched.
        _cleanup(started)
