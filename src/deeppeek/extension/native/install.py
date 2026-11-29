"""Install / uninstall the native messaging host manifest for the
DSX extension.

Firefox on Linux expects the manifest at
`~/.mozilla/native-messaging-hosts/<name>.json`.  The manifest's
`path` must be an absolute path to an executable.  We write a tiny
shell wrapper next to the manifest that invokes *this* Python
(sys.executable) with the host module — so the host runs in the
same venv as `deeppeek` itself.

Usage:

    python -m deeppeek.extension.native.install            # install
    python -m deeppeek.extension.native.install --check    # report
    python -m deeppeek.extension.native.install --uninstall

You normally don't need to run any of these: `deeppeek.cli.main()`
calls `ensure_installed()` on every invocation, so the manifest is
created automatically on first use.  The explicit commands remain
for debugging and uninstall.

Flatpak Firefox
---------------
Flatpak'd Firefox reads
`~/.var/app/org.mozilla.firefox/.mozilla/native-messaging-hosts/`
instead of `~/.mozilla/native-messaging-hosts/`.  If that profile
directory exists, we install to both locations so a single machine
can host both Firefox flavours without surprise.
"""
from __future__ import annotations

import argparse
import json
import stat
import sys
from pathlib import Path

HOST_NAME = "deeppeek_llm"
EXTENSION_ID = "dsx@local"   # matches manifest.json's gecko.id


# ---- location discovery ------------------------------------------

def _primary_hosts_dir() -> Path:
    if sys.platform == "darwin":
        return (Path.home()
                / "Library/Application Support/Mozilla/"
                  "NativeMessagingHosts")
    return Path.home() / ".mozilla" / "native-messaging-hosts"


def _flatpak_hosts_dir() -> Path:
    return (Path.home() / ".var/app/org.mozilla.firefox"
            / ".mozilla/native-messaging-hosts")


def _detected_hosts_dirs() -> list[Path]:
    """Return hosts-dirs whose *parent* profile directory exists, i.e.
    Firefox (normal or Flatpak) has been run on this machine.  Used by
    `ensure_installed()` so we don't scatter config into places no
    Firefox will ever look.  An empty list means "no Firefox here".
    """
    out: list[Path] = []
    primary = _primary_hosts_dir()
    if primary.parent.exists():          # ~/.mozilla exists
        out.append(primary)
    fp = _flatpak_hosts_dir()
    if fp.parent.parent.exists():        # ~/.var/app/org.mozilla.firefox
        out.append(fp)
    return out


# ---- file writing ------------------------------------------------

def shell_quote(s: str) -> str:
    if not s:
        return "''"
    if all(c.isalnum() or c in "/._-" for c in s):
        return s
    return "'" + s.replace("'", "'\\''") + "'"


def _wrapper_script(python: str) -> str:
    return (
        "#!/bin/sh\n"
        f"exec {shell_quote(python)} -u "
        f"-m deeppeek.extension.native.host\n"
    )


def _write_one(hosts_dir: Path) -> Path:
    hosts_dir.mkdir(parents=True, exist_ok=True)

    wrapper = hosts_dir / f"{HOST_NAME}.sh"
    wrapper.write_text(_wrapper_script(sys.executable))
    wrapper.chmod(
        wrapper.stat().st_mode
        | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    manifest_path = hosts_dir / f"{HOST_NAME}.json"
    manifest_path.write_text(json.dumps({
        "name": HOST_NAME,
        "description":
            "deeppeek llm_scripts bridge for the DSX browser extension",
        "path": str(wrapper),
        "type": "stdio",
        "allowed_extensions": [EXTENSION_ID],
    }, indent=2))
    return manifest_path


def _is_up_to_date(hosts_dir: Path) -> bool:
    """Manifest exists, wrapper exists, wrapper points at our current
    interpreter, and that interpreter still exists."""
    manifest_path = hosts_dir / f"{HOST_NAME}.json"
    wrapper = hosts_dir / f"{HOST_NAME}.sh"
    if not manifest_path.exists() or not wrapper.exists():
        return False
    try:
        m = json.loads(manifest_path.read_text())
    except Exception:
        return False
    if m.get("path") != str(wrapper):
        return False
    try:
        wtext = wrapper.read_text()
    except Exception:
        return False
    if shell_quote(sys.executable) not in wtext:
        return False
    if not Path(sys.executable).exists():
        return False
    return True


# ---- public API --------------------------------------------------

def install(quiet: bool = False) -> list[Path]:
    """Write the manifest + wrapper to every detected Firefox profile
    dir; fall back to the primary dir if none detected (explicit
    `install` should always produce something)."""
    dirs = _detected_hosts_dirs() or [_primary_hosts_dir()]
    written = [_write_one(d) for d in dirs]
    if not quiet:
        for p in written:
            print(f"Installed native host manifest: {p}")
        print(f"Python interpreter:             {sys.executable}")
        print()
        print("Reload the extension in about:debugging, then click")
        print("'Test native host' in the extension's options page.")
    return written


def ensure_installed(quiet: bool = True) -> bool:
    """Idempotent.  Safe to call on every CLI invocation — a hit is
    just two stat() calls and a JSON read per detected dir.

    No Firefox detected on this machine → no-op, returns True.

    Returns True if, after the call, every detected hosts-dir is
    up to date.  Returns False if writing any dir raised (e.g. EACCES).
    Never raises.
    """
    dirs = _detected_hosts_dirs()
    if not dirs:
        return True
    try:
        for d in dirs:
            if not _is_up_to_date(d):
                _write_one(d)
        return True
    except Exception as e:
        if not quiet:
            print(f"warning: native host auto-install failed: {e}",
                  file=sys.stderr)
        return False


def uninstall():
    # Uninstall from every plausible dir, detected or not, so a stale
    # copy in an untouched location is still removed.
    dirs = _detected_hosts_dirs()
    if _primary_hosts_dir() not in dirs:
        dirs.append(_primary_hosts_dir())
    if _flatpak_hosts_dir() not in dirs:
        dirs.append(_flatpak_hosts_dir())
    for d in dirs:
        for name in (f"{HOST_NAME}.json", f"{HOST_NAME}.sh"):
            p = d / name
            try:
                p.unlink()
                print(f"Removed: {p}")
            except FileNotFoundError:
                pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--uninstall", action="store_true")
    ap.add_argument("--check", action="store_true",
                    help="report status without changing anything")
    args = ap.parse_args()
    if args.uninstall:
        uninstall()
    elif args.check:
        dirs = _detected_hosts_dirs()
        if not dirs:
            print("no Firefox detected — nothing to check")
            return
        for d in dirs:
            ok = _is_up_to_date(d)
            print(f"{'OK     ' if ok else 'MISSING'} {d}")
    else:
        install()


if __name__ == "__main__":
    main()
