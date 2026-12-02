"""llm_scripts.retrieve_paths_clipboard — extract file paths + a comma-free
one-liner command and deliver via Emacs -> GTK popup -> /tmp file.
"""
from __future__ import annotations

NAME = "retrieve_paths_clipboard"
DESCRIPTION = "List file paths + a comma-free one-liner command"

# ---- behavior toggles --------------------------------------------
OPEN_IN_EMACS = True
SHOW_GTK_POPUP = True
SAVE_TO_TMP_FILE = True
TMP_OUTPUT_PATH = "/tmp/retrieve_paths.txt"
COPY_TO_CLIPBOARD = False

try:
    from ._result_sink import copy_to_clipboard as _copy_to_clipboard, deliver_result as _deliver_result
except ImportError:  # pragma: no cover
    from deeppeek.llm_scripts._result_sink import (
        copy_to_clipboard as _copy_to_clipboard,
        deliver_result as _deliver_result,
    )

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


def on_response(response, ctx):
    if not response:
        return response
    return _deliver_result(
        tag=NAME,
        title="Paths & Command",
        text=response,
        meta=f"Script: {NAME}",
        use_emacs=OPEN_IN_EMACS,
        use_gtk_popup=SHOW_GTK_POPUP,
        save_to_tmp_file=SAVE_TO_TMP_FILE,
        tmp_file_path=TMP_OUTPUT_PATH,
        copy_to_clipboard_enabled=COPY_TO_CLIPBOARD,
    )
