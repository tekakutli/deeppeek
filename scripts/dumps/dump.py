#!/usr/bin/env python3
"""
Dump files (filtered by extension) into a single markdown file.

Usage:
    dump.py [-a AFFIX] [-r] [-t] [-O OFFSET] [-o PATH] [--exclude-file PATH]... [FILE ...]

If one or more FILE positional arguments are provided, ONLY those files are
dumped (deduplicated, in sorted order). Their paths are interpreted relative
to DEFAULT_DIR (falling back to the current directory). In this mode all
extension / affix / include / exclude filters are bypassed: what you list is
what you get. A directory tree is always rendered, rooted at DEFAULT_DIR
whenever every listed file lives under it (see TREE MODES).

When no FILE arguments are given, the script scans DEFAULT_DIR using the
configured filters below. If DEFAULT_SCAN_OFFSET (or -O/--offset) is set,
the *scan* is restricted to DEFAULT_DIR/<offset>, and the DIRECTORY TREE is
pruned to exactly the dumped files — but still rooted at DEFAULT_DIR, so
the offset path (e.g. `kritomatic_daemon/panel/...`) remains visible as
ordinary hierarchy rather than being collapsed away.

TREE MODES
==========
Two tree-rendering modes exist:

  Default (FILE mode)  — the DIRECTORY TREE section shows every listed
                         file, pruned of any directory that holds none
                         of them.  It is rooted at DEFAULT_DIR whenever
                         every listed file lives under it — matching
                         offset mode's behaviour, so the path hierarchy
                         from the project root stays visible (e.g.
                         listing `daemon/utils/a.py daemon/proxy/b.py`
                         renders `daemon/` rather than collapsing it
                         away as the common parent).  Falls back to the
                         common parent of the listed files when any of
                         them lies outside DEFAULT_DIR.

  --tree-from-scan     — (only valid with FILE arguments) the DIRECTORY
                         TREE section is built from a full scan of the
                         scan root, showing EVERY file that matches
                         DEFAULT_EXTENSIONS.  Files that are in the
                         explicit list have no marker; files that were
                         filtered out are suffixed with `[skip]`.  This
                         lets a caller (notably dump_filtered.py) show
                         the full project tree with the filtered set
                         highlighted, so the user can see what was
                         excluded without losing the context of what
                         the project contains.

Offset mode (DEFAULT_SCAN_OFFSET / -O) renders the pruned tree: only
dumped files appear, and only the directories that lead to them.  The
offset path itself shows up as ordinary nested directories under the
project root, so you still see where in the project the dump comes from.

-s/--sizes appends `ls -lh`-style sizes and line counts to every tree
entry, in the form `[<size>, <lines>L]`.  Files show their own size and
line count; directories show the recursive totals of everything beneath
them; the root line shows the grand totals.  Purely a rendering change —
file selection is unaffected.

-S/--print-sizes computes the same per-entry stats as -s but prints them
as a separate tree on stdout rather than embedding them in the dump
file's DIRECTORY TREE section.  Useful when you want a sized tree for
inspection without altering the dump content that gets fed to aider.  In
file-output mode the "Total lines" summary then moves to stderr, so
stdout carries only the sized tree (handy for `> tree.txt`).  Ignored
when the dump itself goes to stdout (-o -), since there is no separate
file to keep the plain tree in.

Files whose own content *looks like another dump* — i.e. contains a
`=====...=====\nFILE i/N: ...` block header at line start — are skipped
by default (DEFAULT_SKIP_DUMP_FILES = True). This prevents an
"oh-no, a dump of a dump" situation where re-parsing a generated dump
would pick up the inner FILE markers as if they were top-level files.
Disable with `--no-skip-dump-files` if you really want to include them.

Files whose basename has no extension at all (Makefile, Dockerfile,
.gitignore, .env, LICENSE, …) are skipped by the extension filter by
default.  Pass --include-no-extension (or set
DEFAULT_INCLUDE_NO_EXTENSION = True) to also include them.  Extension-less
files that are included then go through the same affix / substring /
--exclude-file filtering as extension-bearing files.

The output filename has three modes:

    · Default (no -o/--output), scan/offset mode: DEFAULT_OUT with the
      scanned directory's basename appended before the suffix, so
      scanning ".../myproject" writes "project_dump_myproject.md" in
      the CURRENT directory.

    · Default (no -o/--output), FILE mode (explicit list): as above,
      plus a "_explicit" marker before the suffix — so listing files
      from ".../myproject" writes "project_dump_myproject_explicit.md".
      This keeps explicit-list dumps from clobbering offset-mode dumps
      of the same project (both would otherwise target the same name).

    · Tree-only runs (-t/--tree-only) additionally append a "_tree"
      marker before the suffix, so a tree dump never collides with a
      full dump of the same project:
          "project_dump_myproject_tree.md"
          "project_dump_myproject_explicit_tree.md"

    · -o PATH: write exactly to PATH.  A special value "-" writes the dump
      to stdout (for piping); the "Total lines" summary then goes to stderr,
      so stdout is purely the dump.

AS-READ-ARGS MODE
=================
`--as-read-args` replaces the dump entirely: instead of writing a
markdown file with FILE blocks, the script emits a single line of
space-separated `--read PATH` arguments suitable for aider's command
line.  Example:

    aider $(deeppeek dump.py --as-read-args ...)

Paths are relativised against the current working directory; files
outside the cwd are emitted as absolute paths.  Writes to stdout by
default (matching `-o -` semantics, so shell substitution works);
`-o PATH` saves to a file instead.

CLI flags -a/--affix, -r/--recursive, -t/--tree-only override their
DEFAULT_* counterparts. --exclude-file PATH (repeatable) excludes one
exact file by resolved path — useful when another program (e.g.
dumps_evolve.py) must keep its own inputs out of the scan.
"""

import argparse
import io
import os
import re
import sys
from pathlib import Path

# ---------------------------------------------------------------------------
# CONFIGURATION — edit these
# ---------------------------------------------------------------------------
DEFAULT_DIR        = "."              # directory to scan
DEFAULT_OUT        = "project_dump.md" # output markdown file
# Restrict the *scan* to this subdirectory of DEFAULT_DIR (None = whole dir).
# The DIRECTORY TREE shows only the dumped files, but is rooted at DEFAULT_DIR
# so the offset path remains visible as ordinary nested directories.
# Example: "kritomatic_daemon/panel"
DEFAULT_SCAN_OFFSET = None
# DEFAULT_SCAN_OFFSET = "kritomatic_daemon/panel"
# Common extensions:
#   .py       Python
#   .sh       Bash / shell
#   .json     JSON
#   .yaml/.yml YAML
#   .service  systemd unit files
#   .md       Markdown
#   .toml     TOML
#   ".rules", "service",
DEFAULT_EXTENSIONS = [".py", ".sh", "yaml", ".md", ".conf", ".toml", ".js", ".el", ".json", ".area",]
# If True, files whose basename has no extension at all (Makefile,
# Dockerfile, .gitignore, .env, LICENSE, …) are also included.
# Matched as an extra implicit "empty suffix" case in the extension filter,
# so `affix`, `include_file_substrings`, `exclude_file_substrings`, and
# `--exclude-file` all continue to apply.
DEFAULT_INCLUDE_NO_EXTENSION = False
DEFAULT_AFFIX      = None             # e.g. "_test" (substring matched in filename)
DEFAULT_RECURSIVE  = False            # descend into subdirectories
DEFAULT_TREE_ONLY  = False            # only emit the directory tree, no file contents

# If True, files whose *own content* contains a `=====...=====\nFILE i/N: `
# block header at line start are skipped.  This is what prevents a stale
# baseline.md / common.md / committed example dump from being folded into
# the current dump — which would later confuse any dump parser (including
# dumps_diff.py / dumps_evolve.py).  Turn off if you actually want to dump
# a file that documents the dump format.
DEFAULT_SKIP_DUMP_FILES = True

# Directories to skip when dumping files. Two kinds of entries are supported:
#   - Plain names (no "/"), e.g. "node_modules": matches a directory with that
#     basename at ANY depth.
#   - Relative paths, e.g. "thisDirectory/thatDirectory": matched against the
#     directory's path RELATIVE TO THE SCANNED DIRECTORY, so only that exact
#     directory (and its subtree) is skipped.  When DEFAULT_SCAN_OFFSET is in
#     use, these relative paths are still interpreted against DEFAULT_DIR, not
#     against the offset — so the existing exclusions keep working unchanged.
# Directories skipped here still appear in the DIRECTORY TREE, unless they are
# also listed in DEFAULT_TREE_EXCLUDE_DIRS below.
DEFAULT_EXCLUDE_DIRS = [
    ".git", "__pycache__", ".venv", "venv", "node_modules", ".pytest_cache/",
    ".aider.tags.cache.v4",
    "lib", "bin",
    # 'playgrounds',
    'docker', 'website',
    # "daemon", "prompts", "capture",
    # "room", "shared",
    "data/comfy_panel/history/",
    "data/",
    # "kritomatic_xremap", "other_scripts",
    "src/kritomatic",
]

# Directories to hide from the DIRECTORY TREE. Same matching rules as
# DEFAULT_EXCLUDE_DIRS. This only affects the tree rendering — it never
# changes which files are dumped.
DEFAULT_TREE_EXCLUDE_DIRS = [".git", "__pycache__", ".venv", "venv", "node_modules",
                             ".aider.tags.cache.v4", ".pytest_cache/",
                             "lib", "bin",
                             # 'playgrounds',
                             'docker', 'website',
                             "target", "release",
                             # "kritomatic_xremap", "other_scripts",
                             # "data/comfy_panel", "other_scripts/room/leader_optimizer",
]

# Directory names whitelist: if NON-EMPTY, only descend into subdirectories
# whose basename is in this list.
DEFAULT_INCLUDE_DIRS = []
# DEFAULT_INCLUDE_DIRS = ['controlnets', 'pg_comfy', 'pgkit', 'remote_panel', 'pgruntime',]
# DEFAULT_INCLUDE_DIRS = ['controlnets', 'workbench', 'remote_panel', 'outpaint', 'pgkit']
# DEFAULT_INCLUDE_DIRS = ['inpaint', 'pgruntime', 'layout',]
# DEFAULT_INCLUDE_DIRS = ['interceptor', 'outpaint',]
# DEFAULT_INCLUDE_DIRS = ['pgruntime', 'controlnets', 'workbench', 'magi',]
# DEFAULT_INCLUDE_DIRS = ['pgruntime', 'controlnets', ]
# DEFAULT_INCLUDE_DIRS = ['rmbg', 'outpaint', ]
# DEFAULT_INCLUDE_DIRS = ['rmbg', 'inpaint', 'pgruntime',]


# Filename substrings whitelist: if NON-EMPTY, a file is only kept when its
# filename contains AT LEAST ONE of these substrings.
# DEFAULT_INCLUDE_FILE_SUBSTRINGS = ['pg_base', 'pg_panel']
DEFAULT_INCLUDE_FILE_SUBSTRINGS = []
# DEFAULT_INCLUDE_FILE_SUBSTRINGS = ["_server","_playground"]
# DEFAULT_INCLUDE_FILE_SUBSTRINGS = ['playground',]
# DEFAULT_INCLUDE_FILE_SUBSTRINGS = ["comfyui"]

# Filename substrings blacklist: if a filename contains ANY of these, the
# file is skipped.
DEFAULT_EXCLUDE_FILE_SUBSTRINGS = [".aider.model.metadata.json", ".aider.chat.history.md","project_dump", 'EMISSION', 'README.md','last.md', 'comfy']
# ---------------------------------------------------------------------------

HEADER = "=" * 70

# Sentinel key used inside the tree dict to hold the files of a directory.
_FILES = "\0files"

# Detection pattern for "this file is itself a dump": the exact 70-equals
# header followed by a FILE i/N: line.  Anchored at line start.
_DUMP_MARKER_RE = re.compile(
    r"(?m)^" + re.escape(HEADER) + r"\nFILE \d+/\d+: "
)


def normalize_ext(ext: str) -> str | None:
    ext = ext.strip()
    if not ext:
        return None
    if not ext.startswith("."):
        ext = "." + ext
    return ext


def _name_matches_extension(
    name: str, extensions: list[str], include_no_ext: bool
) -> bool:
    """Return True if `name` passes the extension filter.

    An empty `extensions` list means "match everything" (the existing
    behaviour).  When `include_no_ext` is true, files whose basename has
    no suffix at all (Makefile, Dockerfile, .gitignore, …) also match.
    """
    if not extensions:
        return True
    if include_no_ext and not Path(name).suffix:
        return True
    return any(name.endswith(e) for e in extensions)


def _looks_like_dump(path: Path) -> bool:
    """True if `path`'s content contains a top-level FILE block header.

    Used to skip dumping dumps-of-dumps (stale baseline.md, common.md, a
    committed example showing the format, …).
    """
    try:
        content = path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return False
    return bool(_DUMP_MARKER_RE.search(content))


def _format_size(nbytes: int) -> str:
    """Format a byte count like `ls -lh` (base-1024, one decimal >= 1K).

    Bytes < 1024 are shown raw ("0", "512", "1023").  Larger sizes get a
    single decimal and a K/M/G/T/P/E suffix, and roll over to the next
    unit when the rounded value would be 1024.0 — so 1048575 B shows as
    "1.0M" rather than "1024.0K".
    """
    if nbytes < 1024:
        return str(nbytes)
    value = float(nbytes)
    for unit in ("K", "M", "G", "T", "P"):
        value /= 1024.0
        if round(value, 1) < 1024:
            return f"{value:.1f}{unit}"
    return f"{value:.1f}E"


def _count_file_lines(path: Path) -> int:
    """Count lines in a text file the same way the dump summary does.

    Uses `str.splitlines()`, so `"a\nb\n"` and `"a\nb"` both count as 2,
    an empty file counts as 0, and CRLF / lone-CR files behave sensibly.
    Read errors yield 0 rather than raising — a tree dump should never
    fail because one file vanished or became unreadable between scan
    and render.
    """
    try:
        content = path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return 0
    return len(content.splitlines())


def _compute_tree_stats(
    node: dict,
    root_path: Path,
    rel_parts: tuple,
    sizes: dict,
    line_counts: dict,
) -> tuple[int, int]:
    """Fill `sizes` and `line_counts` for every entry in `node`.

    Directory entries get the recursive sum of everything beneath them;
    file entries get their own `st_size` and line count.  Files that fail
    to stat / read (deleted between scan and render, permission error, …)
    contribute 0 bytes / 0 lines and never raise.

    Returns `(total_bytes, total_lines)` for the subtree rooted at
    `rel_parts`.
    """
    total_bytes = 0
    total_lines = 0
    for f in node.get(_FILES, []):
        name = f[0] if isinstance(f, tuple) else f
        full = root_path.joinpath(*rel_parts, name)
        try:
            sz = full.stat().st_size
        except OSError:
            sz = 0
        ln = _count_file_lines(full)
        sizes[rel_parts + (name,)] = sz
        line_counts[rel_parts + (name,)] = ln
        total_bytes += sz
        total_lines += ln
    for d, sub in node.items():
        if d == _FILES:
            continue
        sub_bytes, sub_lines = _compute_tree_stats(
            sub, root_path, rel_parts + (d,), sizes, line_counts
        )
        sizes[rel_parts + (d,)] = sub_bytes
        line_counts[rel_parts + (d,)] = sub_lines
        total_bytes += sub_bytes
        total_lines += sub_lines
    return total_bytes, total_lines


def dir_matches(rel_dir: Path, name: str, patterns: list[str]) -> bool:
    """Return True if a directory matches one of the exclusion patterns.

    `rel_dir` is the directory's path relative to the scan root, `name` is
    its basename.

    - Patterns containing a path separator (e.g. "a/b") are matched against
      `rel_dir`, i.e. they are relative to the scanned directory.
    - Plain patterns (e.g. "build") match a directory with that basename at
      any depth.
    """
    for raw in patterns:
        pat = raw.strip()
        if not pat:
            continue
        pat_path = Path(pat)
        if len(pat_path.parts) > 1:
            if rel_dir == pat_path:
                return True
        elif name == pat_path.name:
            return True
    return False


def find_files(
    root: Path,
    extensions: list[str],
    affix: str | None,
    exclude_dirs: list[str],
    include_dirs: set[str],
    include_file_substrings: list[str],
    exclude_file_substrings: list[str],
    recursive: bool = True,
    skip_dump_files: bool = True,
    include_no_ext: bool = False,
    base_root: Path | None = None,
) -> list[Path]:
    """Walk `root` collecting files that match the filters.

    `base_root` (default: `root`) is used *only* for computing the relative
    path that path-form exclusion patterns (`"a/b"`) are matched against.
    This lets a caller scan a subdirectory (e.g. the offset directory) while
    still interpreting such patterns relative to the original project root.

    `include_no_ext`, when true, additionally accepts files whose basename
    has no suffix at all (Makefile, Dockerfile, .gitignore, …) — they are
    still subject to every other filter below.
    """
    if base_root is None:
        base_root = root
    results: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        rel_dir = Path(os.path.relpath(dirpath, base_root))

        # prune excluded directories in-place so os.walk skips them
        dirnames[:] = [
            d for d in dirnames
            if not dir_matches(rel_dir / d, d, exclude_dirs)
        ]

        # if a whitelist of directories was provided, only descend into
        # those; empty list = descend into all
        if include_dirs:
            dirnames[:] = [d for d in dirnames if d in include_dirs]

        # if not recursing, prevent os.walk from descending any further
        if not recursive:
            dirnames[:] = []

        for name in filenames:
            if not _name_matches_extension(name, extensions, include_no_ext):
                continue
            if affix and affix not in name:
                continue
            if include_file_substrings and not any(
                s in name for s in include_file_substrings
            ):
                continue
            if exclude_file_substrings and any(
                s in name for s in exclude_file_substrings
            ):
                continue
            full = Path(dirpath) / name
            if skip_dump_files and _looks_like_dump(full):
                continue
            results.append(full)

    results.sort()
    return results


def _render_tree(
    node: dict,
    prefix: str,
    sizes: dict | None = None,
    line_counts: dict | None = None,
    rel_parts: tuple = (),
) -> list[str]:
    lines: list[str] = []
    dirs = sorted(k for k in node if k != _FILES)

    # File entries may be plain strings (legacy tree modes) or
    # (name, is_included) tuples (produced by build_tree with
    # mark_skipped=True).  Normalize to a list of (name, is_included)
    # before rendering.
    raw_files = node.get(_FILES, [])
    file_entries: list[tuple[str, bool]] = []
    for f in raw_files:
        if isinstance(f, tuple):
            file_entries.append(f)
        else:
            file_entries.append((f, True))
    file_entries.sort(key=lambda x: x[0])

    entries: list[tuple[str, bool, bool]] = (
        [(d, True, True) for d in dirs]
        + [(name, False, is_included) for name, is_included in file_entries]
    )

    for i, (name, is_dir, is_included) in enumerate(entries):
        last = i == len(entries) - 1
        connector = "└── " if last else "├── "

        stat_suffix = ""
        if sizes is not None:
            sz = sizes.get(rel_parts + (name,), 0)
            if line_counts is not None:
                lc = line_counts.get(rel_parts + (name,), 0)
                stat_suffix = f"  [{_format_size(sz)}, {lc}L]"
            else:
                stat_suffix = "  [" + _format_size(sz) + "]"

        if is_dir:
            lines.append(prefix + connector + name + "/" + stat_suffix)
            extension = "    " if last else "│   "
            lines.extend(_render_tree(
                node[name], prefix + extension, sizes, line_counts,
                rel_parts + (name,),
            ))
        else:
            suffix = "" if is_included else "  [skip]"
            lines.append(prefix + connector + name + suffix + stat_suffix)
    return lines


def build_tree(
    root: Path,
    include_dirs: set[str],
    tree_exclude_dirs: list[str],
    dumped_files: list[Path],
    mark_skipped: bool = False,
    extensions: list[str] | None = None,
    include_no_ext: bool = False,
) -> dict:
    """Build a nested dict describing the directory structure under `root`.

    Every directory found under `root` is included — including directories
    that were excluded from dumping — except those matching
    `tree_exclude_dirs`.

    `dumped_files` is the set of files that will actually appear as FILE
    blocks in the dump.

    When `mark_skipped=False` (default, original behaviour), only files in
    `dumped_files` appear in the tree.  This matches what a
    "files I was asked to dump" tree should show.

    When `mark_skipped=True`, every file under `root` whose name matches
    one of `extensions` (if provided) appears in the tree:
      · files in `dumped_files` are added as plain strings
      · files NOT in `dumped_files` are added as `(name, False)` tuples

    `_render_tree` renders the two forms differently, appending `  [skip]`
    to any file marked as not-included.  This is what powers the
    `--tree-from-scan` mode: the tree shows the full candidate set with
    the filtered-out files highlighted, without losing context about what
    the project actually contains.

    `include_no_ext` mirrors the filter of the same name in `find_files`:
    when true, extension-less filenames are also treated as tree candidates
    under `mark_skipped=True`.
    """
    dumped = {Path(os.path.relpath(f, root)) for f in dumped_files}
    tree: dict = {}
    exts = extensions or []

    for dirpath, dirnames, filenames in os.walk(root):
        rel_dir = Path(os.path.relpath(dirpath, root))
        rel_parts = () if rel_dir == Path(".") else rel_dir.parts

        dirnames[:] = [
            d for d in dirnames
            if not dir_matches(rel_dir / d, d, tree_exclude_dirs)
        ]

        if include_dirs:
            dirnames[:] = [d for d in dirnames if d in include_dirs]

        node = tree
        for part in rel_parts:
            node = node.setdefault(part, {})

        for name in filenames:
            rel = Path(*rel_parts) / name
            is_included = rel in dumped
            if is_included:
                node.setdefault(_FILES, []).append(
                    (name, True) if mark_skipped else name
                )
            elif mark_skipped:
                # Only show files that would have been candidates under
                # the scan's extension filter.  A `.png` or binary blob
                # that would never be dumped is noise in the tree, not
                # signal about what was excluded.
                if not _name_matches_extension(name, exts, include_no_ext):
                    continue
                node.setdefault(_FILES, []).append((name, False))

    return tree


def build_tree_from_files(
    root: Path,
    files: list[Path],
    tree_exclude_dirs: list[str],
) -> dict:
    """Build a tree dict from an explicit file list.

    Only the directories that lead to one of `files` appear.  Files still
    inside a directory matched by `tree_exclude_dirs` are pruned from the
    tree (but they will still be dumped — this only affects rendering).

    This is the legacy "pruned" tree used when FILE arguments are passed
    without `--tree-from-scan`, and also for offset mode.  For the "full
    tree with [skip] markers" mode, use
    `build_tree(..., mark_skipped=True, extensions=...)`.
    """
    tree: dict = {}
    for f in files:
        try:
            rel = f.relative_to(root)
        except ValueError:
            continue
        parts = rel.parts
        node = tree
        for part in parts[:-1]:
            node = node.setdefault(part, {})
        node.setdefault(_FILES, []).append(parts[-1])

    def prune(node: dict, rel_dir: Path) -> None:
        for key in list(node.keys()):
            if key == _FILES:
                continue
            sub_rel = rel_dir / key
            if dir_matches(sub_rel, key, tree_exclude_dirs):
                del node[key]
            else:
                prune(node[key], sub_rel)

    prune(tree, Path("."))
    return tree


def render_tree(
    tree: dict,
    label: str,
    root_path: Path | None = None,
    show_sizes: bool = False,
) -> str:
    """Return a unix-`tree`-style rendering of a tree dict.

    When `show_sizes=True` and `root_path` is provided, every entry gets a
    `  [<human size>, <lines>L]` suffix.  Directories show the recursive
    totals of everything below them; the root label line shows the grand
    totals for the whole tree.
    """
    if label in ("", "."):
        label = "."

    sizes: dict | None = None
    line_counts: dict | None = None
    root_suffix = ""
    if show_sizes and root_path is not None:
        try:
            root_abs = Path(root_path).resolve()
        except OSError:
            root_abs = Path(root_path)
        sizes = {}
        line_counts = {}
        total_bytes, total_lines = _compute_tree_stats(
            tree, root_abs, (), sizes, line_counts
        )
        root_suffix = f"  [{_format_size(total_bytes)}, {total_lines}L]"

    lines = [label + "/" + root_suffix]
    lines.extend(_render_tree(tree, "", sizes, line_counts, ()))
    return "\n".join(lines)


def resolve_listed_files(file_args: list[str], base_dir: Path) -> list[Path]:
    """Resolve the user-supplied file arguments to absolute, deduplicated,
    sorted Paths. Warnings are printed for arguments that are not files.
    """
    seen: set[Path] = set()
    result: list[Path] = []
    for arg in file_args:
        p = Path(arg)
        if not p.is_absolute():
            p = base_dir / p
        try:
            p = p.resolve()
        except OSError:
            print(f"Warning: cannot resolve {arg!r}, skipped", file=sys.stderr)
            continue
        if not p.is_file():
            print(f"Warning: not a regular file, skipped: {arg}", file=sys.stderr)
            continue
        if p in seen:
            continue
        seen.add(p)
        result.append(p)
    result.sort()
    return result


def output_path_with_dirname(base_out: Path, scanned_dir: Path) -> Path:
    """Append the basename of `scanned_dir` to `base_out` before its suffix."""
    dirname = scanned_dir.name
    if not dirname:  # e.g. scanning filesystem root "/"
        return base_out
    dirname = dirname.replace(os.sep, "_").replace("/", "_")
    return base_out.with_name(f"{base_out.stem}_{dirname}{base_out.suffix}")


def _emit_file_contents(fh, files, display_fn, total):
    """Write `FILE i/N:` blocks for each file into `fh`."""
    for i, f in enumerate(files, 1):
        fh.write(HEADER + "\n")
        fh.write(f"FILE {i}/{total}: {display_fn(f)}\n")
        fh.write(HEADER + "\n")
        fh.write("```python\n")

        try:
            content = f.read_text(encoding="utf-8", errors="replace")
        except OSError as e:
            content = f"# ERROR READING FILE: {e}\n"

        fh.write(content)
        if content and not content.endswith("\n"):
            fh.write("\n")
        fh.write("```\n\n")


def _format_as_read_args(files: list[Path]) -> str:
    """Format `files` as a single space-separated line of `--read PATH` pairs.

    Paths are relativised against the current working directory so they
    work when aider is launched from the same cwd.  Files outside the cwd
    fall back to their absolute path — aider accepts either.

    `Path.resolve()` is called defensively: the file list comes either
    from `find_files` (already confirmed to exist) or from
    `resolve_listed_files` (which does `.is_file()` and `.resolve()`), so
    a resolution error here is unexpected and is handled by falling back
    to the raw string.  This keeps the flag useful even in the face of
    unusual filesystem states.
    """
    cwd = Path.cwd()
    tokens: list[str] = []
    for f in files:
        path_str: str
        try:
            abs_f = f.resolve()
        except OSError:
            abs_f = None
        if abs_f is not None:
            try:
                path_str = str(abs_f.relative_to(cwd))
            except ValueError:
                path_str = str(abs_f)
        else:
            path_str = str(f)
        tokens.append("--read")
        tokens.append(path_str)
    return " ".join(tokens) + "\n" if tokens else ""


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Dump files into a markdown file. "
                    "All paths/extensions come from variables in the script; "
                    "CLI overrides exist for affix, recursion, tree-only, "
                    "scan offset, output path, and per-file exclusions. Pass "
                    "one or more FILE arguments to dump only those files.  "
                    "Use --as-read-args to emit aider-compatible "
                    "`--read PATH` arguments instead of a dump.",
    )
    parser.add_argument(
        "files", nargs="*",
        help=("Optional explicit list of files to dump. When provided, the "
              "directory scan and all filters are bypassed."),
    )
    parser.add_argument(
        "-a", "--affix", default=None,
        help=("Only include files whose filename contains this substring. "
              "Pass an empty string to disable. "
              f"(hardcoded default: {DEFAULT_AFFIX!r})"),
    )
    parser.add_argument(
        "-r", "--recursive", action="store_true", default=None,
        help=("Recurse into subdirectories. Also prepends a directory tree. "
              f"(hardcoded default: {DEFAULT_RECURSIVE})"),
    )
    parser.add_argument(
        "-t", "--tree-only", action="store_true", default=None,
        help=("Only write the directory tree. Implies recursion. "
              "Adds a '_tree' suffix to the default output filename. "
              f"(hardcoded default: {DEFAULT_TREE_ONLY})"),
    )
    parser.add_argument(
        "-O", "--offset", default=None, metavar="SUBDIR",
        help=("(scan mode only) Restrict the file scan to this subdirectory "
              "of DEFAULT_DIR. The DIRECTORY TREE is pruned to exactly the "
              "dumped files, but rooted at DEFAULT_DIR so the offset path "
              "stays visible. Pass an empty string to disable. "
              f"(hardcoded default: {DEFAULT_SCAN_OFFSET!r})"),
    )
    parser.add_argument(
        "-o", "--output", type=Path, default=None,
        help=("Write the dump to this exact path. \"-\" writes the dump "
              "to stdout, keeping stdout free of anything but the dump. "
              "With --as-read-args, this overrides the default stdout "
              "target and saves the args line to the file at PATH. "
              f"(default: {DEFAULT_OUT} with _<scanned-dir> appended, "
              f"plus _explicit in FILE mode, plus _tree in tree-only mode)"),
    )
    parser.add_argument(
        "--exclude-file", action="append", default=[], metavar="PATH",
        help=("Exclude this exact file (by resolved path) from the scan. "
              "Repeatable."),
    )
    parser.add_argument(
        "--skip-dump-files", dest="skip_dump_files",
        action="store_true", default=None,
        help=("Skip files whose content looks like another dump (default)."),
    )
    parser.add_argument(
        "--no-skip-dump-files", dest="skip_dump_files",
        action="store_false", default=None,
        help=("Include files whose content looks like another dump."),
    )
    parser.add_argument(
        "--include-no-extension", dest="include_no_extension",
        action="store_true", default=None,
        help=("Also include files whose basename has no extension "
              "(Makefile, Dockerfile, .gitignore, .env, LICENSE, …). "
              "Extension-less files are still subject to the affix / "
              "include / exclude substring filters and --exclude-file. "
              f"(hardcoded default: {DEFAULT_INCLUDE_NO_EXTENSION})"),
    )
    parser.add_argument(
        "--no-include-no-extension", dest="include_no_extension",
        action="store_false", default=None,
        help="Do not include extension-less files.",
    )
    parser.add_argument(
        "--tree-from-scan", action="store_true", default=False,
        help=("(FILE mode only) Build the DIRECTORY TREE section from a "
              "full scan of the scan root instead of the common parent "
              "of the listed files, and mark every file NOT in the "
              "explicit list with `  [skip]`.  Shows the full project "
              "tree with the excluded files highlighted.  No effect "
              "without FILE arguments."),
    )
    parser.add_argument(
        "-s", "--sizes", action="store_true", default=False,
        help=("Append human-readable sizes and line counts to every "
              "DIRECTORY TREE entry, formatted like "
              "`[<size>, <lines>L]`.  Sizes follow `ls -lh` rules; line "
              "counts use `str.splitlines()` semantics (matching the "
              "dump's own Total lines summary).  Directory entries show "
              "the recursive totals of everything contained; the root "
              "line shows the grand totals.  Requires a tree to be "
              "rendered (i.e. -r or -t in scan mode).  Does not affect "
              "which files are dumped."),
    )
    parser.add_argument(
        "-S", "--print-sizes", action="store_true", default=False,
        help=("Compute the same per-entry sizes and line counts as -s, "
              "but render them as a separate tree on stdout instead of "
              "embedding them in the dump file's DIRECTORY TREE section.  "
              "Leaves the dump's own tree unannotated (unless -s is also "
              "given), so it can be inspected separately without changing "
              "what gets fed to aider.  Ignored when the dump itself goes "
              "to stdout (-o -)."),
    )
    parser.add_argument(
        "--as-read-args", action="store_true", default=False,
        help=("Instead of building a dump file, emit a single line of "
              "space-separated `--read PATH` arguments suitable for "
              "aider's command line.  Example: "
              "`aider $(deeppeek dump.py --as-read-args -r)`.  "
              "Paths are relativised to the current working directory; "
              "files outside the cwd are emitted as absolute paths.  "
              "Writes to stdout by default; `-o PATH` saves to a file, "
              "`-o -` forces stdout."),
    )
    args = parser.parse_args()

    root = Path(DEFAULT_DIR)
    out = args.output if args.output else Path(DEFAULT_OUT)
    to_stdout = args.output is not None and str(args.output) == "-"

    extensions = [e for e in (normalize_ext(x) for x in DEFAULT_EXTENSIONS) if e]
    exclude_dirs = [d for d in DEFAULT_EXCLUDE_DIRS if d]
    tree_exclude_dirs = [d for d in DEFAULT_TREE_EXCLUDE_DIRS if d]
    include_dirs = {d for d in DEFAULT_INCLUDE_DIRS if d}
    include_file_substrings = [s for s in DEFAULT_INCLUDE_FILE_SUBSTRINGS if s]
    exclude_file_substrings = [s for s in DEFAULT_EXCLUDE_FILE_SUBSTRINGS if s]
    exclude_paths = {Path(p).resolve() for p in args.exclude_file}
    skip_dump_files = (
        args.skip_dump_files if args.skip_dump_files is not None
        else DEFAULT_SKIP_DUMP_FILES
    )
    include_no_ext = (
        args.include_no_extension if args.include_no_extension is not None
        else DEFAULT_INCLUDE_NO_EXTENSION
    )

    offset_raw = args.offset if args.offset is not None else DEFAULT_SCAN_OFFSET
    offset = offset_raw.strip() if offset_raw else None
    if offset == "":
        offset = None
    offset_path = Path(offset) if offset else None

    tree_only = True if args.tree_only else DEFAULT_TREE_ONLY

    if args.files:
        files = resolve_listed_files(args.files, root)
        if not files:
            print("No valid files provided.", file=sys.stderr)
            return 1

        try:
            common = Path(os.path.commonpath([str(f) for f in files]))
        except ValueError:
            common = files[0].parent
        if common.is_file():
            common = common.parent
        if not common.is_dir():
            common = common.parent

        # Root the tree at DEFAULT_DIR whenever every listed file lives
        # under it, so the path hierarchy from the project root is
        # preserved (e.g. listing `daemon/utils/a.py daemon/proxy/b.py`
        # renders `daemon/` in the tree instead of collapsing it away as
        # the "common parent").  This matches offset mode's behaviour.
        # Falls back to the common parent when any listed file sits
        # outside DEFAULT_DIR, since `build_tree_from_files` would
        # otherwise silently drop those files from the tree.
        root_resolved = root.resolve()
        all_under_root = True
        for f in files:
            try:
                f.relative_to(root_resolved)
            except ValueError:
                all_under_root = False
                break

        if args.tree_from_scan or all_under_root:
            tree_root = root_resolved
        else:
            tree_root = common
        recursive = True
    else:
        if args.tree_from_scan:
            print("warning: --tree-from-scan has no effect without FILE "
                  "arguments; ignoring", file=sys.stderr)

        affix = args.affix if args.affix is not None else DEFAULT_AFFIX
        if affix == "":
            affix = None

        recursive = True if (args.recursive or tree_only) else DEFAULT_RECURSIVE

        # Offset: restrict the *scan* to root/<offset>, but keep the tree
        # rooted at `root` so the offset path stays visible.
        if offset_path is not None:
            scan_root = root / offset_path
            if not scan_root.is_dir():
                print(
                    f"Error: scan offset not found: {scan_root}",
                    file=sys.stderr,
                )
                return 1
        else:
            scan_root = root

        files = find_files(
            scan_root,
            extensions,
            affix,
            exclude_dirs,
            include_dirs,
            include_file_substrings,
            exclude_file_substrings,
            recursive,
            skip_dump_files,
            include_no_ext=include_no_ext,
            base_root=root,
        )
        if exclude_paths:
            files = [f for f in files if f.resolve() not in exclude_paths]
        if not files:
            msg = f"No files found in '{scan_root}'"
            if extensions:
                msg += f" with extensions {extensions}"
            if include_no_ext:
                msg += " (extension-less files included)"
            if affix:
                msg += f" matching affix '{affix}'"
            if include_file_substrings:
                msg += f" matching any of {include_file_substrings}"
            if include_dirs:
                msg += f" under any of {sorted(include_dirs)}"
            if not recursive:
                msg += " (non-recursive)"
            print(msg, file=sys.stderr)
            return 1
        tree_root = root

    # ---- --as-read-args: bypass the dump machinery entirely ----
    #
    # Emit space-separated `--read PATH` pairs to stdout (or to a file
    # when `-o PATH` is given).  The scan / filter / FILE-argument
    # machinery above has already chosen the file set — this flag only
    # changes how it is presented.
    if args.as_read_args:
        args_line = _format_as_read_args(files)
        if args.output is not None and str(args.output) != "-":
            out_path = args.output
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(args_line, encoding="utf-8")
            print(f"Wrote {len(files)} --read argument(s) to {out_path}",
                  file=sys.stderr)
        else:
            sys.stdout.write(args_line)
            sys.stdout.flush()
            print(f"Wrote {len(files)} --read argument(s) to stdout",
                  file=sys.stderr)
        return 0

    if args.sizes and not recursive:
        print("warning: --sizes has no effect without a tree section "
              "(enable -r or -t)", file=sys.stderr)

    if args.print_sizes:
        if not recursive:
            print("warning: --print-sizes has no effect without a tree "
                  "section (enable -r or -t)", file=sys.stderr)
        elif to_stdout:
            print("warning: --print-sizes has no effect with -o - "
                  "(dump already goes to stdout)", file=sys.stderr)

    total = len(files)
    scanned_dir = Path(os.path.abspath(str(tree_root)))

    if not args.output:
        out = output_path_with_dirname(out, scanned_dir)
        # FILE mode gets an extra `_explicit` marker so an explicit-list
        # dump of a project never clobbers (or gets clobbered by) an
        # offset-mode dump of the same project — both would otherwise
        # target the same `project_dump_<project>.md` in the cwd.
        if args.files:
            out = out.with_name(f"{out.stem}_explicit{out.suffix}")
        # Tree-only dumps get a `_tree` marker so a `-t` run never
        # clobbers (or gets clobbered by) a full dump of the same
        # project — both would otherwise target the same
        # `project_dump_<project>.md` in the cwd.
        if tree_only:
            out = out.with_name(f"{out.stem}_tree{out.suffix}")

    fh = io.StringIO()
    fh.write(HEADER + "\n")
    header_line = f"SCANNED DIRECTORY: {scanned_dir}"
    if offset_path is not None and not args.files:
        header_line += f" (scan offset: {offset})"
    fh.write(header_line + "\n")
    fh.write(HEADER + "\n\n")

    if recursive:
        fh.write(HEADER + "\n")
        fh.write("DIRECTORY TREE\n")
        fh.write(HEADER + "\n")
        fh.write("```\n")
        # Offset mode is treated just like FILE mode for the tree:
        # render only the dumped files, rooted at `tree_root` so the
        # offset path structure stays visible as ordinary hierarchy.
        # The only mode that shows [skip] markers is --tree-from-scan.
        if (args.files and not args.tree_from_scan) or (
            offset_path is not None and not args.tree_from_scan
        ):
            tree = build_tree_from_files(
                tree_root, files, tree_exclude_dirs,
            )
        else:
            # Scan mode without offset, or --tree-from-scan.
            tree = build_tree(
                tree_root, include_dirs, tree_exclude_dirs, files,
                mark_skipped=args.tree_from_scan,
                extensions=extensions if args.tree_from_scan else None,
                include_no_ext=include_no_ext,
            )
        fh.write(render_tree(
            tree, str(tree_root),
            root_path=tree_root, show_sizes=args.sizes,
        ) + "\n")
        fh.write("```\n\n")

        # -S/--print-sizes: render a *second* copy of the same tree,
        # this time always with sizes + line counts, straight to stdout.
        # The file's tree above keeps whatever -s decided (unannotated
        # unless -s was passed); the stdout copy is purely diagnostic.
        # Skipped when the dump itself is going to stdout (-o -), since
        # there would be no clean separation between the two.
        if args.print_sizes and not to_stdout:
            stdout_tree = render_tree(
                tree, str(tree_root),
                root_path=tree_root, show_sizes=True,
            )
            print("=== DIRECTORY TREE (with sizes and line counts) ===",
                  file=sys.stderr)
            print(stdout_tree)
            print(file=sys.stderr)

    if not tree_only:
        if args.files:
            display_fn = lambda f: os.path.relpath(str(f), str(scanned_dir))
        else:
            def display_fn(f):
                s = str(f)
                return s[2:] if s.startswith("./") else s
        _emit_file_contents(fh, files, display_fn, total)

    content = fh.getvalue()
    line_count = len(content.splitlines()) if content else 0

    if to_stdout:
        sys.stdout.write(content)
        sys.stdout.flush()
        print(f"Total lines in output: {line_count}", file=sys.stderr)
        target = "<stdout>"
    else:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(content, encoding="utf-8")
        # When -S has already occupied stdout with the sized tree, push
        # the "Total lines" summary to stderr so stdout stays a clean,
        # pipeable tree.  Otherwise preserve the original behaviour.
        summary_stream = sys.stderr if args.print_sizes else sys.stdout
        print(f"Total lines in output: {line_count}", file=summary_stream)
        target = str(out)

    if tree_only:
        print(f"Wrote tree only ({total} file(s)) to {target}",
              file=sys.stderr)
    else:
        print(f"Wrote {total} file(s) to {target}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
