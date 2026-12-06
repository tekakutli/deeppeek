"""llm_scripts.send_as_is — deliver input verbatim to Emacs/GTK/tmp.

Algorithmic — no LLM call.  Sets `requires_llm = False`; the editor
framework skips `client.call` and invokes only `on_response`, which
hands the input straight to `_result_sink.deliver_result` (Emacs →
GTK popup → /tmp file, per the toggles below).
"""
from __future__ import annotations

NAME = "send_as_is"
DESCRIPTION = (
    "Send input as-is to Emacs/GTK/tmp (no LLM call).  Same sink as "
    "translate_or_fix_clipboard, minus the translation/fix step."
)

# Framework hook: skip client.call entirely.
requires_llm = False

# ---- behavior toggles --------------------------------------------
OPEN_IN_EMACS = True
SHOW_GTK_POPUP = True
SAVE_TO_TMP_FILE = True
TMP_OUTPUT_PATH = "/tmp/send_as_is.txt"
COPY_TO_CLIPBOARD = False

try:
    from ._result_sink import deliver_result as _deliver_result
except ImportError:  # pragma: no cover
    from deeppeek.llm_scripts._result_sink import deliver_result as _deliver_result


def build_prompt(input_value, ctx):
    # requires_llm = False, so the framework skips client.call and
    # the returned string is never sent anywhere.  Stash the input
    # for on_response and return empty.
    ctx["_sai_input"] = input_value
    return ""


def on_response(response, ctx):
    text = ctx.pop("_sai_input", "")
    if not text:
        return text
    return _deliver_result(
        tag=NAME,
        title="Send as-is",
        text=text,
        meta=f"Script: {NAME}",
        use_emacs=OPEN_IN_EMACS,
        use_gtk_popup=SHOW_GTK_POPUP,
        save_to_tmp_file=SAVE_TO_TMP_FILE,
        tmp_file_path=TMP_OUTPUT_PATH,
        copy_to_clipboard_enabled=COPY_TO_CLIPBOARD,
    )
