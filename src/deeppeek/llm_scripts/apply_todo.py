"""llm_scripts.apply_todo — apply a TODO/instruction file to a target
and print the completely rewritten result.

Two modes:

  · Single-file (default):
        deeppeek editor --script apply_todo \\
            --todo thingToDo.txt --file path/to/source.py

  · Dump (multi-file bundle):
        deeppeek editor --script apply_todo --dump \\
            --todo thingToDo.txt \\
            --file project_dump_magi.md

In dump mode the target is a project dump (a bundle of files,
each delimited by `FILE i/N: <path>` + a fenced block). The TODO
may reference files by *any* path convention — relative, absolute,
pathless, differently prefixed, differently cased. The prompt's
path-resolution rules handle that automatically; no manual mapping
is required. Default output is only the files the TODO actually
changes, each printed in full.

The main source comes in through editor's existing `--file` flag,
so editor's one-shot pipeline handles it: the source is flushed to
the session `.md` before any LLM call, and the final output is
printed to stdout. `--todo` / `--context` / `--target-name` /
`--dump` are script-conditional flags, installed by editor's
`register_flags` hook.

For large dumps, raise `--max-tokens` (default 2048 is far too
small for a multi-file rewrite): e.g. `--max-tokens 32768`.
"""
NAME = "apply_todo"
DESCRIPTION = (
    "Apply a TODO/instruction file to a target file or project "
    "dump; print the fully rewritten result"
)

import re
import sys
from pathlib import Path


_FENCE = "`" * 3      # output-format markers and inner fences in
                      # the model's own reply
_TILDE = "~" * 4      # outer wrapping for all input text sent to
                      # the model — four tildes never appear in
                      # Python/JS/Markdown content, so nested
                      # ``` fences inside the input are safe


def register_flags(parser):
    parser.add_argument(
        "--todo", type=Path, required=True, metavar="PATH",
        help="instruction file describing the desired changes "
             "(e.g. thingToDo.txt)",
    )
    parser.add_argument(
        "--context", type=Path, action="append", default=[],
        metavar="PATH",
        help="additional context file the TODO references "
             "(repeatable)",
    )
    parser.add_argument(
        "--target-name", default=None, metavar="NAME",
        help="label used in the output header (default: basename "
             "of --file, or the daemon-turn label in daemon mode)",
    )
    parser.add_argument(
        "--dump", action="store_true",
        help="treat --file as a multi-file project dump "
             "(FILE i/N: <path> + fenced blocks) and emit only the "
             "files the TODO changes",
    )


def ctx_from_args(args):
    if getattr(args, "todo", None) is None:
        raise ValueError("apply_todo requires --todo <PATH>")
    todo_path = args.todo
    if not todo_path.exists():
        raise ValueError(f"--todo not found: {todo_path}")

    context = []
    for p in (getattr(args, "context", None) or []):
        if not p.exists():
            raise ValueError(f"--context not found: {p}")
        context.append({"path": str(p), "text": p.read_text()})

    target_name = getattr(args, "target_name", None)
    if target_name is None:
        f = getattr(args, "file", None)
        if f is not None:
            target_name = Path(f).name
        else:
            target_name = "output"  # daemon mode: overridden in build_prompt

    return {
        "todo_text": todo_path.read_text(),
        "todo_path": str(todo_path),
        "extra_context": context,
        "target_name": target_name,
        "dump_mode": bool(getattr(args, "dump", False)),
    }


# ---- prompt assembly ---------------------------------------------

def _wrap(text, fence):
    """Wrap `text` in `fence` on its own lines, stripping trailing
    whitespace so the closing fence sits flush."""
    return f"{fence}\n{text.rstrip()}\n{fence}"


_INSTRUCTION = (
    "You are a rewriting engine. You will receive:\n"
    "\n"
    "  1. A TODO / instructions file describing the desired changes.\n"
    "  2. (Optionally) one or more additional context documents the\n"
    "     TODO references.\n"
    "  3. The current content of the target.\n"
    "\n"
    "Your job: produce the COMPLETE rewritten target, with every TODO\n"
    "item applied. Do not summarise. Do not abbreviate. Do not use\n"
    "\"...\" or \"rest unchanged\". Print the entire content, top to\n"
    "bottom, inside one fenced block so it can be copy-pasted straight\n"
    "back.\n"
    "\n"
    "Rules:\n"
    "\n"
    "  - Read the TODO carefully. Apply only what it asks for; do not\n"
    "    invent extra changes.\n"
    "  - Preserve the original style, indentation, imports, docstrings,\n"
    "    comments, and ordering unless the TODO explicitly says to\n"
    "    change them.\n"
    "  - Where the TODO shows inline code snippets to add, splice them\n"
    "    into the matching location in the target rather than appending\n"
    "    them to the end.\n"
    "  - If a TODO item is already satisfied, leave that part as-is.\n"
    "  - If a TODO item is ambiguous or impossible given the target,\n"
    "    apply your best interpretation and add a single trailing\n"
    "    comment block marked `# TODO-AMBIGUITY:` explaining the call.\n"
    "  - Keep the same language as the target.\n"
    "\n"
    "Output format (exactly, no preamble, no closing summary):\n"
    "\n"
    "  ### file: <target-name>\n"
    "  __FENCE__<language>\n"
    "  <entire rewritten content>\n"
    "  __FENCE__\n"
    "\n"
    "If the TODO requires changes to more than one file, repeat the\n"
    "`### file:` block for each, using the path the TODO names.\n"
)


_DUMP_INSTRUCTION = (
    "You are a rewriting engine. You will receive:\n"
    "\n"
    "  1. A TODO / instructions file describing desired changes.\n"
    "  2. (Optionally) additional context documents the TODO\n"
    "     references.\n"
    "  3. A PROJECT DUMP: a bundle of files, each delimited by a\n"
    "     header of exactly this shape:\n"
    "\n"
    "       ======================================================================\n"
    "       FILE i/N: <path>\n"
    "       ======================================================================\n"
    "\n"
    "       __FENCE__<lang>\n"
    "       <entire file content>\n"
    "       __FENCE__\n"
    "\n"
    "   The target dump is wrapped in four tildes (~~~~) by this\n"
    "   prompt. The dump's inner fenced blocks never use tildes, so\n"
    "   the outer wrapper is unambiguous.\n"
    "\n"
    "Your job: apply the TODO to the dump's files and emit ONLY the\n"
    "files the TODO actually changes, each printed in full. Do not\n"
    "summarise. Do not abbreviate. Do not use \"...\" or \"rest\n"
    "unchanged\". Every file you emit must be complete, top to bottom.\n"
    "\n"
    "Rules:\n"
    "\n"
    "  - Read the TODO carefully. Apply only what it asks; do not\n"
    "    invent extra changes.\n"
    "  - Preserve style, indentation, imports, docstrings, comments,\n"
    "    and ordering unless the TODO explicitly says to change them.\n"
    "  - Where the TODO shows inline code snippets to add, splice\n"
    "    them into the matching location in the target file; do not\n"
    "    append them to the end of the file.\n"
    "  - If a TODO item is already satisfied in the dump, leave that\n"
    "    file out of your output.\n"
    "  - If the TODO explicitly names a file as UNTOUCHED (e.g. \"X,\n"
    "    Y, Z stay untouched\"), do not emit that file.\n"
    "  - If a TODO item is ambiguous, apply your best interpretation\n"
    "    and add a single trailing comment block marked\n"
    "    `# TODO-AMBIGUITY:` explaining the call.\n"
    "  - Keep the same language as the source.\n"
    "\n"
    "## Path resolution\n"
    "\n"
    "The TODO may reference files by a path that does not match any\n"
    "dump header verbatim (relative, absolute, pathless, differently\n"
    "prefixed, differently cased). Resolve each TODO file reference\n"
    "to a dump path using these rules, in order — stop at the first\n"
    "rule that yields a unique match:\n"
    "\n"
    "  1. Exact — TODO path == dump header path. Use it.\n"
    "  2. Basename — basename(TODO path) == basename(dump path),\n"
    "     case-insensitive. Handles pathless references, wrong\n"
    "     prefixes, and relative-vs-absolute mismatches.\n"
    "  3. Suffix — split both paths on '/'. If one is a trailing\n"
    "     suffix of the other (e.g. `b/c.py` vs `a/b/c.py`, or\n"
    "     `c.py` vs `a/b/c.py`), use it.\n"
    "  4. Unique-token — split basenames on `_`, `-`, `.`, and\n"
    "     CamelCase boundaries; ignore generic tokens (`js`, `ts`,\n"
    "     `py`, `src`, `lib`, `index`, `main`, `mod`, `util`,\n"
    "     `utils`, `test`, `spec`, `file`). If exactly one dump\n"
    "     file's remaining token set shares at least one token\n"
    "     with the TODO path's token set, use it. Last resort for\n"
    "     naming drift; do not use when a file at rules 1-3 matched.\n"
    "\n"
    "When NO rule matches, emit:\n"
    "\n"
    "    <!-- unresolved TODO path: X -->\n"
    "\n"
    "When multiple dump files tie at the same rule, emit a block for\n"
    "each, preceded by a single comment line:\n"
    "\n"
    "    <!-- ambiguous: TODO `X` matched multiple dump files -->\n"
    "\n"
    "Never invent a dump file. Never modify a file's content to fit\n"
    "a path — the path is the only thing you may guess about.\n"
    "\n"
    "## Output format (only changed files)\n"
    "\n"
    "For each dump file the TODO modifies, print:\n"
    "\n"
    "    ### file: <path-from-the-dump>\n"
    "    __FENCE__<language>\n"
    "    <entire new content>\n"
    "    __FENCE__\n"
    "\n"
    "Rules for the output:\n"
    "  - Use the DUMP's path (post-resolution), never the TODO's.\n"
    "  - Emit the full new content, top to bottom, inside the fence.\n"
    "  - Omit files the TODO leaves unchanged. Do not write \"other\n"
    "    files unchanged\" or \"unchanged files omitted\".\n"
    "  - Do not add a preamble, summary, or closing remarks.\n"
    "  - The first token of your reply must be `#` (the `### file:`\n"
    "    header) or `<!--` (an unresolved/ambiguous note).\n"
)


def _build_single_prompt(input_text, ctx):
    target_name = ctx.get("target_name") or "output"
    if target_name == "output" and ctx.get("turn_number"):
        title = ctx.get("chat_title") or "turn"
        target_name = f"{title}_turn_{ctx['turn_number']}"

    parts = [_INSTRUCTION.replace("__FENCE__", _FENCE), ""]

    parts.append(f"## 1. TODO ({ctx['todo_path']})")
    parts.append("")
    parts.append(ctx["todo_text"].rstrip())
    parts.append("")

    for i, c in enumerate(ctx.get("extra_context") or [], 1):
        parts.append(f"## {1 + i}. Context ({c['path']})")
        parts.append("")
        parts.append(_wrap(c["text"], _TILDE))
        parts.append("")

    n = 2 + len(ctx.get("extra_context") or [])
    parts.append(f"## {n}. Target ({target_name}) — current content")
    parts.append("")
    parts.append(_wrap(input_text, _TILDE))
    parts.append("")
    parts.append(
        f"Now emit the complete rewritten `{target_name}` as "
        f"instructed. Start with `### file: {target_name}` followed "
        f"by a fenced code block containing the entire content."
    )
    return "\n".join(parts)


def _build_dump_prompt(input_text, ctx):
    target_name = ctx.get("target_name") or "dump"
    if target_name == "output" and ctx.get("turn_number"):
        title = ctx.get("chat_title") or "turn"
        target_name = f"{title}_turn_{ctx['turn_number']}"

    instr = _DUMP_INSTRUCTION.replace("__FENCE__", _FENCE)

    parts = [instr, ""]

    parts.append(f"## 1. TODO ({ctx['todo_path']})")
    parts.append("")
    parts.append(ctx["todo_text"].rstrip())
    parts.append("")

    for i, c in enumerate(ctx.get("extra_context") or [], 1):
        parts.append(f"## {1 + i}. Context ({c['path']})")
        parts.append("")
        parts.append(_wrap(c["text"], _TILDE))
        parts.append("")

    n = 2 + len(ctx.get("extra_context") or [])
    parts.append(f"## {n}. Target dump ({target_name})")
    parts.append("")
    parts.append(_wrap(input_text, _TILDE))
    parts.append("")
    parts.append(
        "Now emit only the files the TODO changes, each as:\n"
        "\n"
        "  ### file: <path-from-dump>\n"
        "  " + _FENCE + "<language>\n"
        "  <full content>\n"
        "  " + _FENCE + "\n"
        "\n"
        "Resolve every TODO file reference to a dump path using the\n"
        "rules above. Do not include a preamble, summary, or\n"
        "closing remarks."
    )
    return "\n".join(parts)


def build_prompt(input_text, ctx):
    if ctx.get("dump_mode"):
        return _build_dump_prompt(input_text, ctx)
    return _build_single_prompt(input_text, ctx)


# ---- on_response --------------------------------------------------

_ABBREV_RE = re.compile(
    r"^\s*(?:\.\.\.|…|#\s*(?:\.\.\.|rest unchanged|etc\.))\s*$",
    re.MULTILINE,
)

_PREAMBLE_RE = re.compile(
    r"^\s*(?:Here(?:'s| is| are)|Below(?: is| are)|"
    r"Following(?: is| are)|Sure[,!]|Certainly[,!]|"
    r"Okay[,!]|Alright[,!]|I've|I have)\b",
    re.IGNORECASE,
)

_STRUCTURED_RE = re.compile(r"^###\s+file:|^<!--", re.MULTILINE)


def on_response(response, ctx):
    if not response:
        return response

    hits = _ABBREV_RE.findall(response)
    if hits:
        print(
            f"  [apply_todo] warning: response contains "
            f"{len(hits)} obvious abbreviation marker(s) — the "
            f"rewrite may be truncated. See "
            f"{ctx.get('session_dir', '?')}",
            file=sys.stderr,
        )

    if _PREAMBLE_RE.match(response):
        first = response.lstrip().splitlines()[0][:80]
        print(
            f"  [apply_todo] warning: response starts with a "
            f"preamble ({first!r}) — the model ignored the "
            f"no-preamble rule. Inspect before pasting.",
            file=sys.stderr,
        )
    elif not _STRUCTURED_RE.search(response):
        print(
            f"  [apply_todo] warning: response contains no "
            f"`### file:` blocks and no `<!--` notes — the model "
            f"may have emitted prose instead of the expected "
            f"structure.",
            file=sys.stderr,
        )

    return response
