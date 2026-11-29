"""llm_scripts.translate_or_fix_clipboard — normalise a selection to
clean English and paste the result to the system clipboard.

Two cases, one prompt:

  · selection is not English  → translate to fluent English
  · selection is already English → correct grammar / spelling / punctuation

Formatting (line breaks, lists), code, URLs, file paths and proper
nouns are preserved verbatim.  After the LLM replies, `on_response`
copies the full reply to the clipboard using the same backends and
the same wl-copy dance as `retrieve_paths_clipboard` — the clipboard
plumbing is imported, not re-implemented, so both scripts stay in
lockstep.

Like `retrieve_paths_clipboard`, `ctx` is ignored so the native-host
path (extension right-click) and `deeppeek editor --script
translate_or_fix_clipboard --file <tmp>` produce identical results.
"""
NAME = "translate_or_fix_clipboard"
DESCRIPTION = "Translate to English, or fix grammar if already English; copied to the clipboard"

# Clipboard plumbing lives in retrieve_paths_clipboard; import it so
# both scripts pick up fixes together.  Relative import is what
# llm_scripts.load_script uses; the absolute fallback covers a
# standalone-import context (e.g. ad-hoc `python -c` testing).
try:
    from .retrieve_paths_clipboard import _copy_to_clipboard
except ImportError:  # pragma: no cover — direct script import
    from deeppeek.llm_scripts.retrieve_paths_clipboard import (
        _copy_to_clipboard,
    )

# ---- prompt -------------------------------------------------------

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


# ---- clipboard side effect ---------------------------------------

def on_response(response, ctx):
    if response:
        tool, err = _copy_to_clipboard(response)
        if tool:
            print(f"  [translate_or_fix_clipboard] copied "
                  f"{len(response):,} chars to clipboard via {tool}",
                  file=_sys_stderr())
        else:
            print(f"  [translate_or_fix_clipboard] clipboard copy "
                  f"failed: {err}", file=_sys_stderr())
    return response


def _sys_stderr():
    import sys
    return sys.stderr