"""llm_scripts.summarize_to_pastebin — summarise a selection and
append the result to /tmp/pastebin.txt.

Same shape as `translate_or_fix_clipboard` and
`retrieve_paths_clipboard`:

  · one prompt, one `on_response`
  · `ctx` is ignored so the native-host path (extension
    right-click) and `deeppeek editor --script
    summarize_to_pastebin --file <tmp>` produce identical results.

Sink mirrors `retrieve_paths_clipboard`'s pastebin branch exactly:
every reply is appended to `/tmp/pastebin.txt` as
`[HH:MM]\n{text}\n\n`, so entries from both scripts interleave in
one running log.  No clipboard sink — the pastebin IS the output
for this script.

The pastebin path is a source-level constant so the behaviour of
a given build is visible by reading the file (same convention as
`retrieve_paths_clipboard`).
"""
NAME = "summarize_to_pastebin"
DESCRIPTION = "Summarize the text; appended to /tmp/pastebin.txt"

import sys
from datetime import datetime


PASTEBIN_PATH = "/tmp/pastebin.txt"


# ---- prompt -------------------------------------------------------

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
    (path, error).  path is None on failure.

    Same record shape as `retrieve_paths_clipboard._append_to_pastebin`
    — both scripts write `[HH:MM]\\n{text}\\n\\n` so entries from
    either one interleave in a single running log.
    """
    stamp = datetime.now().strftime("%H:%M")
    entry = f"[{stamp}]\n{text}\n\n"
    try:
        with open(PASTEBIN_PATH, "a", encoding="utf-8") as f:
            f.write(entry)
        return PASTEBIN_PATH, None
    except OSError as e:
        return None, f"cannot append to {PASTEBIN_PATH}: {e}"


# ---- on_response --------------------------------------------------

def on_response(response, ctx):
    if response:
        path, err = _append_to_pastebin(response)
        if path:
            print(f"  [summarize_to_pastebin] appended "
                  f"{len(response):,} chars to {path}",
                  file=sys.stderr)
        else:
            print(f"  [summarize_to_pastebin] pastebin append "
                  f"failed: {err}", file=sys.stderr)
    return response
