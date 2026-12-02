"""llm_scripts.grep_paths_clipboard — extract unique file paths from grep
output as newline-separated lines and deliver via sink.

Fully algorithmic — no LLM call.  Sets `requires_llm = False`; `editor.py`
skips `client.call`, stashes input in `build_prompt`, and extracts unique
paths in `on_response` before delivering via `_deliver_result`.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

NAME = "grep_paths_clipboard"
DESCRIPTION = (
    "Extract unique file paths from grep output, one per line.  "
    "Algorithmic — no LLM call."
)

# Framework hook: skip client.call entirely.
requires_llm = False

# ---- behavior toggles --------------------------------------------
OPEN_IN_EMACS = True
SHOW_GTK_POPUP = True
SAVE_TO_TMP_FILE = True
TMP_OUTPUT_PATH = "/tmp/grep_paths.txt"
COPY_TO_CLIPBOARD = False

try:
    from ._result_sink import (
        copy_to_clipboard as _copy_to_clipboard,
        deliver_result as _deliver_result,
    )
except ImportError:  # pragma: no cover
    from deeppeek.llm_scripts._result_sink import (
        copy_to_clipboard as _copy_to_clipboard,
        deliver_result as _deliver_result,
    )

# Matches grep/rg output lines such as:
#   /path/to/file.py:42:matched text
#   /path/to/file.py:42-context text
#   /path/to/file.py:42
_GREP_MATCH_RE = re.compile(r"^(?P<path>.+?):(?P<line>\d+)(?::|-|$)")
_GREP_CONTEXT_RE = re.compile(r"^(?P<path>.+?)-(?P<line>\d+)-")


def _format_path(raw: str, ctx: dict) -> str:
    cleaned = raw.strip().strip('"').strip("'")
    if not cleaned:
        return ""
    if ctx.get("paths_relative"):
        try:
            return os.path.relpath(Path(cleaned), Path(os.getcwd()))
        except ValueError:
            return cleaned
    return cleaned


def _parse_line_path(line: str) -> str | None:
    stripped = line.strip()
    if not stripped or stripped == "--":
        return None

    m = _GREP_MATCH_RE.match(stripped)
    if m:
        return m.group("path")

    m = _GREP_CONTEXT_RE.match(stripped)
    if m:
        return m.group("path")

    # Plain file path (e.g., from `grep -l` or `rg -l`)
    return stripped


def extract_unique_paths(input_value, ctx: dict | None = None, _depth: int = 0) -> list[str]:
    """Return deduplicated file paths in first-seen order."""
    if isinstance(input_value, Path):
        if not input_value.is_file():
            return []
        text = input_value.read_text(errors="replace")
    elif isinstance(input_value, (list, tuple)):
        text = "\n".join(str(x) for x in input_value)
    elif isinstance(input_value, str):
        text = input_value
    else:
        return []

    stripped_all = text.strip()
    if not stripped_all:
        return []

    if _depth < 2 and "\n" not in stripped_all:
        maybe_file = Path(stripped_all.strip('"').strip("'"))
        if not _GREP_MATCH_RE.match(stripped_all) and maybe_file.is_file():
            return extract_unique_paths(maybe_file, ctx=ctx, _depth=_depth + 1)

    ctx = ctx or {}
    seen: set[str] = set()
    paths: list[str] = []

    for line in text.splitlines():
        raw_path = _parse_line_path(line)
        if not raw_path:
            continue
        formatted = _format_path(raw_path, ctx)
        if formatted and formatted not in seen:
            seen.add(formatted)
            paths.append(formatted)

    return paths


# ---- framework hooks ---------------------------------------------

def register_flags(parser):
    parser.add_argument(
        "--paths_relative", "--paths-relative",
        action="store_true", default=False,
        dest="paths_relative",
        help="(grep_paths_clipboard) output paths relative to cwd",
    )


def ctx_from_args(args):
    return {"paths_relative": getattr(args, "paths_relative", False)}


def build_prompt(input_value, ctx):
    ctx["_gp_input"] = input_value
    return ""


def on_response(response, ctx):
    raw_input = ctx.pop("_gp_input", None)
    source = raw_input if raw_input is not None else response
    paths = extract_unique_paths(source, ctx)

    if not paths:
        return ""

    if not ctx.get("is_last", True):
        return {"paths": paths}

    joined = "\n".join(paths)
    return _deliver_result(
        tag=NAME,
        title="Unique Grep Paths",
        text=joined,
        meta=f"Script: {NAME}",
        use_emacs=OPEN_IN_EMACS,
        use_gtk_popup=SHOW_GTK_POPUP,
        save_to_tmp_file=SAVE_TO_TMP_FILE,
        tmp_file_path=TMP_OUTPUT_PATH,
        copy_to_clipboard_enabled=COPY_TO_CLIPBOARD,
    )
