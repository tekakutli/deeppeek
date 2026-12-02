"""Shared result delivery for llm_scripts: Emacs buffer -> GTK popup -> /tmp file."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from datetime import datetime
from pathlib import Path


def _elisp_quote(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def is_emacs_reachable() -> bool:
    if shutil.which("emacsclient") is None:
        return False
    try:
        res = subprocess.run(
            ["emacsclient", "--eval", "t"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=2,
            check=False,
        )
        return res.returncode == 0
    except Exception:
        return False


def open_in_emacs(title: str, text: str, meta: str = "") -> bool:
    """Open a new buffer in a running Emacs instance; return True on success."""
    if not is_emacs_reachable():
        return False

    buf_name = f"*{title}*"
    header = f"{meta}\n{'-' * 60}\n\n" if meta else ""
    body = f"{header}{text}\n"

    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            prefix="deeppeek_result_",
            suffix=".txt",
            delete=False,
        ) as tmp:
            tmp.write(body)
            tmp_path = tmp.name

        q_buf = _elisp_quote(buf_name)
        q_tmp = _elisp_quote(tmp_path)
        elisp = (
            f"(let ((buf (generate-new-buffer {q_buf}))) "
            f"(with-current-buffer buf "
            f"(insert-file-contents {q_tmp}) "
            f"(goto-char (point-min))) "
            f"(delete-file {q_tmp}) "
            f"(switch-to-buffer buf) "
            f"(when-let ((win (get-buffer-window buf t))) "
            f"(with-selected-window win "
            f"(call-interactively #'toggle-truncate-lines))) "
            f"t)"
        )
        res = subprocess.run(
            ["emacsclient", "-n", "--eval", elisp],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            timeout=3,
            check=False,
        )
        if res.returncode == 0:
            return True
        if res.stderr:
            print(f"  [_result_sink] emacsclient error: {res.stderr.strip()}", file=sys.stderr)
    except Exception as exc:
        print(f"  [_result_sink] emacs insert failed: {exc}", file=sys.stderr)
    finally:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
    return False


# ---- optional Sway focus guard -----------------------------------

def _is_sway_available() -> bool:
    return bool(os.environ.get("SWAYSOCK")) and shutil.which("swaymsg") is not None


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


def _start_sway_focus_guard() -> threading.Event | None:
    if not _is_sway_available():
        return None
    prev_con_id = _get_focused_sway_con_id()
    if prev_con_id is None:
        return None
    stop_event = threading.Event()
    threading.Thread(
        target=_restore_focus_on_window_event,
        args=(prev_con_id, stop_event),
        daemon=True,
    ).start()
    return stop_event


# ---- GTK4 popup fallback -----------------------------------------

def show_gtk_popup(title: str, text: str, meta: str = "") -> bool:
    """Display text in a GTK4 window; return True if window ran cleanly."""
    os.environ.pop("DESKTOP_STARTUP_ID", None)
    os.environ.pop("XDG_ACTIVATION_TOKEN", None)
    stop_event = _start_sway_focus_guard()

    py_bin = "/usr/bin/python3" if os.path.isfile("/usr/bin/python3") else (shutil.which("python3") or sys.executable)
    script = (
        "import sys, gi\n"
        "gi.require_version('Gdk', '4.0')\n"
        "gi.require_version('GLib', '2.0')\n"
        "gi.require_version('Gtk', '4.0')\n"
        "from gi.repository import Gdk, GLib, Gtk\n"
        "title, meta, body = sys.argv[1], sys.argv[2], sys.argv[3]\n"
        "Gtk.init()\n"
        "closed = [False]\n"
        "win = Gtk.Window(title=title)\n"
        "win.set_default_size(560, 340)\n"
        "def on_close(*_): closed[0] = True; win.destroy(); return True\n"
        "win.connect('close-request', on_close)\n"
        "root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)\n"
        "for fn in (root.set_margin_top, root.set_margin_bottom, root.set_margin_start, root.set_margin_end): fn(14)\n"
        "win.set_child(root)\n"
        "if meta:\n"
        "    lbl = Gtk.Label(label=meta, xalign=0, wrap=True)\n"
        "    root.append(lbl)\n"
        "sc = Gtk.ScrolledWindow(vexpand=True, hexpand=True)\n"
        "tv = Gtk.TextView(editable=False, cursor_visible=True, wrap_mode=Gtk.WrapMode.WORD_CHAR)\n"
        "tv.get_buffer().set_text(body)\n"
        "for fn in (tv.set_top_margin, tv.set_bottom_margin, tv.set_left_margin, tv.set_right_margin): fn(8)\n"
        "sc.set_child(tv)\n"
        "root.append(sc)\n"
        "btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8, halign=Gtk.Align.END)\n"
        "copy_btn = Gtk.Button(label='Copy')\n"
        "def on_copy(*_):\n"
        "    buf = tv.get_buffer()\n"
        "    b = buf.get_selection_bounds()\n"
        "    txt = buf.get_text(b[0], b[1], False) if b else buf.get_text(*buf.get_bounds(), False)\n"
        "    Gdk.Display.get_default().get_clipboard().set(txt)\n"
        "copy_btn.connect('clicked', on_copy)\n"
        "close_btn = Gtk.Button(label='Close', css_classes=['suggested-action'])\n"
        "close_btn.connect('clicked', on_close)\n"
        "btns.append(copy_btn); btns.append(close_btn); root.append(btns)\n"
        "win.set_visible(True)\n"
        "ctx = GLib.MainContext.default()\n"
        "while not closed[0]: ctx.iteration(True)\n"
    )
    env = os.environ.copy()
    env.setdefault("DISPLAY", ":0")
    try:
        res = subprocess.run(
            [py_bin, "-c", script, title, meta, text],
            env=env,
            timeout=300,
            check=False,
        )
        return res.returncode == 0
    except Exception as exc:
        print(f"  [_result_sink] GTK popup failed: {exc}", file=sys.stderr)
        return False
    finally:
        if stop_event is not None:
            stop_event.set()


# ---- /tmp file fallback ------------------------------------------

def append_to_tmp_file(tmp_path: str | Path, text: str) -> tuple[str | None, str | None]:
    target = Path(tmp_path)
    stamp = datetime.now().strftime("%H:%M")
    entry = f"[{stamp}]\n{text}\n\n"
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(target, "a", encoding="utf-8") as fh:
            fh.write(entry)
        return str(target), None
    except OSError as exc:
        return None, f"cannot append to {target}: {exc}"


# ---- clipboard helpers ---------------------------------------------

def copy_to_clipboard(text: str, log_prefix: str = "_result_sink") -> tuple[str | None, str | None]:
    has_wayland = bool(os.environ.get("WAYLAND_DISPLAY"))
    has_x11 = bool(os.environ.get("DISPLAY"))

    def _wayland() -> tuple[str | None, str | None]:
        exe = shutil.which("wl-copy")
        if not exe:
            return None, "wl-copy not found"
        try:
            proc = subprocess.Popen(
                [exe],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            assert proc.stdin is not None
            proc.stdin.write(text.encode("utf-8"))
            proc.stdin.close()
        except Exception as exc:
            return None, f"wl-copy failed to start: {exc}"
        try:
            proc.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            return "wl-copy", None
        if proc.returncode == 0:
            return "wl-copy", None
        return None, f"wl-copy exited with code {proc.returncode}"

    def _x11() -> tuple[str | None, str | None]:
        payload = text.encode("utf-8")
        for name, argv in (
            ("xclip", ["xclip", "-selection", "clipboard"]),
            ("xsel", ["xsel", "--clipboard", "--input"]),
        ):
            exe = shutil.which(argv[0])
            if not exe:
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
            except (OSError, subprocess.SubprocessError) as exc:
                print(f"  [{log_prefix}] {name} raised: {exc}", file=sys.stderr)
                continue
            if proc.returncode == 0:
                return name, None
            err = proc.stderr.decode("utf-8", "replace").strip()
            print(f"  [{log_prefix}] {name} exit {proc.returncode}: {err}", file=sys.stderr)
        return None, "xclip/xsel not found or failed"

    if has_wayland:
        tool, err = _wayland()
        if tool:
            return tool, None
        print(f"  [{log_prefix}] Wayland copy failed: {err}", file=sys.stderr)
    if has_x11:
        tool, err = _x11()
        if tool:
            return tool, None
        print(f"  [{log_prefix}] X11 copy failed: {err}", file=sys.stderr)
    if not has_wayland and not has_x11:
        for fn in (_wayland, _x11):
            tool, err = fn()
            if tool:
                return tool, None
    return None, "no working clipboard tool found (wl-copy, xclip, or xsel)"


# ---- unified dispatcher --------------------------------------------

def deliver_result(
    *,
    tag: str,
    title: str,
    text: str,
    meta: str = "",
    use_emacs: bool = True,
    use_gtk_popup: bool = True,
    save_to_tmp_file: bool = True,
    tmp_file_path: str | Path = "/tmp/pastebin.txt",
    copy_to_clipboard_enabled: bool = False,
) -> str:
    """Deliver `text` via Emacs -> GTK popup -> /tmp file fallback based on flags."""
    if not text:
        return text

    delivered = False

    if use_emacs and open_in_emacs(title, text, meta=meta):
        print(f"  [{tag}] opened {len(text):,} chars in Emacs buffer *{title}*", file=sys.stderr)
        delivered = True

    if not delivered and use_gtk_popup and show_gtk_popup(title, text, meta=meta):
        print(f"  [{tag}] displayed {len(text):,} chars in GTK popup", file=sys.stderr)
        delivered = True

    if save_to_tmp_file and not delivered:
        path, err = append_to_tmp_file(tmp_file_path, text)
        if path:
            print(f"  [{tag}] appended {len(text):,} chars to {path}", file=sys.stderr)
            delivered = True
        else:
            print(f"  [{tag}] /tmp file append failed: {err}", file=sys.stderr)

    if copy_to_clipboard_enabled:
        tool, err = copy_to_clipboard(text, log_prefix=tag)
        if tool:
            print(f"  [{tag}] copied {len(text):,} chars to clipboard via {tool}", file=sys.stderr)
        else:
            print(f"  [{tag}] clipboard copy failed: {err}", file=sys.stderr)

    if not delivered:
        print(f"  [{tag}] warning: no output sink succeeded for {len(text):,} chars", file=sys.stderr)

    return text
