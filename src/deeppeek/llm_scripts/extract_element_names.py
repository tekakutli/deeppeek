"""llm_scripts.extract_element_names — extract bare element names from
noisy, partially-structured listings and deliver via
Emacs -> GTK popup -> /tmp file.
"""
from __future__ import annotations

NAME = "extract_element_names"
DESCRIPTION = "Extract bare element names from a noisy annotated list via Emacs -> GTK popup -> /tmp file"

# ---- behavior toggles --------------------------------------------
OPEN_IN_EMACS = True
SHOW_GTK_POPUP = True
SAVE_TO_TMP_FILE = True
TMP_OUTPUT_PATH = "/tmp/element_names.txt"
COPY_TO_CLIPBOARD = False

try:
    from ._result_sink import deliver_result as _deliver_result
except ImportError:  # pragma: no cover
    from deeppeek.llm_scripts._result_sink import deliver_result as _deliver_result

_INSTRUCTION = (
    "You will receive a block of text between sentinels.\n"
    "\n"
    "The text may be MESSY. It may contain introductory or trailing "
    "prose, section headings, category labels, emoji, markdown or "
    "bullet formatting, indentation, truncated fragments, or other "
    "non-element content mixed in with the actual element entries. "
    "Do not assume the text is a clean list.\n"
    "\n"
    "An ELEMENT is a single named thing (tool, project, product, "
    "person, place, etc.) that is accompanied by descriptive prose "
    "about it. Element entries typically follow a shape like:\n"
    "\n"
    "    Name: description...\n"
    "    - Name — description...\n"
    "    Name (alias): description...\n"
    "\n"
    "Your task: extract ONLY the names of the elements, in the order "
    "they appear, and discard everything else.\n"
    "\n"
    "Rules:\n"
    "- Skip introductory/preambulatory prose before the first element "
    "entry.\n"
    "- Skip trailing prose and truncated fragments that do NOT follow "
    "the name-plus-description shape. If a fragment still has the "
    "\"Name: description\" shape (even if the description is cut off), "
    "extract the name; if it is just stray prose with no name, skip it.\n"
    "- Skip section headings and category labels: lines that describe a "
    "group or class of things rather than naming one specific element "
    "(often title-cased, may be emoji-prefixed or markdown-formatted). "
    "A heading is NOT an element. A heading that names a single "
    "specific element and is followed by descriptive prose about it "
    "MAY be treated as that element.\n"
    "- Skip any bullet markers, numbering, indentation, markdown, or "
    "emoji around element names.\n"
    "- Do NOT extract words that appear only inside a description "
    "(e.g. if a description mentions \"Git\" or \"Hoarder\", do not "
    "emit them as separate elements).\n"
    "- Preserve element names verbatim, including original casing, "
    "spelling, and parenthetical aliases that are part of the name "
    "itself (e.g. \"Karakeep (formerly Hoarder)\").\n"
    "- Return one element name per line, in original order.\n"
    "- Do NOT include bullets, numbers, dashes, or other list markers.\n"
    "- Do NOT include trailing punctuation.\n"
    "- Keep the same language as the input.\n"
    "- If no valid elements are found, return an empty response.\n"
    "- Return ONLY the extracted names. No preamble, no explanation, "
    "no surrounding quotes, no markdown fences.\n"
    "\n"
    "Illustrative example.\n"
    "\n"
    "Example input:\n"
    "    Some intro prose, possibly truncated, with no names.\n"
    "\n"
    "    Linkwarden: A collaborative bookmark manager.\n"
    "\n"
    "    \u2b50 Category heading for a group of tools\n"
    "\n"
    "    Linkding: A minimal bookmark manager.\n"
    "\n"
    "    There are self-hosted tools d\n"
    "\n"
    "Example output:\n"
    "    Linkwarden\n"
    "    Linkding\n"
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
        title="Element Names",
        text=response,
        meta=f"Script: {NAME}",
        use_emacs=OPEN_IN_EMACS,
        use_gtk_popup=SHOW_GTK_POPUP,
        save_to_tmp_file=SAVE_TO_TMP_FILE,
        tmp_file_path=TMP_OUTPUT_PATH,
        copy_to_clipboard_enabled=COPY_TO_CLIPBOARD,
    )
