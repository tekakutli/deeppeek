"""`deeppeek hijack` — redirect code-block downloads to cwd.

Opens an SSE connection to the extension, tells it to install a
click interceptor on every code-block "Download" button in the
active DeepSeek tab, and then writes every intercepted download to
the current working directory instead of the browser's Downloads
folder.

The extension side is `injected.js` Part 12; the interceptor is a
capture-phase click listener that fires before React's handler and
preventDefault()s the browser download. The file content is
POSTed back as base64 and written here.

    deeppeek hijack                  # write to cwd, flat
    deeppeek hijack --dir ./tmp      # write to ./tmp, flat
    deeppeek hijack --preserve-path  # keep declared subdirectories
    deeppeek hijack --all            # download every code block and exit
    # Ctrl+C to stop (uninstalls the interceptor)

By default, only the basename of a declared path is kept: a block
whose prose says `utils/paths.py` writes to `<dir>/paths.py`. Pass
`--preserve-path` to keep the directory structure (creating
subdirectories as needed). Stripping is the safe default because a
declared path could otherwise land files in unexpected places; the
basename cannot escape `<dir>`.

Existing files at the target path are overwritten (last write wins).
No ` (1)` suffix is generated, so re-clicking a Download button is
idempotent. This mirrors `deeppeek recover --apply-to` semantics.

`--all` skips the click-interceptor step entirely. The extension
walks every `.md-code-block` in the active tab, extracts its text,
derives a filename with the same logic the click handler uses, and
POSTs each file to the CLI in one burst. The CLI writes them using
the same `--preserve-path` / overwrite rules and exits when the
extension reports that it has finished enumerating.

STRUCTURAL FILENAME DERIVATION (2026-11-05)
===========================================
When the extension's prose-based derivation fails (the surrounding
prose doesn't name a single source file), the extension sends
`source: 'lang-fallback'` with a timestamped placeholder filename
(`python_20261105_120000.py`) and includes the raw `lang` label.
This command then re-derives the filename *structurally* from the
code body itself:

  · For Python content: `ast.parse` + `ast.get_docstring` to
    extract the module docstring, then read the first non-empty
    line.  If it starts with a `module.name — <description>`
    pattern (a project convention), `write.py` is derived from
    `recover.write`.

  · For non-Python content: extract the leading `/* ... */` block
    comment or contiguous `// ...` line comments and apply the
    same module-path pattern.

Structural derivation is preferred over the extension's prose
lookback because the code body is *authoritative* — the AI wrote
`recover.write` explicitly as the module's identifier.  Prose
extraction is heuristic; body extraction is grounded.

The `source` field on the ack tells us which derivation the
extension used.  `lang-fallback` is the only one that triggers
re-derivation; anything else (`prose-header`, `prose-single`,
`prose-backtick`, `body-comment`) is trusted as-is because the
surrounding prose directly named the file.

Motivating case: a code block whose docstring says
`recover.write — Pass 9 (write files, manifest, warnings).` but
whose preceding prose is a long thought process mentioning multiple
`.py` filenames.  The extension's `_collectPrecedingProse` only
looks at the last 4 DOM siblings, which for this conversation are
the tail of the thought process (no filenames).  Prose derivation
fails; the CLI's structural pass picks `write.py` out of the
docstring.
"""
import argparse
import ast
import base64
import os
import queue
import re
import sys
import uuid
from pathlib import Path
from typing import Optional

from ..transport.server import ExportServer


# Language label → canonical file extension.  Used when the
# structural derivation succeeds in finding a *stem* but the source
# code itself doesn't carry a definitive extension.  For Python
# specifically the extension is unambiguous (`ast.parse` succeeding
# implies `.py`); for other languages the label is the best hint.
_EXT_BY_LANG = {
    "python": ".py", "py": ".py", "python3": ".py",
    "javascript": ".js", "js": ".js", "jsx": ".jsx",
    "mjs": ".mjs", "cjs": ".cjs",
    "typescript": ".ts", "ts": ".ts", "tsx": ".tsx",
    "markdown": ".md", "md": ".md",
    "html": ".html", "htm": ".html",
    "css": ".css", "scss": ".scss", "sass": ".sass", "less": ".less",
    "json": ".json",
    "yaml": ".yaml", "yml": ".yaml",
    "toml": ".toml",
    "bash": ".sh", "sh": ".sh", "zsh": ".sh", "shell": ".sh",
    "rust": ".rs", "rs": ".rs",
    "go": ".go",
    "ruby": ".rb", "rb": ".rb",
    "java": ".java",
    "kotlin": ".kt", "kt": ".kt",
    "scala": ".scala",
    "groovy": ".groovy",
    "c": ".c", "cpp": ".cpp", "c++": ".cpp",
    "cc": ".cc", "cxx": ".cxx",
    "h": ".h", "hpp": ".hpp",
    "php": ".php",
    "perl": ".pl", "pl": ".pl",
    "lua": ".lua",
    "swift": ".swift",
    "dart": ".dart",
    "sql": ".sql",
    "graphql": ".graphql", "gql": ".graphql",
    "proto": ".proto",
    "vue": ".vue",
    "svelte": ".svelte",
    "xml": ".xml", "svg": ".svg",
    "csv": ".csv",
    "txt": ".txt", "text": ".txt", "plaintext": ".txt",
    "log": ".log",
    "diff": ".diff", "patch": ".patch",
}


# Bare extension names (no leading dot) recognised as file
# extensions when they appear as the last dotted component of a
# module reference.  Derived from `_EXT_BY_LANG` so the two stay
# in sync, plus a hand-picked set matching the whitelist in
# `_split_dotted_path` for extensions whose leading dot makes
# them non-identifiers (e.g. `c++`).
#
# This set answers: "could this trailing token be a file
# extension rather than a module name?"  It deliberately does NOT
# contain normal English words (main, util, core, write, …), so
# `pkg.module.write — ...` still yields stem "write".  It DOES
# contain two-to-four-letter language abbreviations that look like
# identifiers ("py", "js", "md", "go", …) but in docstring prose
# almost always mark a filename extension.
_KNOWN_SOURCE_EXTENSIONS = frozenset(
    ext.lstrip(".").lower() for ext in _EXT_BY_LANG.values()
) | frozenset({
    "py", "js", "mjs", "cjs", "jsx", "ts", "tsx",
    "md", "html", "css", "json", "yaml", "yml", "toml",
    "sh", "bash", "rs", "go", "rb", "php", "java",
    "kt", "swift", "dart", "sql",
})


# Separators between a module reference and its description, in the
# project's conventional docstring shape:
#     recover.write — Pass 9 (write files, manifest, warnings).
# The first line is `package.module — one-line description`.
#
# We try the "typographic" separators first (em-dash, en-dash) — those
# are the canonical form in this codebase's docstrings.  A plain
# hyphen-space (`" - "`) is accepted too, but only after the fancier
# separators fail, because hyphens also appear inside compound
# identifiers in prose.
_MODULE_SEPARATORS = (" — ", " – ", " - ", ":")


def _derive_filename_from_body(source_text: str,
                               lang: str = "") -> Optional[str]:
    """Derive a filename from the code body's leading docstring or
    comment, using structural analysis.

    Returns the filename (e.g. `"write.py"`) when a module reference
    is found, else None.

    For Python content (or when `lang` says Python, or when nothing
    else can be inferred): parse with `ast.parse` — this is
    structurally equivalent to what tree-sitter-python would yield.
    Extract the module docstring via `ast.get_docstring`, then read
    its first non-empty line for a `package.module — <desc>` pattern.

    For other languages: extract the leading block / line comment
    and apply the same pattern, with the extension determined by
    `lang`.
    """
    if not source_text or not source_text.strip():
        return None

    lang_lower = (lang or "").lower().strip()

    # Try Python first — `ast.parse` is cheap, stdlib-only, and
    # succeeds only on genuinely-valid Python.  If it succeeds, the
    # content IS Python regardless of what `lang` said, and the
    # structural derivation from the docstring is authoritative.
    if lang_lower in ("python", "py", "python3", ""):
        derived = _derive_filename_from_python(source_text)
        if derived is not None:
            return derived

    # Non-Python: comment-block extraction.  Falls back to searching
    # the leading comments for a module-path pattern.
    return _derive_filename_from_leading_comment(source_text, lang_lower)


def _derive_filename_from_python(source_text: str) -> Optional[str]:
    """Extract the module docstring via `ast` and derive a filename
    from a `package.module — description` first line.

    Returns None when:
      · the content doesn't parse as Python,
      · there's no module-level docstring,
      · the first non-empty line doesn't match the module-path
        pattern.
    """
    try:
        tree = ast.parse(source_text)
    except SyntaxError:
        return None

    docstring = ast.get_docstring(tree)
    if not docstring:
        return None

    first_line = next(
        (ln.strip() for ln in docstring.split("\n") if ln.strip()), "")
    if not first_line:
        return None

    stem = _stem_from_module_reference(first_line)
    if stem:
        return stem + ".py"
    return None


def _stem_from_module_reference(line: str) -> Optional[str]:
    """Given a candidate first line like `pkg.module.write — Pass 9 ...`,
    return the *stem* of the leaf module (`"write"`).

    Handles the two shapes that appear in this project's docstrings:

      · `pkg.module.write — description`      → `"write"`
        A dotted module path whose leaf is the stem.

      · `workbench_html.py — description`     → `"workbench_html"`
        A filename with a trailing source extension.  The
        extension is stripped so the caller can re-append it
        without producing `py.py`.

    Returns None when the line doesn't follow the
    `dotted.ident — separator — rest` shape.

    The check is structural, not regex-based:

      1. Split the line at the first occurrence of any known
         separator.
      2. Left of the separator must be a dotted identifier chain
         (each part is a valid Python identifier, with a trailing
         extension component permitted).
      3. Right of the separator must be non-empty (we're not
         accepting bare `foo.bar` with no description, because that
         shape is too likely to be prose).

    The last component of the dotted chain becomes the filename
    stem, *unless* it is a known source extension — in which case
    the second-to-last component is the stem.  `pkg.module.write
    — ...` → `write`;  `workbench_html.py — ...` → `workbench_html`;
    `commands/hijack.py — ...` → `hijack`.
    """
    for sep in _MODULE_SEPARATORS:
        if sep not in line:
            continue
        left, right = line.split(sep, 1)
        left = left.strip()
        right = right.strip()
        if not left or not right:
            continue
        parts = _split_dotted_path(left)
        if parts is None:
            continue

        # Filename-with-extension shape: `workbench_html.py`,
        # `commands/hijack.py`.  `_split_dotted_path` has already
        # split on every `.`, so `parts[-1]` is the extension
        # token and `parts[-2]` is the real stem.
        #
        # This branch is load-bearing: without it, a docstring
        # first line of `workbench_html.py — assemble the
        # workbench's HTML page.` yields stem `"py"`, and
        # `_derive_filename_from_python` appends `.py` to get
        # `"py.py"` — the exact bug this branch exists to fix.
        #
        # Requiring `len(parts) >= 2` keeps the bare-reference
        # case (`module — desc`) on the old path: `parts` is a
        # single-element list, `parts[-1]` is not treated as an
        # extension, and the stem is the module name.
        if (len(parts) >= 2
                and parts[-1].lower() in _KNOWN_SOURCE_EXTENSIONS):
            return parts[-2]
        return parts[-1]
    return None


def _split_dotted_path(text: str) -> Optional[list]:
    """Split a dotted-identifier chain into its components.

    Returns None when any component is not a valid identifier
    (which means `text` isn't a module path — it's prose that
    happens to contain a dot).

    `pkg.module` → `["pkg", "module"]`
    `a.b.c` → `["a", "b", "c"]`
    `foo bar` → None (contains a space)
    `1.2` → None (digits aren't identifiers)
    `self.foo` → `["self", "foo"]` (accepted — treat as hint)
    `workbench_html.py` → `["workbench_html", "py"]`
        (the trailing `py` is a valid identifier, so it survives
        this split; `_stem_from_module_reference` is where the
        extension-vs-stem decision is made)
    """
    if not text:
        return None
    # Path separators are also permitted: `commands/hijack.py` is a
    # legitimate reference in this project's docstrings.  Normalise
    # them to dots before splitting.
    normalised = text.replace("/", ".")
    parts = normalised.split(".")
    if not parts:
        return None
    for p in parts:
        # Every component must be an identifier or a known source
        # extension.  Empty components (`foo..bar`) are invalid.
        if not p:
            return None
        if p.isidentifier():
            continue
        # Trailing extension is allowed on the last component only —
        # and it must look like a filename extension, not prose.
        if p.lower() in {
            "py", "js", "mjs", "cjs", "jsx", "ts", "tsx",
            "md", "html", "css", "json", "yaml", "yml", "toml",
            "sh", "bash", "rs", "go", "rb", "php", "java",
            "kt", "swift", "dart", "sql",
        }:
            continue
        return None
    return parts


def _derive_filename_from_leading_comment(
        source_text: str, lang: str) -> Optional[str]:
    """Extract the leading block/line comment from non-Python
    content and derive a filename from a `package.module — ...` first
    line inside it.

    Returns None if there's no leading comment or the comment
    doesn't follow the module-reference pattern.
    """
    if not source_text:
        return None

    # Leading block comment: `/* ... */` at the very start (after
    # optional whitespace).  The `**`-style doc comments (JSDoc) are
    # also matched.
    m = re.match(r'\s*/\*{1,2}(.*?)\*/', source_text, re.DOTALL)
    if m is not None:
        body = m.group(1)
    else:
        # Leading line comments: one or more `// ...` lines at the
        # start.  Stop at the first non-`//` line.
        m = re.match(r'\s*((?://[^\n]*\n?)+)', source_text)
        if m is None:
            return None
        body = m.group(1)

    # Strip per-line comment markers (`*` for block comments,
    # `//` for line comments) and keep the text.
    lines = []
    for raw in body.split("\n"):
        s = raw.strip()
        if s.startswith("*"):
            s = s.lstrip("*").strip()
        elif s.startswith("//"):
            s = s[2:].strip()
        if s:
            lines.append(s)

    first_line = next((ln for ln in lines if ln), "")
    if not first_line:
        return None

    stem = _stem_from_module_reference(first_line)
    if stem is None:
        return None

    ext = _EXT_BY_LANG.get(lang, "")
    if not ext:
        return None
    return stem + ext


def _safe_relative_path(filename: str) -> Path:
    """Sanitize a declared filename into a relative path under out_dir.

    The recover pipeline's `header_path` may include subdirectories
    (`playgrounds/inpaint/pg_base.py`); we preserve them, matching
    the `--apply-to` behaviour. `..` components are refused so a
    malicious or confused filename cannot escape the output dir.
    """
    parts = []
    for part in (filename or "").replace("\\", "/").split("/"):
        if not part or part == ".":
            continue
        if part == "..":
            raise ValueError(
                f"filename escapes output dir: {filename!r}")
        parts.append(part)
    if not parts:
        raise ValueError(
            f"empty filename after sanitization: {filename!r}")
    return Path(*parts)


def _dedup_target(target: Path) -> Path:
    """Return a non-colliding sibling path: name (1).ext, name (2).ext."""
    if not target.exists():
        return target
    stem, suffix, parent = target.stem, target.suffix, target.parent
    n = 1
    while True:
        candidate = parent / f"{stem} ({n}){suffix}"
        if not candidate.exists():
            return candidate
        n += 1


def _send_and_wait(server, event: str, ack_name: str,
                   timeout: float) -> dict:
    batch_id = uuid.uuid4().hex[:12]
    server._broadcast(event, {"batch_id": batch_id})
    try:
        ack = server.wait_for_result(timeout=timeout)
    except queue.Empty:
        raise SystemExit(
            f"error: extension did not acknowledge {ack_name} within "
            f"{timeout:.0f}s")
    if ack.get("__ack") != ack_name:
        raise SystemExit(
            f"error: unexpected ack for {ack_name}: {ack!r}")
    if ack.get("batch_id") != batch_id:
        raise SystemExit(
            f"error: batch_id mismatch for {ack_name}: "
            f"{ack.get('batch_id')!r} != {batch_id!r}")
    return ack.get("result") or {}


def _write_download_ack(ack: dict, out_dir: Path,
                        preserve_path: bool, n_written: int) -> int:
    """Write one `download` ack to disk. Returns the updated counter.

    Shared by the interactive click path and `--all`.  Keeps every
    write rule (basename flattening, --preserve-path, overwrite,
    structural filename derivation) identical between the two modes.
    """
    filename = ack.get("filename") or "download.bin"
    b64 = ack.get("base64") or ""
    source = ack.get("source") or "?"
    lang = ack.get("lang") or ""
    try:
        data = base64.b64decode(b64)
    except Exception as e:
        print(f"  [skip] {filename}: invalid base64 ({e})",
              file=sys.stderr)
        return n_written

    # MODIFIED (2026-11-05): structural filename derivation.
    #
    # When the extension's prose-based derivation failed, the
    # extension sent a timestamped placeholder and marked the
    # source as 'lang-fallback'.  Try deriving the real name
    # from the code body's own docstring / leading comment
    # (structural parse, not regex over prose).  On success,
    # use the derived name and update `source` for the log.
    notes: list = []
    orig_filename = filename
    if source == "lang-fallback":
        try:
            body_text = data.decode("utf-8", errors="replace")
        except Exception:
            body_text = ""
        if body_text:
            derived = _derive_filename_from_body(body_text, lang)
            if derived:
                filename = derived
                source = "structural-docstring"
                notes.append(
                    f"renamed from {orig_filename} "
                    f"via structural analysis")
                print(
                    f"  [derived] {derived} "
                    f"(structural, lang={lang or '?'})",
                    file=sys.stderr)

    if preserve_path:
        try:
            rel = _safe_relative_path(filename)
        except ValueError as e:
            print(f"  [skip] {filename}: {e}",
                  file=sys.stderr)
            return n_written
    else:
        # Default: flatten to basename. Safe by construction
        # (basename has no path components), so a malicious
        # or confused declaration cannot escape out_dir.
        norm = (filename or "").replace("\\", "/")
        name = Path(norm).name
        if not name or name in (".", ".."):
            name = "download.bin"
        rel = Path(name)

    # Overwrite semantics: same path replaces whatever was
    # there. No ` (1)` suffix, so re-clicking a Download
    # button is idempotent. Matches `deeppeek recover
    # --apply-to`, which also overwrites.
    target = out_dir / rel
    existed = target.exists()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    except OSError as e:
        print(f"  [error] {filename}: write failed ({e})",
              file=sys.stderr)
        return n_written

    n_written += 1
    try:
        display = target.relative_to(out_dir)
    except ValueError:
        display = target
    if not preserve_path and filename and (
            "/" in filename or "\\" in filename):
        notes.append(f"declared {filename}")
    if existed:
        notes.append("overwrote")
    note = (", " + ", ".join(notes)) if notes else ""
    print(f"  [{n_written}] {display} "
          f"({len(data):,} bytes, source={source}{note})",
          file=sys.stderr)
    return n_written


def _run_all(server, args: argparse.Namespace, out_dir: Path,
             preserve_path: bool) -> int:
    """Ask the extension to enumerate every code block and write them.

    No click interception is installed.  The extension walks the
    active DeepSeek tab's `.md-code-block` elements, derives each
    filename with the same logic the click handler uses, POSTs each
    one as a `download` ack, and finally POSTs a `hijack-all` ack
    with the count and any per-block errors.
    """
    batch_id = uuid.uuid4().hex[:12]
    print(
        f"Requesting all code blocks via hijack-all "
        f"(port {args.port})...",
        file=sys.stderr,
    )
    server._broadcast(
        "hijack-all",
        {"batch_id": batch_id, "port": args.port},
    )

    n_written = 0
    final_result: Optional[dict] = None

    while True:
        ack = server.wait_for_result(timeout=None)
        if ack.get("__ack") == "download":
            n_written = _write_download_ack(
                ack, out_dir, preserve_path, n_written)
            continue
        if (ack.get("__ack") == "hijack-all"
                and ack.get("batch_id") == batch_id):
            final_result = ack.get("result") or {}
            break

    # Drain any download acks that arrived just after the final ack.
    while True:
        try:
            ack = server.wait_for_result(timeout=0.5)
        except queue.Empty:
            break
        if ack.get("__ack") == "download":
            n_written = _write_download_ack(
                ack, out_dir, preserve_path, n_written)

    count = int(final_result.get("count") or 0)
    total = int(final_result.get("total") or count)
    errors = final_result.get("errors") or []

    print(
        f"\n[hijack-all] wrote {n_written} file(s) "
        f"from {total} code block(s)",
        file=sys.stderr,
    )
    if errors:
        print(f"  {len(errors)} block(s) failed:", file=sys.stderr)
        for e in errors:
            print(
                f"    {e.get('path', '(unknown)')}: "
                f"{e.get('error', 'unknown')}",
                file=sys.stderr,
            )
        return 2
    if not final_result.get("success", True):
        print(
            f"  extension reported failure: "
            f"{final_result.get('reason', '(no reason)')}",
            file=sys.stderr,
        )
        return 2
    if n_written < count:
        print(
            f"  warning: extension posted {count} file(s), "
            f"but only {n_written} were written",
            file=sys.stderr,
        )
        return 2
    return 0


def register(sub: argparse._SubParsersAction) -> None:
    """Wire the `hijack` subcommand into argparse.

    Registers the parser, all flags, and `set_defaults(func=run)`
    so `cli.main`'s dispatch map can find the handler.
    """
    p = sub.add_parser(
        "hijack",
        help="Intercept DeepSeek code-block download buttons; write "
             "files to the current directory instead of ~/Downloads",
    )
    p.add_argument(
        "--dir", type=Path, default=None, metavar="PATH",
        help="directory to write intercepted files into "
             "(default: current working directory)",
    )
    p.add_argument(
        "--port", type=int, default=8765,
        help="extension SSE port (default: 8765)",
    )
    p.add_argument(
        "--timeout", type=float, default=30.0, metavar="SECONDS",
        help="how long to wait for the extension to connect (default: 30)",
    )
    p.add_argument(
        "--preserve-path", action="store_true",
        help="keep directory paths declared in the AI's prose. "
             "A block declared as `utils/paths.py` writes to "
             "<dir>/utils/paths.py (subdirectories created as "
             "needed). Default: flatten to basename, so the same "
             "block writes to <dir>/paths.py. Flattening is safe "
             "by construction: the basename has no path components, "
             "so a malicious or confused declaration cannot escape "
             "<dir>.",
    )
    p.add_argument(
        "--all", action="store_true",
        help="download every code block in the active DeepSeek tab "
             "and exit.  No click interception is installed; the "
             "extension enumerates the blocks, derives filenames, "
             "and POSTs each file to the CLI.  Honors "
             "--preserve-path and the same overwrite rules as the "
             "click path.",
    )
    p.set_defaults(func=run)


def run(args: argparse.Namespace) -> int:
    out_dir = (args.dir if args.dir is not None else Path.cwd()).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    preserve_path = bool(args.preserve_path)

    try:
        server = ExportServer(port=args.port)
        server.start()
    except OSError as e:
        if "Address already in use" in str(e):
            print(f"error: port {args.port} is already in use — is "
                  f"another `deeppeek` command running?", file=sys.stderr)
            print("  stop it first (Ctrl+C the other command), then retry.",
                  file=sys.stderr)
            return 1
        raise

    installed = False
    try:
        print(f"Waiting for extension on http://127.0.0.1:{args.port}/events "
              f"(up to {args.timeout:.0f}s)...", file=sys.stderr)
        if not server.wait_for_extension(timeout=args.timeout):
            print("error: no extension connected within timeout.",
                  file=sys.stderr)
            print("  make sure Zen is open, the extension is loaded, and a "
                  "deepseek.com tab is active.", file=sys.stderr)
            return 1

        if args.all:
            return _run_all(server, args, out_dir, preserve_path)

        result = _send_and_wait(
            server, "hijack-install", "hijack-install", args.timeout)
        if not result.get("success"):
            reason = result.get("reason") or "(no reason)"
            print(f"error: hijack install failed: {reason}",
                  file=sys.stderr)
            return 2
        installed = True

        mode_desc = (
            "preserve-path" if preserve_path else "flat (basename only)"
        )
        mode_desc += ", overwrites existing files"
        print(f"\nHijacker installed.", file=sys.stderr)
        print(f"Mode: {mode_desc}", file=sys.stderr)
        print(f"Downloads will be written to: {out_dir}", file=sys.stderr)
        print(f"Click any code-block 'Download' button in the DeepSeek tab.",
              file=sys.stderr)
        print(f"Press Ctrl+C to stop and uninstall.\n", file=sys.stderr)

        n_written = 0
        while True:
            ack = server.wait_for_result(timeout=None)
            if ack.get("__ack") != "download":
                continue
            n_written = _write_download_ack(
                ack, out_dir, preserve_path, n_written)

    except KeyboardInterrupt:
        print("\nStopping...", file=sys.stderr)
        return 0
    finally:
        if installed:
            try:
                _send_and_wait(
                    server, "hijack-uninstall", "hijack-uninstall", 3.0)
            except (SystemExit, queue.Empty):
                pass
        server.stop()
