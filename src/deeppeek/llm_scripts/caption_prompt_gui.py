#!/usr/bin/env python3
"""GTK4 prompt and optional question selector matching caption.py / caption_server.py."""
from __future__ import annotations

import importlib.util
import json
import os
import sys
from pathlib import Path
import threading
import subprocess

import gi

gi.require_version("Gdk", "4.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gtk", "4.0")
from gi.repository import Gio, Gtk  # noqa: E402

_HERE = Path(__file__).resolve().parent
_CANDIDATE_SERVERS = [
    _HERE / "caption_server.py",
    _HERE / ".." / "caption_server.py",
    Path("/home/tekakutli/files/org/dotfiles/input_controller/krita_plugin/kritomatic/kritomatic_xremap/scripts/caption_server.py"),
]

PREFERRED_PROMPTS: list[str] = [
    "Questionary",
    "Text Extractor",
]


def _find_caption_server() -> Path:
    env_path = os.environ.get("DEEPPEEK_CAPTION_SERVER")
    if env_path:
        p = Path(os.path.expanduser(env_path)).resolve()
        if p.is_file():
            return p
    for cand in _CANDIDATE_SERVERS:
        res = cand.resolve()
        if res.is_file():
            return res
    raise FileNotFoundError("Could not locate caption_server.py")


def _load_server_module():
    server_path = _find_caption_server()
    spec = importlib.util.spec_from_file_location("caption_server_gui_mod", str(server_path))
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load caption_server from {server_path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _build_prompt_options(available_prompts: list[str], preferred: list[str]) -> list[str]:
    available_set = set(available_prompts)
    ordered: list[str] = []
    seen: set[str] = set()

    for label in preferred:
        if label in available_set and label not in seen:
            ordered.append(label)
            seen.add(label)

    for label in available_prompts:
        if label not in seen:
            ordered.append(label)
            seen.add(label)

    return ordered


def _is_sway_available() -> bool:
    return bool(os.environ.get("SWAYSOCK")) and shutil_which("swaymsg") is not None


def shutil_which(cmd: str) -> str | None:
    for d in os.environ.get("PATH", "").split(os.pathsep):
        if not d:
            continue
        candidate = os.path.join(d, cmd)
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def _get_focused_sway_con_id() -> int | None:
    try:
        out = subprocess.check_output(["swaymsg", "-t", "get_tree"], text=True, timeout=2)
        root = json.loads(out)

        def walk(node):
            if node.get("focused"):
                return node.get("id")
            for child in node.get("nodes", []) + node.get("floating_nodes", []):
                found = walk(child)
                if found is not None:
                    return found
            return None

        return walk(root)
    except Exception:
        return None


def _focus_sway_con_id(con_id: int | None) -> None:
    if con_id is None:
        return
    try:
        subprocess.run(
            ["swaymsg", f"[con_id={con_id}]", "focus"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=2,
            check=False,
        )
    except Exception:
        pass


def _restore_focus_on_window_event(prev_con_id: int | None, stop_event: threading.Event) -> None:
    if prev_con_id is None:
        return
    proc = None
    try:
        proc = subprocess.Popen(
            ["swaymsg", "-t", "subscribe", "-m", '["window"]'],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            bufsize=1,
        )
        assert proc.stdout is not None
        for line in proc.stdout:
            if stop_event.is_set():
                break
            line = line.strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if ev.get("change") in ("new", "focus"):
                _focus_sway_con_id(prev_con_id)
                break
    except Exception:
        pass
    finally:
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=1)
            except Exception:
                proc.kill()


def _start_sway_focus_guard() -> tuple[threading.Event | None, threading.Thread | None]:
    if not _is_sway_available():
        return None, None
    prev_con_id = _get_focused_sway_con_id()
    if prev_con_id is None:
        return None, None
    stop_event = threading.Event()
    listener = threading.Thread(
        target=_restore_focus_on_window_event,
        args=(prev_con_id, stop_event),
        daemon=True,
    )
    listener.start()
    return stop_event, listener


class CaptionPromptDialog(Gtk.ApplicationWindow):
    def __init__(self, app, title_text: str, prompt_options: list[str], question_prompts: set[str], default_prompt: str):
        super().__init__(application=app, title=title_text)
        self.prompt_options = prompt_options
        self.question_prompts = question_prompts
        self.set_default_size(420, -1)
        self.set_resizable(False)
        self.submitted = False
        self.selected_prompt: str | None = None
        self.question_text: str = ""

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_margin_top(16)
        box.set_margin_bottom(16)
        box.set_margin_start(16)
        box.set_margin_end(16)
        self.set_child(box)

        prompt_label = Gtk.Label(label="Prompt mode (--prompt)", xalign=0)
        box.append(prompt_label)

        self.dropdown = Gtk.DropDown.new_from_strings(self.prompt_options)
        if default_prompt in self.prompt_options:
            self.dropdown.set_selected(self.prompt_options.index(default_prompt))
        self.dropdown.connect("notify::selected", self.on_prompt_changed)
        box.append(self.dropdown)

        self.question_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        q_label = Gtk.Label(label="Question (--question)", xalign=0)
        self.entry = Gtk.Entry(placeholder_text="Enter question for this image...")
        self.entry.connect("changed", self.update_submit_state)
        self.entry.connect("activate", self.on_activate_entry)
        self.question_box.append(q_label)
        self.question_box.append(self.entry)
        box.append(self.question_box)

        btn_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8, halign=Gtk.Align.END)
        cancel_btn = Gtk.Button(label="Cancel")
        cancel_btn.connect("clicked", lambda *_: self.close())

        self.run_btn = Gtk.Button(label="Run", css_classes=["suggested-action"])
        self.run_btn.connect("clicked", self.on_run_clicked)

        btn_box.append(cancel_btn)
        btn_box.append(self.run_btn)
        box.append(btn_box)

        self.on_prompt_changed()

    def current_prompt(self) -> str:
        idx = self.dropdown.get_selected()
        if idx < 0 or idx >= len(self.prompt_options):
            return self.prompt_options[0] if self.prompt_options else ""
        return self.prompt_options[idx]

    def needs_question(self) -> bool:
        return self.current_prompt() in self.question_prompts

    def on_prompt_changed(self, *_):
        show_q = self.needs_question()
        self.question_box.set_visible(show_q)
        if show_q:
            self.entry.grab_focus()
        self.update_submit_state()

    def update_submit_state(self, *_):
        if not self.needs_question():
            self.run_btn.set_sensitive(True)
            return
        self.run_btn.set_sensitive(bool(self.entry.get_text().strip()))

    def on_activate_entry(self, *_):
        if self.run_btn.get_sensitive():
            self.on_run_clicked()

    def on_run_clicked(self, *_):
        self.selected_prompt = self.current_prompt()
        self.question_text = self.entry.get_text().strip()
        if self.needs_question() and not self.question_text:
            return
        self.submitted = True
        self.close()


def prompt_for_caption_options(image_label: str = "Image") -> dict | None:
    server_mod = _load_server_module()
    raw_prompts = list(getattr(server_mod, "PROMPTS", {}).keys())
    if not raw_prompts:
        raise RuntimeError("No prompts found in caption_server.py")

    options = _build_prompt_options(raw_prompts, PREFERRED_PROMPTS)
    question_prompts = set(getattr(server_mod, "QUESTION_PROMPTS", set()))
    default_prompt = (
        options[0]
        if PREFERRED_PROMPTS and options and options[0] == PREFERRED_PROMPTS[0]
        else getattr(server_mod, "DEFAULT_PROMPT_LABEL", options[0])
    )

    os.environ.pop("DESKTOP_STARTUP_ID", None)
    os.environ.pop("XDG_ACTIVATION_TOKEN", None)
    stop_event, _ = _start_sway_focus_guard()

    state: dict[str, CaptionPromptDialog] = {}

    def on_activate(app):
        win = CaptionPromptDialog(
            app,
            f"Caption — {image_label}",
            options,
            question_prompts,
            default_prompt,
        )
        state["win"] = win
        win.present()

    app = Gtk.Application(
        application_id="local.deeppeek.caption.prompt",
        flags=Gio.ApplicationFlags.NON_UNIQUE,
    )
    app.connect("activate", on_activate)
    try:
        app.run(None)
    finally:
        if stop_event is not None:
            stop_event.set()

    win = state.get("win")
    if not win or not win.submitted or not win.selected_prompt:
        return None

    return {
        "submitted": True,
        "prompt": win.selected_prompt,
        "question": win.question_text if win.selected_prompt in question_prompts else "",
    }


def main() -> int:
    label = sys.argv[1] if len(sys.argv) > 1 and sys.argv[1].strip() else "Image"
    choice = prompt_for_caption_options(label)
    if choice is None:
        print(json.dumps({"submitted": False}))
        return 1
    print(json.dumps(choice, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
