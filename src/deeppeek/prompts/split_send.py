"""`deeppeek prompt split_send` — auto-detecting dispatcher.

PURPOSE
=======
Single entry point for the three split-and-send pipelines:

    split_send_dumps.py         — dump.py-generated files
    split_send_conversation.py  — markdown conversations
    split_send_diff.py          — unified diffs

The user passes one FILE (or cds into an existing workspace and
omits it) and this dispatcher:

  1. Detects the input's kind from its content.
  2. Warns about flags that don't apply to the detected kind.
  3. Calls the matching sibling's `run()` in-process with a
     reconstructed Namespace.

The three explicit subcommands remain registered and callable —
this dispatcher is a convenience wrapper, not a replacement.

DETECTION
=========
Detection reads the first 64 KiB of the input and applies these
rules in order (all of the discriminating markers appear near the
top of a file in practice):

    diff           a line starting with `diff --git ` (git format),
                   OR the `--- ` / `+++ ` / `@@ ` triple at three
                   consecutive line starts (diff -u format).

    dump           a 70-character `=====…` banner AND either a
                   `FILE i/N: ` line or a `DIRECTORY TREE` marker
                   (the dump.py format).

    conversation   a line matching `^## (User|Assistant)\\s*$`
                   (the conversation format).

If content-based detection fails, the extension is used as a hint
(`.diff` / `.patch` → diff).  Otherwise the dispatcher prints a
clear error listing the supported formats.

WORKSPACE MODE
==============
When FILE is omitted and a workspace is detected (either via
`--workspace DIR` or the cwd containing `progress.json` plus
`<stem>_part<i>of<N>.<ext>` files), the dispatcher cannot sniff the
original file's content directly.  It falls back to:

  1. `progress.json`'s `input_path` field — if that file still
     exists, detection runs against it.
  2. The first part file's content — every part carries the same
     top-of-file markers as its source (dump parts start with the
     `=====…` banner, diff parts start with `diff --git `, and
     conversation parts usually contain at least one speaker
     header).
  3. Default to the dumps splitter (the most common workspace
     source) with a warning.

FLAG FORWARDING
===============
The dispatcher accepts the union of all three siblings' flags and
forwards them verbatim.  The only exception is `--target-lines`,
which is dumps-only.  When the detected kind is not a dump, the
flag is dropped with a warning; the sibling never sees it.

All other flags are universal across the three siblings, so
forwarding is unconditional.

EXIT CODES
==========
Forwarded verbatim from the selected sibling:

    0  success (or --hold-last prepared cleanly)
    1  infrastructure failure (connection, bind, split)
    2  at least one part failed (after retries)
    3  argument error (including detection failure)

USAGE
=====

    deeppeek prompt split_send /path/to/file.md
       → auto-detects and dispatches

    deeppeek prompt split_send file.md -n 9
       → flags forwarded to the selected sibling

    deeppeek prompt split_send file.txt --max-part-bytes 200000
    deeppeek prompt split_send file.md --hold-last
    deeppeek prompt split_send file.md --dry-run
    deeppeek prompt split_send file.diff --use-watch

    deeppeek prompt split_send file.md --kind dumps
       → override auto-detection

    cd /tmp/deeppeek_split_send_dumps_xxxxxxxx
    deeppeek prompt split_send --resume_index_at 4
       → uses progress.json's input_path to detect kind
"""

from __future__ import annotations

import argparse
import importlib
import json
import re
import sys
from pathlib import Path


# ---------------------------------------------------------------------------
# Constants — must stay in sync with the three siblings.  Duplicated here
# rather than imported so the dispatcher can be read in isolation; each is
# a stable public constant in its sibling module.
# ---------------------------------------------------------------------------

DEFAULT_PROMPT_TEMPLATE = "this is part {i}/{n}, {ack}"
PROGRESS_FILE_NAME = "progress.json"

# Detection markers.
_DUMP_BANNER   = "=" * 70
_DUMP_FILE_RE  = re.compile(r"^FILE \d+/\d+: ", re.MULTILINE)
_CONV_HEADER_RE = re.compile(r"^## (?:User|Assistant)\s*$", re.MULTILINE)

_DETECT_SAMPLE_BYTES = 64 * 1024

# Kind → sibling module name.  `dumps` (plural) matches the module
# name; `conversation` and `diff` are singular for both.
_KIND_TO_MODULE = {
    "dumps":        "split_send_dumps",
    "conversation": "split_send_conversation",
    "diff":         "split_send_diff",
}


# ---------------------------------------------------------------------------
# Content detection
# ---------------------------------------------------------------------------

def _detect_kind(path: Path) -> str | None:
    """Return 'dumps', 'conversation', 'diff', or None if undetectable.

    Reads at most `_DETECT_SAMPLE_BYTES` bytes; all discriminating
    markers appear near the top of their respective file formats.

    Uses `errors="replace"` so binary-ish input doesn't crash the
    sniffer — we only care about ASCII markers at line starts.
    """
    try:
        with path.open("r", encoding="utf-8", errors="replace") as f:
            head = f.read(_DETECT_SAMPLE_BYTES)
    except OSError:
        return None
    if not head:
        return None

    lines = head.splitlines()

    # ---- diff ----
    # git format: `diff --git ` at a line start.  Very distinctive.
    # diff -u format: `--- ` / `+++ ` / `@@ ` at consecutive line
    # starts.  The triple requirement keeps a stray `--- note` in a
    # conversation from being mistaken for a header.
    for i, line in enumerate(lines):
        if line.startswith("diff --git "):
            return "diff"
        if (line.startswith("--- ")
                and i + 2 < len(lines)
                and lines[i + 1].startswith("+++ ")
                and lines[i + 2].startswith("@@ ")):
            return "diff"

    # ---- dump ----
    # 70-char `=` banner + either a `FILE i/N: ` line or a
    # `DIRECTORY TREE` marker.  Both markers are dump.py-specific.
    if _DUMP_BANNER in head and (
        _DUMP_FILE_RE.search(head) or "DIRECTORY TREE" in head
    ):
        return "dumps"

    # ---- conversation ----
    # `## User` / `## Assistant` at line starts.  Non-greedy because
    # the header may be followed by trailing whitespace or nothing.
    if _CONV_HEADER_RE.search(head):
        return "conversation"

    return None


# ---------------------------------------------------------------------------
# Kind resolution (content → progress.json fallback → part file → default)
# ---------------------------------------------------------------------------

def _workspace_from_args_or_cwd(args: argparse.Namespace) -> Path | None:
    """Return the workspace directory, or None.

    Prefers `--workspace DIR` when it's a directory.  Otherwise,
    checks the cwd for the workspace signature (progress.json + at
    least one `<stem>_part<i>of<N>.<ext>` file).
    """
    if args.workspace is not None and args.workspace.is_dir():
        return args.workspace
    cwd = Path.cwd()
    if not (cwd / PROGRESS_FILE_NAME).is_file():
        return None
    for p in cwd.iterdir():
        if p.is_file() and "_part" in p.stem:
            return cwd
    return None


def _kind_from_progress(ws: Path) -> str | None:
    """Read `input_path` from `ws/progress.json` and detect from it."""
    prog = ws / PROGRESS_FILE_NAME
    if not prog.is_file():
        return None
    try:
        data = json.loads(prog.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    input_path = data.get("input_path", "")
    if not input_path:
        return None
    p = Path(input_path)
    if not p.is_file():
        return None
    return _detect_kind(p)


def _kind_from_first_part(ws: Path) -> str | None:
    """Sample the first part file in `ws` and detect from it.

    Every part carries the same top-of-file markers as its source:
    dump parts start with the `=====…` banner, diff parts start with
    `diff --git `, and conversation parts usually contain at least
    one speaker header within their first 64 KiB.
    """
    for p in sorted(ws.iterdir()):
        if p.is_file() and "_part" in p.stem:
            return _detect_kind(p)
    return None


def _resolve_kind(args: argparse.Namespace) -> str:
    """Return 'dumps', 'conversation', or 'diff'.

    Detection priority:
      1. Content of the positional FILE, if given and readable.
      2. Extension hint for the FILE (.diff / .patch → diff).
      3. Content of the workspace's `progress.json` `input_path`.
      4. Content of the workspace's first part file.
      5. Default to 'dumps' with a warning.

    Never raises — always returns one of the three known kinds so
    the caller can unconditionally dispatch.
    """
    # ---- 1: explicit FILE ----
    if args.file is not None and args.file.is_file():
        kind = _detect_kind(args.file)
        if kind is not None:
            return kind

        # ---- 2: extension hint ----
        ext = args.file.suffix.lower()
        if ext in (".diff", ".patch"):
            print(
                f"[dispatch] {args.file.name}: content detection "
                f"failed, extension {ext!r} hints diff",
                file=sys.stderr,
            )
            return "diff"

    # ---- 3 + 4: workspace fallbacks ----
    ws = _workspace_from_args_or_cwd(args)
    if ws is not None:
        kind = _kind_from_progress(ws)
        if kind is not None:
            print(
                f"[dispatch] {ws.name}: detected kind from "
                f"progress.json input_path",
                file=sys.stderr,
            )
            return kind

        kind = _kind_from_first_part(ws)
        if kind is not None:
            print(
                f"[dispatch] {ws.name}: detected kind from "
                f"first part file",
                file=sys.stderr,
            )
            return kind

    # ---- 5: default ----
    print(
        "warning: could not determine file type from content, "
        "extension, or workspace; defaulting to dumps splitter.  "
        "Pass --kind {dumps,conversation,diff} to override.",
        file=sys.stderr,
    )
    return "dumps"


# ---------------------------------------------------------------------------
# Sibling import
# ---------------------------------------------------------------------------

def _load_sibling(module_name: str):
    """Import a sibling `split_send_*` subcommand module lazily.

    Lazy so a broken optional sibling (say, a partial install) doesn't
    break `split_send --help`.  Raises ImportError with a helpful
    message on failure.
    """
    pkg = __package__
    dotted = f"{pkg}.{module_name}" if pkg else module_name
    try:
        return importlib.import_module(dotted)
    except ImportError as e:
        raise ImportError(
            f"cannot import {dotted}: {e}\n"
            f"  this subcommand requires the deeppeek source checkout "
            f"(or a complete pipx install); reinstall with "
            f"`pipx install --editable /path/to/deeppeek --force`"
        ) from e


# ---------------------------------------------------------------------------
# Sibling-args construction
# ---------------------------------------------------------------------------

def _build_sibling_args(
    args: argparse.Namespace, kind: str,
) -> argparse.Namespace:
    """Reconstruct the Namespace the sibling's `run()` expects.

    All fields are present (we registered the union).  The only
    cross-kind adjustment is `--target-lines`, which is dumps-only:
    for conversation/diff we warn and clear it so the flag never
    influences the sibling (which doesn't reference it — the clear
    is for clarity, not correctness).
    """
    sib = argparse.Namespace(**vars(args))
    if kind != "dumps" and sib.target_lines is not None:
        print(
            f"  warning: --target-lines is only supported by the "
            f"dumps splitter; ignoring for {kind}",
            file=sys.stderr,
        )
        sib.target_lines = None
    return sib


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def run(args: argparse.Namespace) -> int:
    # ---- resolve the kind ----
    if args.kind is not None:
        kind = args.kind
        print(
            f"[dispatch] kind forced via --kind: {kind}",
            file=sys.stderr,
        )
    else:
        kind = _resolve_kind(args)

    module_name = _KIND_TO_MODULE[kind]
    target_name = (
        args.file.name if args.file is not None else "(workspace)"
    )
    print(
        f"[dispatch] {target_name} → {kind} splitter "
        f"({module_name})",
        file=sys.stderr,
    )

    # ---- load the sibling ----
    try:
        module = _load_sibling(module_name)
    except ImportError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1

    # ---- build the sibling's Namespace and invoke ----
    sib_args = _build_sibling_args(args, kind)
    return module.run(sib_args)


# ---------------------------------------------------------------------------
# argparse — union of all three siblings' flags
# ---------------------------------------------------------------------------

def register(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser(
        "split_send",
        help="Auto-detect the input file's format (dump / conversation "
             "/ diff) and dispatch to split_send_dumps, "
             "split_send_conversation, or split_send_diff.  All flags "
             "are forwarded to the selected sibling.  When run from "
             "inside an existing split_send workspace, FILE may be "
             "omitted and the workspace's parts are used directly.",
    )

    # ---- positional ----
    p.add_argument(
        "file", type=Path, nargs="?", default=None, metavar="FILE",
        help="input file to split and send.  Optional when run from "
             "inside a split_send workspace (or with --workspace "
             "pointing at one) — in that case the workspace's "
             "existing parts are used and the split step is skipped.",
    )

    # ---- dispatcher-specific ----
    p.add_argument(
        "--kind", choices=["dumps", "conversation", "diff"],
        default=None, metavar="{dumps,conversation,diff}",
        help="skip auto-detection and force a specific splitter.  "
             "Useful when the file's content is ambiguous or the "
             "detector misidentifies it.",
    )

    # ---- split-mode flags (union across all three siblings) ----
    mode_group = p.add_mutually_exclusive_group()
    mode_group.add_argument(
        "-n", "--parts", type=int, default=None, metavar="N",
        help="explicit number of parts (overrides fit mode).",
    )
    mode_group.add_argument(
        "--target-lines", type=int, default=None, metavar="L",
        help="target L lines per part.  DUMPS ONLY — silently ignored "
             "(with a warning) when the detected kind is conversation "
             "or diff.",
    )
    mode_group.add_argument(
        "--max-part-bytes", type=int, default=None, metavar="N",
        help="fit mode with a custom byte limit.  Default: the "
             "DEFAULT_MAX_PART_BYTES constant in each sibling's split "
             "script (120 KiB).",
    )

    # ---- composer-text template ----
    p.add_argument(
        "-t", "--text-template", default=DEFAULT_PROMPT_TEMPLATE,
        metavar="STR",
        help=f"composer text per part.  Available placeholders: "
             f"{{i}}, {{n}}, {{name}}, {{ack}}.  {{ack}} is a short "
             f"'Roger' acknowledgment phrase randomised per part.  "
             f"(default: {DEFAULT_PROMPT_TEMPLATE!r})",
    )

    # ---- target tab / workspace ----
    p.add_argument(
        "--tab-id", type=int, default=None, metavar="N",
        help="pin to this tab id instead of auto-discovering.",
    )
    p.add_argument(
        "--workspace", type=Path, default=None,
        help="directory for the split parts and progress.json.  When "
             "FILE is also given, the parts are written there.  When "
             "FILE is omitted, the directory must already be a "
             "split_send workspace and its existing parts are used "
             "instead of re-splitting.",
    )

    # ---- resume ----
    p.add_argument(
        "--resume_index_at", nargs="?", const=0, default=None, type=int,
        metavar="N",
        help="Without N: skip parts already marked completed in "
             "progress.json.  With N>=1: start at part N — parts "
             "1..N-1 are skipped unconditionally.  In either mode, if "
             "the cwd (or --workspace DIR) is an existing workspace, "
             "FILE may be omitted.",
    )

    # ---- reply detection ----
    p.add_argument(
        "--reply-timeout", type=float, default=60.0, metavar="SECONDS",
        help="max wait for the assistant's reply to appear in the "
             "DOM (default: 60).",
    )
    p.add_argument(
        "--min-reply-chars", type=int, default=1, metavar="N",
        help="minimum reply length before next part is sent "
             "(default: 1).",
    )
    p.add_argument(
        "--use-watch", action="store_true",
        help="use the full watch flow (Stop button + API extraction) "
             "instead of wait-for-reply.",
    )
    p.add_argument(
        "--enter-attempts", type=int, default=5, metavar="N",
        help="how many times doEnter presses Enter before giving up "
             "(default: 5).",
    )

    # ---- retries ----
    p.add_argument(
        "--retries", type=int, default=1, metavar="N",
        help="pipeline-level retries on failure (default: 1).",
    )
    p.add_argument(
        "--continue-on-error", action="store_true",
        help="continue sending subsequent parts after a failure.",
    )
    p.add_argument(
        "--no-wait", action="store_true",
        help="skip the reply-wait step entirely.",
    )
    p.add_argument(
        "--hold-last", action="store_true",
        help="prepare every part as usual, but for the final part "
             "stop after attach + type — do NOT press Enter.  The "
             "last part sits in the composer ready to be sent "
             "manually.  Counts as success.",
    )

    # ---- upload ----
    p.add_argument(
        "--upload-timeout", type=float, default=30.0, metavar="SECONDS",
        help="max wait for a file chip to finish uploading "
             "(default: 30).",
    )
    p.add_argument(
        "--upload-min-wait", type=float, default=0.5, metavar="SECONDS",
        help="minimum wait after a chip appears (default: 0.5).",
    )

    # ---- connection / timeouts ----
    p.add_argument(
        "--port", type=int, default=8765,
        help="SSE port (default: 8765)",
    )
    p.add_argument(
        "--connect-timeout", type=float, default=120.0,
        help="initial extension-connection timeout (default: 120)",
    )
    p.add_argument(
        "--bind-timeout", type=float, default=30.0,
        help="timeout for bind-tab / bind-composer (default: 30)",
    )
    p.add_argument(
        "--attach-timeout", type=float, default=60.0,
        help="per-event timeout for clear / type / enter "
             "(default: 60).",
    )
    p.add_argument(
        "--watch-timeout", type=float, default=300.0,
        help="max wait per part when --use-watch is set "
             "(default: 300).",
    )
    p.add_argument(
        "--ready-timeout", type=float, default=30.0,
        help="how long to poll for composer readiness (default: 30).",
    )
    p.add_argument(
        "--ready-poll", type=float, default=0.2,
        help="polling interval for the readiness probe "
             "(default: 0.2).",
    )
    p.add_argument(
        "--split-timeout", type=float, default=300.0,
        help="timeout for the underlying split script (default: 300)",
    )
    p.add_argument(
        "--gap", type=float, default=0.0,
        help="minimum seconds between parts after readiness settles "
             "(default: 0.0).",
    )

    # ---- dry-run ----
    p.add_argument(
        "--dry-run", action="store_true",
        help="split (or use existing parts) but don't send; print the "
             "plan — with `(SKIP)` markers for resume-skipped parts "
             "and `(HELD)` for the last part under --hold-last — and "
             "exit.",
    )

    p.set_defaults(func=run)
