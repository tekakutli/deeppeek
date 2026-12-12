"""llm_scripts.select_model — pick the effective LLM model from llama-swap via a GTK dropdown.

Algorithmic (no LLM call).  `requires_llm = False` so the framework
skips client.call and invokes only `on_response`.

Flow:
  1. Fetch model keys from llama-swap's `/v1/models` endpoint
     (derived from `llm.client.DEFAULT_LLM_URL`).  Best-effort: if
     the fetch fails, the dialog will exit without selection and
     the script reports that no override was set.
  2. Reorder so `PREFERRED_MODELS` (edit the constant below) appears
     at the top of the dropdown, in the order listed.  Preferred
     entries not actually served by llama-swap are silently skipped;
     the rest keep the alphabetical order returned by the endpoint.
  3. Show a compact GTK4 window (subprocess, `Gtk.Application`
     pattern) with a single dropdown of the reordered models.
  4. On OK, persist via `llm.client.set_default_model` to
     `$XDG_RUNTIME_DIR/deeppeek/model_override` — shared across
     CLI, editor framework, and native host, wiped on logout by
     `pam_systemd`.  No config file is touched.
  5. Return a short confirmation string.

Selection handling (why the GUI always opens from the context menu)
-------------------------------------------------------------------
The native host passes whatever the user selected to `build_prompt`
as `text`.  When this script runs from the browser context menu,
that `text` is the user's text selection — arbitrary prose, often
hundreds of characters, never a model name.  When the script runs
from the CLI input box, `text` is whatever the user typed, which
*might* be a model name.

There is no ctx flag to distinguish the two: both arrive as the
same `text` argument.  So we look at the *shape* of the string via
`_looks_like_model_name()`: a single token, ≤ 200 chars, no
whitespace.  Model names like `qwen4-35b-a3b-unbound-thinking` and
`deeppeek_daemon/deepseek` pass; a 656-char selection does not,
and falls through to the GUI — which is what the user wants when
they right-click → "Select Model".

The GTK dialog itself has no free-text field: model names come
from the dropdown only.  A model name that isn't served by
llama-swap can still be set via the CLI input box (the
`_looks_like_model_name` shortcut) or `--clear-override` to reset.

`--clear-override` clears the runtime override (no GUI).

Flag-naming note: `--model` is deliberately NOT registered here,
because `llm/client.py` documents it as a framework-level
per-invocation override.  Registering it again triggers an
argparse "conflicting option string" error before `on_response`
ever runs.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import urllib.error
import urllib.request

NAME = "select_model"
DESCRIPTION = (
    "Pick the effective LLM model from llama-swap via a GTK dropdown "
    "(persisted in a runtime file, wiped on logout)"
)

# Framework hook: this script does not need an LLM round-trip.
requires_llm = False


# ---- preferred order ---------------------------------------------
#
# Edit this list to control what appears at the very top of the
# dropdown.  Entries that llama-swap does NOT serve are silently
# skipped (so a typo or a retired model just disappears from the
# top of the list, without erroring).  Everything not listed here
# follows in alphabetical order — same behaviour as
# `caption_bridge.PREFERRED_PROMPTS`.

PREFERRED_MODELS: list[str] = [
    "qwen4-35b-a3b-unbound-non-thinking",   # current DEFAULT_LLM_MODEL
    "deeppeek_daemon/deepseek",
]


def _order_models(available: list[str],
                  preferred: list[str] | None = None) -> list[str]:
    """Promote `preferred` to the head of `available`, preserving order.

    Mirrors `caption_bridge.build_prompt_options()`:
      · Preferred entries that are not in `available` are skipped —
        no error, no placeholder.
      · Preferred entries that ARE in `available` appear in the order
        listed in `PREFERRED_MODELS`, at the very top.
      · Remaining entries keep their original (alphabetical) order.
      · Duplicates are impossible: `seen` dedupes both passes.
    """
    pref = PREFERRED_MODELS if preferred is None else preferred
    available_set = set(available)
    ordered: list[str] = []
    seen: set[str] = set()

    for m in pref:
        if m in available_set and m not in seen:
            ordered.append(m)
            seen.add(m)

    for m in available:
        if m not in seen:
            ordered.append(m)
            seen.add(m)

    return ordered


# ---- client + sink imports ---------------------------------------

def _client_module():
    try:
        from .llm import client as _c
    except ImportError:
        from deeppeek.llm import client as _c
    return _c


def _sink_module():
    try:
        from . import _result_sink as _r
    except ImportError:
        from deeppeek.llm_scripts import _result_sink as _r
    return _r


# ---- input-shape heuristic ---------------------------------------

def _looks_like_model_name(s: str) -> bool:
    """Heuristic: a model name is a single short token — no whitespace,
    no newlines, no huge length.

    Used to distinguish 'user typed a model name in the CLI input box'
    from 'the context menu passed a text selection'.  The latter is
    arbitrary prose (we've seen 656 chars) and must NOT be written to
    the override file.  If this returns False, we fall through to the
    GUI, which is always the right thing for a context-menu click.
    """
    if not s:
        return False
    if len(s) > 200:
        return False
    if any(c.isspace() for c in s):
        return False
    return True


# ---- llama-swap /v1/models ---------------------------------------

def _models_url() -> str:
    """Derive /v1/models from DEFAULT_LLM_URL (…/v1/chat/completions)."""
    url = _client_module().DEFAULT_LLM_URL
    if url.endswith("/chat/completions"):
        url = url[: -len("/chat/completions")]
    return url.rstrip("/") + "/models"


def _fetch_models(timeout: int = 5) -> list[str]:
    """List model keys from llama-swap.  Sorted for deterministic menus.
    Best-effort — returns [] on any failure and logs to stderr."""
    url = _models_url()
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            data = json.loads(resp.read())
    except (urllib.error.URLError, urllib.error.HTTPError, OSError, ValueError) as exc:
        print(f"  [select_model] fetch {url} failed: {exc}", file=sys.stderr)
        return []
    out = sorted(
        str(m.get("id", "")) for m in (data.get("data") or []) if m.get("id")
    )
    print(f"  [select_model] fetched {len(out)} models from {url}",
          file=sys.stderr)
    return out


# ---- embedded GTK dialog -----------------------------------------
#
# Same Gtk.Application pattern as caption_prompt_ui.py: one
# ApplicationWindow, a single DropDown, OK/Cancel, app.run() drives
# the event loop.  Runs in a subprocess so GTK state never touches
# the caller's process (daemon / editor framework / native host).
#
# Compact layout: no labels other than the model-count header, no
# free-text entry.  If llama-swap returned no models the subprocess
# exits 2 and the parent reports "Cancelled".

_GUI_SCRIPT = r'''
import os
os.environ.pop("DESKTOP_STARTUP_ID", None)
os.environ.pop("XDG_ACTIVATION_TOKEN", None)

import sys
import gi

gi.require_version("Gdk", "4.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gtk", "4.0")
from gi.repository import Gio, Gtk

title = sys.argv[1]
current = sys.argv[2]
models = sys.argv[3:]

if not models:
    sys.stderr.write("select_model: no models fetched; cannot show dialog\n")
    sys.exit(2)

state = {"selected": None}


class ModelDialog(Gtk.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title=title)
        self.set_default_size(420, -1)
        self.set_resizable(False)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        for fn in (box.set_margin_top, box.set_margin_bottom,
                   box.set_margin_start, box.set_margin_end):
            fn(12)
        self.set_child(box)

        box.append(Gtk.Label(
            label=f"Select model ({len(models)} available):", xalign=0))

        self.dropdown = Gtk.DropDown.new_from_strings(models)
        if current in models:
            self.dropdown.set_selected(models.index(current))
        box.append(self.dropdown)

        btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL,
                       spacing=8, halign=Gtk.Align.END)
        cancel = Gtk.Button(label="Cancel")
        cancel.connect("clicked", lambda *_: self.close())
        ok = Gtk.Button(label="OK", css_classes=["suggested-action"])
        ok.connect("clicked", self.on_ok)
        btns.append(cancel)
        btns.append(ok)
        box.append(btns)

    def on_ok(self, *_):
        idx = self.dropdown.get_selected()
        if 0 <= idx < len(models):
            state["selected"] = models[idx]
        self.close()


def on_activate(app):
    win = ModelDialog(app)
    win.present()


app = Gtk.Application(
    application_id="local.deeppeek.llm.select_model",
    flags=Gio.ApplicationFlags.NON_UNIQUE,
)
app.connect("activate", on_activate)
app.run(None)

if state["selected"]:
    print(state["selected"])
    sys.exit(0)
sys.exit(1)
'''


def _show_dropdown(current: str, models: list[str]) -> str | None:
    """Spawn the GTK dialog; return selected model or None on cancel/error."""
    py_bin = (
        "/usr/bin/python3" if os.path.isfile("/usr/bin/python3")
        else (shutil.which("python3") or sys.executable)
    )
    env = os.environ.copy()
    # Don't force DISPLAY if Wayland is available — GTK will use it
    # directly.  Only fall back to :0 when neither is set.
    if not env.get("WAYLAND_DISPLAY") and not env.get("DISPLAY"):
        env["DISPLAY"] = ":0"

    # Sway focus guard is a nicety — never let it block the GUI.
    stop_event = None
    try:
        sink = _sink_module()
        stop_event = sink._start_sway_focus_guard()
    except Exception as exc:
        print(f"  [select_model] sway guard unavailable: {exc}",
              file=sys.stderr)

    try:
        res = subprocess.run(
            [py_bin, "-c", _GUI_SCRIPT,
             "Select LLM Model", current, *models],
            env=env, capture_output=True, text=True,
            timeout=600, check=False,
        )
    except Exception as exc:
        print(f"  [select_model] GUI subprocess failed: {exc}",
              file=sys.stderr)
        return None
    finally:
        if stop_event is not None:
            stop_event.set()

    if res.stderr.strip():
        # Surfaces GTK errors ("cannot open display", import gi,
        # etc.) so "no GUI" is not silent.
        print(f"  [select_model] GUI stderr: {res.stderr.strip()[:600]}",
              file=sys.stderr)
    print(f"  [select_model] GUI rc={res.returncode} "
          f"stdout={res.stdout.strip()!r}", file=sys.stderr)
    if res.returncode == 0 and res.stdout.strip():
        return res.stdout.strip().splitlines()[-1].strip()
    return None


# ---- framework hooks ---------------------------------------------

def register_flags(parser):
    # Deliberately NOT registering --model / --clear here: the
    # framework's top-level parser already owns `--model`
    # (see llm/client.py docstring), and re-registering would
    # raise argparse "conflicting option string" before
    # on_response ever runs.  Use the input box for the model
    # name; use --clear-override to reset.
    parser.add_argument(
        "--clear-override",
        action="store_true", default=False,
        dest="clear_override",
        help="(select_model) clear the runtime model override and "
             "fall back to DEFAULT_LLM_MODEL",
    )


def ctx_from_args(args):
    return {"sm_clear": getattr(args, "clear_override", False)}


def build_prompt(input_value, ctx):
    # requires_llm = False, so the return value is never sent.
    # Stash the input box for on_response.
    ctx["_sm_input"] = input_value
    return ""


def on_response(response, ctx):
    input_value = (ctx.pop("_sm_input", "") or "").strip()
    c = _client_module()
    current = c.get_default_model()

    if ctx.get("sm_clear"):
        c.set_default_model(None)
        return f"Override cleared. Effective model: {c.DEFAULT_LLM_MODEL}"

    # Input-box shortcut fires ONLY for single-token strings.  A right-
    # click selection is usually prose with spaces/newlines and will
    # fail this check, falling through to the GUI — which is exactly
    # what the user wants when they pick "Select Model" from the menu.
    if _looks_like_model_name(input_value):
        if input_value.lower() in ("default", "reset", "-"):
            c.set_default_model(None)
            return f"Override cleared. Effective model: {c.DEFAULT_LLM_MODEL}"
        c.set_default_model(input_value)
        return f"Model set to: {input_value}"

    if input_value:
        print(
            f"  [select_model] ignoring input "
            f"({len(input_value)} chars, looks like a selection) "
            f"— opening GUI",
            file=sys.stderr,
        )

    # GUI path — always opens for anything that isn't clearly a
    # single-token model name.
    models = _fetch_models()
    if models:
        models = _order_models(models)
        hits = [m for m in PREFERRED_MODELS if m in set(models)]
        if hits:
            print(f"  [select_model] preferred at top: {hits}",
                  file=sys.stderr)

    selected = _show_dropdown(current, models)
    if selected is None:
        return f"Cancelled. Effective model: {current}"

    c.set_default_model(selected)
    return f"Model set to: {selected}"
