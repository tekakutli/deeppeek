"""llm_scripts.summarize_to_pastebin — summarize text and deliver via
Emacs -> GTK popup -> /tmp file.
"""
from __future__ import annotations

NAME = "summarize_to_pastebin"
DESCRIPTION = "Summarize the text via Emacs -> GTK popup -> /tmp file"

# ---- behavior toggles --------------------------------------------
OPEN_IN_EMACS = True
SHOW_GTK_POPUP = True
SAVE_TO_TMP_FILE = True
TMP_OUTPUT_PATH = "/tmp/pastebin.txt"
COPY_TO_CLIPBOARD = False

try:
    from ._result_sink import deliver_result as _deliver_result
except ImportError:  # pragma: no cover
    from deeppeek.llm_scripts._result_sink import deliver_result as _deliver_result

_INSTRUCTION = (
    "You will receive a block of text between sentinels.\n"
    "\n"
    "- Summarize the text concisely but completely.\n"
    "\n"
    "Rules:\n"
    "- Preserve key facts, names, numbers, and dates.\n"
    "- Preserve the overall structure (headings, lists) when it "
    "helps readability.\n"
    "- Keep the same language as the input.\n"
    "- Aim for roughly 10–20% of the original length — a paragraph "
    "or a short bullet list for a paragraph, a few paragraphs for "
    "a long document.\n"
    "- Preserve code snippets, URLs, file paths, and proper nouns "
    "verbatim when they matter to the summary.\n"
    "- Return ONLY the summary. No preamble, no explanation, "
    "no surrounding quotes, no markdown fences.\n"
    "- Keep it a short single sentence.\n"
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
        title="Summary",
        text=response,
        meta=f"Script: {NAME}",
        use_emacs=OPEN_IN_EMACS,
        use_gtk_popup=SHOW_GTK_POPUP,
        save_to_tmp_file=SAVE_TO_TMP_FILE,
        tmp_file_path=TMP_OUTPUT_PATH,
        copy_to_clipboard_enabled=COPY_TO_CLIPBOARD,
    )
