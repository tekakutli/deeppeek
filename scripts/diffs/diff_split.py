#!/usr/bin/env python3
"""diff_split — split a unified diff into size-bounded parts.

Hierarchy of split points (least-destructive first):

  1. File boundaries.  `diff --git a/foo b/bar` headers (git format)
     or `--- a/foo` lines (diff -u format).  Splitting between files
     is always safe: each part is a self-contained diff for a subset
     of files.

  2. Hunk boundaries.  `@@ -x,y +a,b @@` headers within a file.
     Each part that starts mid-file carries that file's header
     (diff/index/---/+++ lines) so the reader knows which file it's
     looking at.

  3. Change-block boundaries.  Within a hunk, a "change-block" is a
     contiguous run of `+`/`-` lines (a single add/delete, or a
     multi-line replacement).  Context lines (` `) between blocks are
     the natural split point; we split at the middle of a context run
     so both sides keep some context.

  4. Line boundaries.  If a hunk is one giant change-block with no
     interior context run (e.g. a minified bundle's one-line diff),
     split at line boundaries.  This separates a multi-line addition
     from itself — acceptable but lossy: the reader sees two hunks
     where there was one.

  5. Character boundaries.  A single line so long it exceeds the
     limit on its own (base64 blob, minified JS).  We do NOT split
     these — the whole line goes in one part even if it exceeds the
     limit.  Rationale: a split line is no longer a valid diff line,
     and the consumer (an LLM reading a file chip) can handle an
     occasional oversized part.  We log a warning.

Hunk header offsets are recomputed when a hunk is split, so each
sub-hunk is a valid standalone diff: `@@ -x,y +a,b @@` correctly
describes that sub-hunk's body, and a downstream tool can apply it
independently.  `\\ No newline at end of file` markers stay attached
to the line they annotate — the split point is never placed between
such a marker and its preceding line.

Default limit: 122880 bytes (120 KiB, matching dumps_split.py and
conversation_split.py).

ROBUSTNESS PARITY WITH conversation_split.py
============================================
  · `-o/--output-dir` is OPTIONAL (defaults to the input's parent
    directory), matching conversation_split.py.  split_send_diff.py
    always passes `-o`, so this remains backward compatible.
  · `--dry-run` prints the plan without writing files.
  · `--max-part-bytes` must be >= 2 (matching conversation_split.py).
  · `--parts` must be >= 1.
  · Empty input and unparseable input produce clear errors.
  · Oversized parts (unsplittable single lines) trigger an up-front
    warning listing their indices, plus a per-part note.
  · Output filenames use the input's suffix, so `diff.txt` →
    `diff_part1of3.txt`.  The `_part<i>of<N>` marker in the stem is
    what `split_send_diff.py`'s workspace detector keys on.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path


DEFAULT_MAX_PART_BYTES = 120 * 1024  # 120 KiB, matching the siblings

# `@@ -<os>[,<oc>] +<ns>[,<nc>] @@<context>` — the counts default to
# 1 when omitted (unified-diff spec); 0 must be explicit.
_HUNK_HEADER_RE = re.compile(
    r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(.*)$"
)


# ---------------------------------------------------------------------------
# Hunk header parsing / formatting
# ---------------------------------------------------------------------------

def parse_hunk_header(line: str) -> dict | None:
    """Parse an `@@` line into its numeric fields.

    Returns None when the header doesn't match the unified-diff
    grammar; callers treat that as "cannot split this hunk".
    """
    m = _HUNK_HEADER_RE.match(line)
    if not m:
        return None
    return {
        "old_start": int(m.group(1)),
        "old_count": int(m.group(2)) if m.group(2) is not None else 1,
        "new_start": int(m.group(3)),
        "new_count": int(m.group(4)) if m.group(4) is not None else 1,
        "context":   m.group(5) or "",
    }


def format_hunk_header(h: dict) -> str:
    return (
        f"@@ -{h['old_start']},{h['old_count']} "
        f"+{h['new_start']},{h['new_count']} @@{h['context']}"
    )


def hunk_to_bytes(hunk: dict) -> bytes:
    header = (hunk["header"].encode("utf-8", errors="surrogateescape")
              + b"\n")
    return header + b"".join(hunk["body"])


# ---------------------------------------------------------------------------
# Diff parsing (file / hunk structure)
# ---------------------------------------------------------------------------

def parse_diff(text: bytes) -> list[dict]:
    """Split raw diff bytes into a list of file blocks.

    Each file block: {"header_bytes": bytes, "hunks": [hunk, ...]}.
    Each hunk: {"header": str, "body": [bytes, ...]}.

    Two formats are recognised:
      · git format — file boundaries are `diff --git ` lines.
      · plain `diff -u` — file boundaries are `--- `/`+++ `/`@@ `
        triples.  (A deletion of a line starting with `-- ` followed
        by an addition of a line starting with `++ ` followed by a
        new hunk header could false-positive as a file boundary.
        This requires an exact three-line coincidence inside a hunk
        and is vanishingly rare; use git format for full safety.)
    """
    lines = text.splitlines(keepends=True)
    if any(l.startswith(b"diff --git ") for l in lines):
        return _parse_git_diff(lines)
    return _parse_unified_diff(lines)


def _parse_git_diff(lines: list[bytes]) -> list[dict]:
    files: list[dict] = []
    current_header: list[bytes] = []
    current_hunks: list[dict] = []
    current_hunk: dict | None = None

    def flush_hunk() -> None:
        nonlocal current_hunk
        if current_hunk is not None:
            current_hunks.append(current_hunk)
            current_hunk = None

    def flush_file() -> None:
        nonlocal current_header, current_hunks
        if current_header or current_hunks:
            files.append({
                "header_bytes": b"".join(current_header),
                "hunks": current_hunks,
            })
            current_header = []
            current_hunks = []

    for line in lines:
        if line.startswith(b"diff --git "):
            flush_hunk()
            flush_file()
            current_header.append(line)
        elif line.startswith(b"@@ "):
            flush_hunk()
            header_str = line.rstrip(b"\r\n").decode(
                "utf-8", errors="surrogateescape")
            current_hunk = {"header": header_str, "body": []}
        elif current_hunk is not None:
            current_hunk["body"].append(line)
        else:
            current_header.append(line)

    flush_hunk()
    flush_file()
    return files


def _parse_unified_diff(lines: list[bytes]) -> list[dict]:
    files: list[dict] = []
    current_header: list[bytes] = []
    current_hunks: list[dict] = []
    current_hunk: dict | None = None

    def flush_hunk() -> None:
        nonlocal current_hunk
        if current_hunk is not None:
            current_hunks.append(current_hunk)
            current_hunk = None

    def flush_file() -> None:
        nonlocal current_header, current_hunks
        if current_header or current_hunks:
            files.append({
                "header_bytes": b"".join(current_header),
                "hunks": current_hunks,
            })
            current_header = []
            current_hunks = []

    i, n = 0, len(lines)
    while i < n:
        line = lines[i]
        if (line.startswith(b"--- ")
                and i + 2 < n
                and lines[i + 1].startswith(b"+++ ")
                and lines[i + 2].startswith(b"@@ ")):
            flush_hunk()
            flush_file()
            current_header.append(line)
            current_header.append(lines[i + 1])
            i += 2
        elif line.startswith(b"@@ "):
            flush_hunk()
            header_str = line.rstrip(b"\r\n").decode(
                "utf-8", errors="surrogateescape")
            current_hunk = {"header": header_str, "body": []}
            i += 1
        elif current_hunk is not None:
            current_hunk["body"].append(line)
            i += 1
        else:
            current_header.append(line)
            i += 1

    flush_hunk()
    flush_file()
    return files


# ---------------------------------------------------------------------------
# Hunk splitting
# ---------------------------------------------------------------------------

def _count_old(lines: list[bytes]) -> int:
    return sum(1 for l in lines if l[0:1] in (b" ", b"-"))


def _count_new(lines: list[bytes]) -> int:
    return sum(1 for l in lines if l[0:1] in (b" ", b"+"))


def split_hunk_at(hunk: dict, k: int) -> tuple[dict, dict] | None:
    """Split hunk's body at index k; recompute both headers.

    Returns None when the header can't be parsed (the hunk is then
    treated as unsplittable).
    """
    header = parse_hunk_header(hunk["header"])
    if header is None:
        return None
    body = hunk["body"]
    left_body, right_body = body[:k], body[k:]

    old_delta = _count_old(left_body)
    new_delta = _count_new(left_body)

    left_header = {
        **header,
        "old_count": old_delta,
        "new_count": new_delta,
    }
    right_header = {
        **header,
        "old_start": header["old_start"] + old_delta,
        "new_start": header["new_start"] + new_delta,
        "old_count": header["old_count"] - old_delta,
        "new_count": header["new_count"] - new_delta,
    }
    return (
        {"header": format_hunk_header(left_header), "body": left_body},
        {"header": format_hunk_header(right_header), "body": right_body},
    )


def find_context_split_point(hunk: dict) -> int | None:
    """Find the body index at which to split, at a context-run boundary.

    Returns the 0-based body index where the right sub-hunk should
    start, or None if no interior context run of >= 2 lines exists.
    """
    body = hunk["body"]
    n = len(body)
    if n < 3:
        return None

    runs: list[tuple[int, int]] = []
    i = 0
    while i < n:
        if body[i][0:1] == b" ":
            j = i
            while j < n and body[j][0:1] == b" ":
                j += 1
            runs.append((i, j))
            i = j
        else:
            i += 1

    # Interior runs only (not touching start/end) with >= 2 lines, so
    # both sides keep at least one context line.
    candidates = [(s, e) for (s, e) in runs
                  if s > 0 and e < n and (e - s) >= 2]
    if not candidates:
        return None

    mid = n // 2
    best = min(candidates, key=lambda r: abs((r[0] + r[1]) // 2 - mid))
    return (best[0] + best[1]) // 2


def _adjust_split_point(body: list[bytes], mid: int) -> int:
    """Nudge `mid` so a split never separates a
    `\\ No newline at end of file` marker from the line it annotates.

    The marker is a metadata line that describes the line immediately
    before it (`-old last`, `+new last`, or a context line).  A split
    between them produces two sub-hunks where one ends with a change
    and the other opens with a naked marker — semantically broken.

    Walks backward as long as `body[mid]` is a marker.  At most one
    marker per line, so this loop runs at most once in practice.
    If the walk would put `mid` at 0, returns 0 (caller treats as
    "can't split here").
    """
    while 0 < mid < len(body) and body[mid][0:1] == b"\\":
        mid -= 1
    return mid


def expand_hunk(hunk: dict, limit: int) -> list[bytes]:
    """Return hunk as a list of bytes units, each <= limit (best effort).

    Recurses: if the hunk fits, done.  Else try a context split; if
    none, fall back to a line-boundary split.  The deepest unit (a
    single line + its header) is the indivisible case — if it's still
    over limit, we accept the oversized unit rather than mangle the
    line.
    """
    whole = hunk_to_bytes(hunk)
    if len(whole) <= limit:
        return [whole]

    k = find_context_split_point(hunk)
    if k is not None:
        pair = split_hunk_at(hunk, k)
        if pair is not None:
            left, right = pair
            return expand_hunk(left, limit) + expand_hunk(right, limit)

    body = hunk["body"]
    if len(body) <= 1:
        return [whole]

    mid = len(body) // 2
    mid = _adjust_split_point(body, mid)
    if mid <= 0 or mid >= len(body):
        return [whole]

    pair = split_hunk_at(hunk, mid)
    if pair is None:
        return [whole]
    left, right = pair
    return expand_hunk(left, limit) + expand_hunk(right, limit)


# ---------------------------------------------------------------------------
# File-level expansion (which file each unit came from, for header repeat)
# ---------------------------------------------------------------------------

def expand_file(fb: dict, fi: int, limit: int
                ) -> list[tuple[int | None, bytes]]:
    """Return [(fi, unit_bytes)] — units of the file's content.

    For files with hunks, units are hunk content WITHOUT the file
    header; the header is prepended lazily by `pack` (once per file
    per part).  For header-only files (binary / rename / mode-only),
    the single unit IS the header, tagged with fi=None so `pack`
    knows not to prepend.
    """
    if not fb["hunks"]:
        return [(None, fb["header_bytes"])]

    units: list[tuple[int | None, bytes]] = []
    for hunk in fb["hunks"]:
        for u in expand_hunk(hunk, limit):
            units.append((fi, u))
    return units


# ---------------------------------------------------------------------------
# Greedy packing with per-file header insertion
# ---------------------------------------------------------------------------

def pack(files: list[dict], units: list[tuple[int | None, bytes]],
         limit: int) -> list[bytes]:
    parts: list[bytes] = []
    current = b""
    seen_files: set[int] = set()

    for fi, unit in units:
        header = b""
        if fi is not None and fi not in seen_files:
            header = files[fi]["header_bytes"]

        needed = len(header) + len(unit)
        if current and len(current) + needed > limit:
            parts.append(current)
            current = b""
            seen_files = set()
            if fi is not None:
                header = files[fi]["header_bytes"]

        current += header + unit
        if fi is not None:
            seen_files.add(fi)

    if current:
        parts.append(current)
    return parts


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main() -> int:
    p = argparse.ArgumentParser(
        prog="diff_split.py",
        description=(
            "Split a unified diff into size-bounded parts, preserving "
            "semantic units.  Hierarchy: file -> hunk -> change-block "
            "-> line.  A single line is never split, even if it alone "
            "exceeds the limit (warning printed).  Output filenames "
            "use the input's suffix; the `_part<i>of<N>` stem marker "
            "is what split_send_diff.py's workspace detector keys on."
        ),
    )
    p.add_argument("input", type=Path, metavar="INPUT",
                   help="diff file to split")
    p.add_argument(
        "-o", "--output-dir", type=Path, default=None, metavar="DIR",
        help="directory for the part files (default: alongside INPUT)",
    )
    mode_group = p.add_mutually_exclusive_group()
    mode_group.add_argument(
        "-n", "--parts", type=int, default=None, metavar="N",
        help="target number of parts.  Effective limit = "
             "total_bytes/N, capped at the hard limit.",
    )
    mode_group.add_argument(
        "--max-part-bytes", type=int, default=None, metavar="N",
        help=f"hard byte limit per part (default: "
             f"{DEFAULT_MAX_PART_BYTES:,}).",
    )
    p.add_argument(
        "--dry-run", action="store_true",
        help="print the proposed partition but don't write any files",
    )
    args = p.parse_args()

    # ---- argument validation (parity with conversation_split.py) ----
    if args.parts is not None and args.parts < 1:
        print("error: --parts must be >= 1", file=sys.stderr)
        return 1
    if args.max_part_bytes is not None and args.max_part_bytes < 2:
        print("error: --max-part-bytes must be >= 2", file=sys.stderr)
        return 1

    # ---- read input ----
    try:
        text_bytes = args.input.read_bytes()
    except OSError as e:
        print(f"error: cannot read {args.input}: {e}", file=sys.stderr)
        return 1
    total = len(text_bytes)
    if total == 0:
        print(f"error: {args.input} is empty", file=sys.stderr)
        return 1

    # ---- resolve limit ----
    if args.parts is not None:
        limit = max(2, min(total // args.parts, DEFAULT_MAX_PART_BYTES))
    elif args.max_part_bytes is not None:
        limit = args.max_part_bytes
    else:
        limit = DEFAULT_MAX_PART_BYTES

    # ---- parse ----
    files = parse_diff(text_bytes)
    if not files:
        print(f"error: no diff content recognised in {args.input}",
              file=sys.stderr)
        return 1

    # ---- expand + pack ----
    units: list[tuple[int | None, bytes]] = []
    for fi, fb in enumerate(files):
        units.extend(expand_file(fb, fi, limit))

    parts = pack(files, units, limit)
    n = len(parts)

    # ---- report ----
    stem = args.input.stem
    suffix = args.input.suffix
    out_dir = (args.output_dir if args.output_dir is not None
               else args.input.parent)

    oversized = [i for i, part in enumerate(parts, 1)
                 if len(part) > limit]
    if oversized:
        preview = oversized[:5]
        more = " ..." if len(oversized) > 5 else ""
        print(
            f"warning: {len(oversized)} part(s) exceed {limit:,} "
            f"bytes: indices {preview}{more} "
            f"(unsplittable single line)",
            file=sys.stderr,
        )

    print(
        f"split {args.input.name} ({total:,} bytes) into {n} part(s) "
        f"[limit: <= {limit:,} bytes]",
        file=sys.stderr,
    )

    def _report(part: bytes, out_path: Path, idx: int) -> None:
        pct = 100.0 * len(part) / max(total, 1)
        note = ("  <-- oversized (unsplittable line)"
                if idx in oversized else "")
        print(f"  {out_path.name}: {len(part):,} bytes "
              f"({pct:.1f}%){note}", file=sys.stderr)

    if args.dry_run:
        for i, part in enumerate(parts, 1):
            name = f"{stem}_part{i}of{n}{suffix}"
            out_path = out_dir / name
            _report(part, out_path, i)
        print("[dry run — no files written]", file=sys.stderr)
        return 0

    try:
        out_dir.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        print(f"error: cannot create {out_dir}: {e}", file=sys.stderr)
        return 1

    for i, part in enumerate(parts, 1):
        name = f"{stem}_part{i}of{n}{suffix}"
        out_path = out_dir / name
        try:
            out_path.write_bytes(part)
        except OSError as e:
            print(f"error: cannot write {out_path}: {e}",
                  file=sys.stderr)
            return 1
        _report(part, out_path, i)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
