"""llm_scripts.translate_or_fix_clipboard — normalize text to fluent English
or fix grammar/spelling, delivering via Emacs -> GTK popup -> /tmp file.
"""
from __future__ import annotations

NAME = "translate_or_fix_clipboard"
DESCRIPTION = "Translate to English or fix grammar via Emacs -> GTK popup -> /tmp file"

# ---- behavior toggles --------------------------------------------
OPEN_IN_EMACS = True
SHOW_GTK_POPUP = True
SAVE_TO_TMP_FILE = True
TMP_OUTPUT_PATH = "/tmp/translate_or_fix.txt"
COPY_TO_CLIPBOARD = False

try:
    from ._result_sink import deliver_result as _deliver_result
except ImportError:  # pragma: no cover
    from deeppeek.llm_scripts._result_sink import deliver_result as _deliver_result

_INSTRUCTION = (
    "You will receive a block of text between sentinels.\n"
    "\n"
    "- If the text is NOT in English: translate it into natural, "
    "fluent English.\n"
    "- If the text IS already in English: correct any grammar, "
    "spelling, and punctuation errors.\n"
    "\n"
    "Rules:\n"
    "- Preserve the original meaning and tone.\n"
    "- Preserve line breaks, lists, and whitespace-only formatting.\n"
    "- Preserve code snippets, URLs, file paths, and proper nouns "
    "verbatim.\n"
    "- Return ONLY the resulting text. No preamble, no explanation, "
    "no surrounding quotes, no markdown fences."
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
        title="English / Fix",
        text=response,
        meta=f"Script: {NAME}",
        use_emacs=OPEN_IN_EMACS,
        use_gtk_popup=SHOW_GTK_POPUP,
        save_to_tmp_file=SAVE_TO_TMP_FILE,
        tmp_file_path=TMP_OUTPUT_PATH,
        copy_to_clipboard_enabled=COPY_TO_CLIPBOARD,
    )
