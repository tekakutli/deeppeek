"""Install / uninstall the native messaging host manifest for the
DSX extension.

Firefox on Linux expects the manifest at
`~/.mozilla/native-messaging-hosts/<name>.json`.  The manifest's
`path` must be an absolute path to an executable.  We write a tiny
shell wrapper next to the manifest that invokes *this* Python
(sys.executable) with the host module — so the host runs in the
same venv as `deeppeek` itself.

Usage:

    python -m deeppeek.extension.native.install          # install
    python -m deeppeek.extension.native.install --uninstall

Run this once after installing/updating deeppeek.  Re-run after
changing venvs (the wrapper bakes the current interpreter path in).

Flatpak Firefox note
--------------------
Flatpak'd Firefox cannot read `~/.mozilla/native-messaging-hosts/`;
it sees `~/.var/app/org.mozilla.firefox/.mozilla/native-messaging-hosts/`
instead.  The installer prints the expected path so you can copy
the two files there if needed.
"""
from __future__ import annotations

import argparse
import json
import stat
import sys
from pathlib import Path

HOST_NAME = "deeppeek_llm"
EXTENSION_ID = "dsx@local"   # matches manifest.json's gecko.id


def _firefox_hosts_dir() -> Path:
    if sys.platform == "darwin":
        return (Path.home()
                / "Library/Application Support/Mozilla/"
                  "NativeMessagingHosts")
    return Path.home() / ".mozilla" / "native-messaging-hosts"


def _wrapper_script(python: str) -> str:
    # `-u` because the protocol is length-prefixed binary; unbuffered
    # stdout avoids any chance of the reply being stuck in a buffer
    # if the process exits early.
    return (
        "#!/bin/sh\n"
        f"exec {shell_quote(python)} -u "
        f"-m deeppeek.extension.native.host\n"
    )


def shell_quote(s: str) -> str:
    if not s:
        return "''"
    if all(c.isalnum() or c in "/._-" for c in s):
        return s
    return "'" + s.replace("'", "'\\''") + "'"


def install():
    hosts_dir = _firefox_hosts_dir()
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

    print(f"Installed native host manifest: {manifest_path}")
    print(f"Wrapper:                        {wrapper}")
    print(f"Python interpreter:             {sys.executable}")
    print()
    print("If you run Firefox under Flatpak, copy the two files above to:")
    print("  ~/.var/app/org.mozilla.firefox/.mozilla/native-messaging-hosts/")
    print()
    print("Then reload the extension in about:debugging and click")
    print("'Test native host' in the extension's options page.")


def uninstall():
    hosts_dir = _firefox_hosts_dir()
    for name in (f"{HOST_NAME}.json", f"{HOST_NAME}.sh"):
        p = hosts_dir / name
        try:
            p.unlink()
            print(f"Removed: {p}")
        except FileNotFoundError:
            pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--uninstall", action="store_true")
    args = ap.parse_args()
    if args.uninstall:
        uninstall()
    else:
        install()


if __name__ == "__main__":
    main()