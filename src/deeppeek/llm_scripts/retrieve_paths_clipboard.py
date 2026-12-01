"""llm_scripts.retrieve_paths_clipboard — like `retrieve_paths`,
but also persists the LLM reply.

Two sinks, selected by the module-level `USE_PASTEBIN_FILE` flag at
the top of this file:

  · USE_PASTEBIN_FILE = True  (default)
        Append the reply to /tmp/pastebin.txt, prefixed with a
        `[HH:MM]` timestamp, one blank line between entries.  The
        file is opened in append mode so previous entries survive
        across runs.  This is a running log you can `tail -f` or
        open in an editor while right-clicking through a document.

  · USE_PASTEBIN_FILE = False (legacy)
        Copy the reply verbatim to the system clipboard, using the
        same backends as before.

Flip the flag and restart the extension's native host (i.e. reload
the extension in about:debugging) to switch.  No CLI flags, no
environment variables — the flag is a deliberate, source-level
choice so the behaviour a given build has is visible by reading the
file.

Same prompt envelope + sentinels as `retrieve_paths`.

Clipboard backends are chosen by session type, not by hard-coded
order:

    Wayland   wl-copy   sudo pacman -S wl-clipboard
    X11       xclip    sudo pacman -S xclip
              xsel     sudo pacman -S xsel

`wl-copy` daemonizes by default: the foreground process writes the
data, forks a child that owns the Wayland selection, and exits 0 in
a few milliseconds.  Exit 0 is SUCCESS.  We therefore must NOT run
it through `subprocess.run(timeout=5)` — the forked daemon inherits
the stderr pipe and `run()` blocks on EOF even though the parent
already exited.  Instead we launch it with `Popen`, write stdin,
close it, and briefly `wait()` for the foreground process to exit.

`xclip`/`xsel` are expected to exit on their own after claiming
the selection, so they still go through `subprocess.run` with a
short timeout.

If no sink works the turn still succeeds: we log a warning to
stderr and return the original reply, because raising inside
`on_response` would abort the whole editor stage.
"""
NAME = "retrieve_paths_clipboard"
DESCRIPTION = "List file paths + a comma-free one-liner command, appended to /tmp/pastebin.txt"

import os
import shutil
import subprocess
import sys
from datetime import datetime


# ---- sink selection ----------------------------------------------
#
# Flip this to False to revert to clipboard-only behaviour.  The flag
# is intentionally a source-level constant (not a CLI arg or env var)
# so the behaviour of a given build is visible by reading the file.
USE_PASTEBIN_FILE = True
PASTEBIN_PATH = "/tmp/pastebin.txt"


# ---- identical to retrieve_paths ---------------------------------

_INSTRUCTION = (
    "give me all the paths of files mentioned in this text, "
    "give me a oneliner for a command, no commas only whitespaces:"
)

_OPEN = "<<<BEGIN_TEXT>>>"
_CLOSE = "<<<END_TEXT>>>"


def build_prompt(input_text, ctx):
    return (
        f"{_INSTRUCTION}\n"
        f"\n"
        f"{_OPEN}\n"
        f"{input_text}\n"
        f"{_CLOSE}\n"
    )


# ---- pastebin sink ----------------------------------------------

def _append_to_pastebin(text):
    """Append `text` to PASTEBIN_PATH, prefixed with an [HH:MM]
    timestamp, with a blank line separating entries.  Returns
    (path, error).  path is None on failure."""
    stamp = datetime.now().strftime("%H:%M")
    entry = f"[{stamp}]\n{text}\n\n"
    try:
        with open(PASTEBIN_PATH, "a", encoding="utf-8") as f:
            f.write(entry)
        return PASTEBIN_PATH, None
    except OSError as e:
        return None, f"cannot append to {PASTEBIN_PATH}: {e}"


# ---- clipboard plumbing ------------------------------------------

def _has_wayland():
    return bool(os.environ.get("WAYLAND_DISPLAY"))


def _has_x11():
    return bool(os.environ.get("DISPLAY"))


def _copy_wayland(text):
    """Start wl-copy, feed it text, close stdin, detach.  Never wait
    on the forked daemon — only on the foreground parent."""
    wl_copy = shutil.which("wl-copy")
    if wl_copy is None:
        return None, "wl-copy not found"
    try:
        proc = subprocess.Popen(
            [wl_copy],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,   # detach from our process group
        )
        proc.stdin.write(text.encode("utf-8"))
        proc.stdin.close()
    except Exception as e:
        return None, f"wl-copy failed to start: {e}"
    # wl-copy daemonizes: the foreground process writes the data, forks
    # a child that owns the Wayland selection, and exits 0 in a few
    # milliseconds.  Exit 0 is SUCCESS.  A non-zero exit is the only
    # failure signal.  If it does NOT exit within the grace window,
    # that means --foreground mode (or a non-daemonizing build); the
    # data is already written and the selection is owned, so that is
    # also success.
    try:
        proc.wait(timeout=2.0)
    except subprocess.TimeoutExpired:
        return "wl-copy", None
    if proc.returncode == 0:
        return "wl-copy", None
    return None, f"wl-copy exited with code {proc.returncode}"


def _copy_x11(text):
    """xclip/xsel are expected to exit after claiming the selection."""
    payload = text.encode("utf-8")
    for name, argv in (
        ("xclip", ["xclip", "-selection", "clipboard"]),
        ("xsel",  ["xsel", "--clipboard", "--input"]),
    ):
        exe = shutil.which(argv[0])
        if exe is None:
            continue
        try:
            proc = subprocess.run(
                [exe, *argv[1:]],
                input=payload,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                timeout=5,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as e:
            print(f"  [retrieve_paths_clipboard] {name} raised: {e}",
                  file=sys.stderr)
            continue
        if proc.returncode == 0:
            return name, None
        err = proc.stderr.decode("utf-8", "replace").strip()
        print(f"  [retrieve_paths_clipboard] {name} exit "
              f"{proc.returncode}: {err}", file=sys.stderr)
    return None, "xclip/xsel not found or failed"


def _copy_to_clipboard(text):
    """Return (tool, error).  tool is None on failure."""
    if _has_wayland():
        tool, err = _copy_wayland(text)
        if tool:
            return tool, None
        print(f"  [retrieve_paths_clipboard] Wayland copy failed: "
              f"{err}", file=sys.stderr)
    if _has_x11():
        tool, err = _copy_x11(text)
        if tool:
            return tool, None
        print(f"  [retrieve_paths_clipboard] X11 copy failed: "
              f"{err}", file=sys.stderr)
    # Last-resort: try everything if neither session var was set.
    if not _has_wayland() and not _has_x11():
        tool, err = _copy_wayland(text)
        if tool:
            return tool, None
        tool, err = _copy_x11(text)
        if tool:
            return tool, None
    return None, ("no working clipboard tool found — on Wayland install "
                  "wl-clipboard, on X11 install xclip or xsel")


# ---- on_response --------------------------------------------------

def on_response(response, ctx):
    if not response:
        return response

    if USE_PASTEBIN_FILE:
        path, err = _append_to_pastebin(response)
        if path:
            print(f"  [retrieve_paths_clipboard] appended "
                  f"{len(response):,} chars to {path}",
                  file=sys.stderr)
        else:
            print(f"  [retrieve_paths_clipboard] pastebin append "
                  f"failed: {err}", file=sys.stderr)
    else:
        tool, err = _copy_to_clipboard(response)
        if tool:
            print(f"  [retrieve_paths_clipboard] copied "
                  f"{len(response):,} chars to clipboard via {tool}",
                  file=sys.stderr)
        else:
            print(f"  [retrieve_paths_clipboard] clipboard copy "
                  f"failed: {err}", file=sys.stderr)

    return response
