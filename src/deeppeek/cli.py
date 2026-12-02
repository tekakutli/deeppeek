"""Top-level CLI dispatcher.  Subcommand bodies live in commands/<name>.py.

Lazy subcommand loading: only the command module for the subcommand
being run is imported.  Full-parser construction (which imports every
command module) is reserved for `--help`, `--version`, and
unknown-subcommand error paths.

Subcommands are discovered dynamically from `commands/*.py` (skipping
files starting with `_`), keeping lazy loading intact while avoiding
manual registration in `cli.py` for every new command.

Script discovery is deferred: parser construction never triggers
`llm_scripts` discovery.  Discovery runs only when the user actually
names a script via `--script <NAME>` on the `editor` subcommand.
This keeps bare `deeppeek` quiet even when `~/.deeppeek/scripts/`
holds unrelated .py files that aren't LLM scripts.
"""
import argparse
import importlib
import sys
from pathlib import Path

from . import __version__

_COMMANDS_DIR = Path(__file__).resolve().parent / "commands"
_COMMAND_OVERRIDES: dict[str, str] = {}


def _discover_subcommand_modules() -> dict[str, str]:
    """Return `{cli_command_name: module_stem}` for public `commands/*.py`."""
    discovered: dict[str, str] = {}
    if _COMMANDS_DIR.is_dir():
        for entry in sorted(_COMMANDS_DIR.iterdir()):
            if not entry.is_file() or entry.suffix != ".py":
                continue
            stem = entry.stem
            if stem.startswith("_"):
                continue
            cmd_name = stem.replace("_", "-")
            discovered[cmd_name] = stem
    discovered.update(_COMMAND_OVERRIDES)
    return discovered


def _load_command(name: str, modules: dict[str, str] | None = None):
    subcommands = _discover_subcommand_modules() if modules is None else modules
    if name not in subcommands:
        raise KeyError(f"unknown subcommand: {name!r}")
    return importlib.import_module(
        f".commands.{subcommands[name]}",
        package=__package__,
    )


def _new_root_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="deeppeek",
        description="Capture DeepSeek conversations into markdown and "
                    "drive the chat composer from the CLI.",
    )
    p.add_argument("--version", action="version",
                   version=f"deeppeek {__version__}")
    p.add_argument("-v", "--verbose", action="store_true",
                   help="verbose diagnostics to stderr")
    return p


def _build_full_parser(modules: dict[str, str] | None = None) -> argparse.ArgumentParser:
    """Full parser — imports every command module.

    Only used for --help, --version, and unknown-subcommand error
    paths.

    `editor` is registered with `script_name=None`, which tells it
    not to look up any script's `register_flags` — so no `llm_scripts`
    discovery happens during parser build.  If the user actually runs
    `editor --script <NAME>`, `_build_targeted_parser` re-registers
    `editor` with the real peeked name and discovery happens there.
    """
    subcommands = _discover_subcommand_modules() if modules is None else modules
    p = _new_root_parser()
    sub = p.add_subparsers(dest="command", required=True)
    for name in subcommands:
        mod = _load_command(name, subcommands)
        if name == "editor":
            mod.register(sub, script_name=None)
        else:
            mod.register(sub)
    return p


def _build_targeted_parser(
    command: str,
    argv=None,
    modules: dict[str, str] | None = None,
) -> argparse.ArgumentParser:
    """Parser registering only `command`'s subparser.

    For `editor`, the parser is built with the `--script` value
    peeked from `argv` so the target script can install its own
    flags via `register_flags(parser)` before argparse runs.

    The peek default is `None`, not `"passthrough"` — so
    `deeppeek editor "text"` (no `--script`) skips discovery
    entirely, while `deeppeek editor --script foo "text"` triggers
    it for `foo` only.  `argparse` still defaults `args.script` to
    `"passthrough"` inside the editor subparser, so the runtime
    behaviour is unchanged.
    """
    subcommands = _discover_subcommand_modules() if modules is None else modules
    p = _new_root_parser()
    sub = p.add_subparsers(dest="command", required=True)
    mod = _load_command(command, subcommands)
    if command == "editor":
        script_name = _peek_flag_value(argv or [], "--script", None)
        mod.register(sub, script_name=script_name)
    else:
        mod.register(sub)
    return p


def _peek_subcommand(argv: list[str]) -> str | None:
    for tok in argv:
        if tok in ("-v", "--verbose"):
            continue
        if tok.startswith("-"):
            return None
        return tok
    return None


def _peek_flag_value(argv, flag, default=None):
    """Pre-parse peek: return the value argparse would assign to
    `--flag`, or `default` if absent.

    Handles `--flag value` and `--flag=value`.  Last occurrence
    wins, matching argparse's `store` action.  Stops at `--` so a
    positional argument that literally contains the flag string is
    not misread.  Values starting with `-` are ignored (argparse
    will reject them; we don't pre-parse a phantom script name).
    """
    seen = None
    i, n = 0, len(argv)
    while i < n:
        tok = argv[i]
        if tok == "--":
            break
        if tok == flag:
            if i + 1 < n:
                cand = argv[i + 1]
                if not cand.startswith("-") or cand == "-":
                    seen = cand
                i += 2
                continue
        elif tok.startswith(flag + "="):
            seen = tok[len(flag) + 1:]
        i += 1
    return seen if seen is not None else default


def main(argv=None) -> int:
    # Best-effort, transparent setup for the DSX browser extension:
    # write the Firefox native-messaging manifest on first use so
    # the user never runs a separate install step.  No-op if Firefox
    # isn't present or the manifest is already current.  Wrapped in
    # try/except so it can never break the CLI.
    try:
        from .extension.native.install import ensure_installed
        ensure_installed(quiet=True)
    except Exception:
        pass

    argv = sys.argv[1:] if argv is None else list(argv)

    verbose = False
    i = 0
    while i < len(argv) and argv[i] in ("-v", "--verbose"):
        verbose = True
        i += 1
    if i < len(argv) and argv[i] == "scripts":
        scripts_cmd = _load_command("scripts")
        return scripts_cmd.dispatch(argv[i + 1:], verbose=verbose)

    subcommands = _discover_subcommand_modules()
    subcmd = _peek_subcommand(argv)

    if subcmd is not None and subcmd in subcommands:
        parser = _build_targeted_parser(subcmd, argv, subcommands)
    else:
        parser = _build_full_parser(subcommands)

    args = parser.parse_args(argv)
    try:
        return _load_command(args.command, subcommands).run(args)
    except KeyboardInterrupt:
        print("\nCancelled.", file=sys.stderr)
        return 1
