"""Shared tab-hint flags for commands that forward to the daemon.

Both `deeppeek answer` and `deeppeek editor` accept the same set of
mutually-related flags for choosing which browser tab the daemon
targets:

    --new-tab               open a fresh tab (default)
    --reuse-tab             reuse whichever tab is focused
    --reuse-tab-in NAME     reuse-or-open a tab in container NAME
    --reuse-tab-by TAB_ID   pin to this exact tab id
    --reuse-tab-by-name NAME
                            pin to the tab named NAME (as assigned
                            by `deeppeek daemon --which-tab-gets-name
                            NAME`); the name->tab_id resolution
                            happens in the extension at request time
    --fresh-tab-by TAB_ID   pin to this exact tab id AND navigate it
                            to the site's stock URL before submitting
    --fresh-tab-by-name NAME
                            pin to the tab named NAME AND navigate it
                            to the site's stock URL before submitting
    --container NAME        new tab in container NAME
    --container-id ID       new tab in raw cookieStoreId ID

Site selection is not a tab hint.  The `--model` value determines
which web chat site the daemon targets:

    --model deepseek    → DeepSeek (chat.deepseek.com)
    --model gemini      → Gemini (gemini.google.com)

Canonical names are defined in `daemon/models.py` `REGISTRY`.  Both
are registered as llama-swap peers pointing at the same deeppeek
daemon (see the external
`~/files/org/dotfiles/llama-swap/config.yaml` — that file is not
read by deeppeek but must list matching names under `peers:` if you
route through llama-swap).

`--reuse-tab-by`, `--fresh-tab-by`, `--reuse-tab-by-name`, and
`--fresh-tab-by-name` complement `deeppeek daemon --which-tab` and
`deeppeek daemon --which-tab-gets-name`, which print the id and the
name of the currently-focused chat tab respectively.  Scriptable:

    TAB=$(deeppeek daemon --which-tab)
    deeppeek answer --reuse-tab-by "$TAB" --model gemini "hi"

    NAME=$(deeppeek daemon --which-tab-gets-name work)
    deeppeek answer --reuse-tab-by-name "$NAME" --model gemini "hi"

Name-based pinning is useful when the numeric tab id changes (tab
close + reopen, container shuffle, browser restart), but the
extension's in-memory name map is also cleared on Firefox restart —
so a name is stable for the lifetime of the Firefox session.

Tab hints only take effect when `--url` points at the deeppeek
daemon.  Intermediaries (llama-swap etc.) must preserve the
`deeppeek` request-body field for the hints to reach the daemon.
"""
import sys


def register_tab_flags(p):
    """Add the tab-hint flags to argparse parser `p`."""
    mode_group = p.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--new-tab", action="store_true",
        help="Open a new chat tab for this request (default).",
    )
    mode_group.add_argument(
        "--reuse-tab", action="store_true",
        help="Reuse the currently active chat tab.",
    )
    mode_group.add_argument(
        "--reuse-tab-in", default=None, metavar="NAME",
        help="Reuse an existing tab in the named container, or open "
             "one if none exists.  Requires the daemon and extension "
             "to support reuse (see project docs).",
    )
    mode_group.add_argument(
        "--reuse-tab-by", type=int, default=None, metavar="TAB_ID",
        help="Pin to this exact browser tab id (as reported by "
             "`deeppeek daemon --which-tab`).  Skips open-tab "
             "entirely, so it works across container lines — the "
             "tab's container is whatever it already is.  Mutually "
             "exclusive with the other tab-selection flags.  The id "
             "is only valid while that tab remains open.",
    )
    mode_group.add_argument(
        "--reuse-tab-by-name", default=None, metavar="NAME",
        help="Pin to the browser tab named NAME (as assigned by "
             "`deeppeek daemon --which-tab-gets-name NAME`).  "
             "String-name analog of --reuse-tab-by.  The name->tab_id "
             "resolution happens in the extension at request time.  "
             "Mutually exclusive with the other tab-selection flags.",
    )
    mode_group.add_argument(
        "--fresh-tab-by", type=int, default=None, metavar="TAB_ID",
        help="Pin to this exact browser tab id AND first navigate "
             "that tab to the site's stock chat URL "
             "(`chat.deepseek.com/` for DeepSeek, "
             "`gemini.google.com/app` for Gemini — derived from "
             "`--model`) before submitting.  The daemon reloads "
             "with bypassCache when the tab is already at the stock "
             "URL, so each request gets a genuinely fresh "
             "conversation.  Identical tab targeting to "
             "--reuse-tab-by.  Mutually exclusive with the other "
             "tab-selection flags.",
    )
    mode_group.add_argument(
        "--fresh-tab-by-name", default=None, metavar="NAME",
        help="Pin to the browser tab named NAME AND first navigate "
             "that tab to the site's stock chat URL before "
             "submitting.  String-name analog of --fresh-tab-by.  "
             "The name->tab_id resolution happens in the extension "
             "at request time.  Mutually exclusive with the other "
             "tab-selection flags.",
    )
    p.add_argument(
        "--container", default=None, metavar="NAME",
        help="Open a new tab in the named Firefox/Zen container.  "
             "Mutually exclusive with --container-id and every "
             "tab-selection flag.",
    )
    p.add_argument(
        "--container-id", default=None, metavar="ID",
        help="Open a new tab in the container with this raw "
             "cookieStoreId (e.g. 'firefox-container-3').  "
             "Mutually exclusive with --container and every "
             "tab-selection flag.",
    )


def build_tab_hints(args):
    """Translate parsed tab flags into a `deeppeek.tab` payload.

    Returns None when no tab hint was given; otherwise a dict with at
    least `mode`.  Site selection is not represented here — the
    daemon derives it from the `model` field of the request (see
    `daemon/models.py`).  Raises SystemExit(1) — printing to stderr —
    on invalid combinations.

    Both commands call this before any network work, so bad
    combinations fail fast without opening tabs or binding ports.

    `--fresh-tab-by-name` produces
    `{"mode": "by_name", "tab_name": NAME, "navigate_home": true}`;
    `--reuse-tab-by-name` produces the same shape with
    `"navigate_home": false`.  The daemon resolves `tab_name` to a
    concrete tab id at `_prepare_tab` time via a `resolve-tab-name`
    SSE event.
    """
    def _err(msg: str):
        print(f"error: {msg}", file=sys.stderr)
        raise SystemExit(1)

    if args.container and args.container_id:
        _err("--container and --container-id are mutually exclusive")

    if args.fresh_tab_by is not None:
        if args.container or args.container_id:
            _err("--fresh-tab-by cannot be combined with --container "
                 "or --container-id (the target tab already has its "
                 "own container)")
        return {"mode": "by_id", "tab_id": args.fresh_tab_by,
                "navigate_home": True}

    if args.fresh_tab_by_name is not None:
        if args.container or args.container_id:
            _err("--fresh-tab-by-name cannot be combined with "
                 "--container or --container-id (the target tab "
                 "already has its own container)")
        name = args.fresh_tab_by_name.strip()
        if not name:
            _err("--fresh-tab-by-name NAME is empty (whitespace-only)")
        return {"mode": "by_name", "tab_name": name,
                "navigate_home": True}

    if args.reuse_tab_by is not None:
        if args.container or args.container_id:
            _err("--reuse-tab-by cannot be combined with --container "
                 "or --container-id (the target tab already has its "
                 "own container)")
        return {"mode": "by_id", "tab_id": args.reuse_tab_by,
                "navigate_home": False}

    if args.reuse_tab_by_name is not None:
        if args.container or args.container_id:
            _err("--reuse-tab-by-name cannot be combined with "
                 "--container or --container-id (the target tab "
                 "already has its own container)")
        name = args.reuse_tab_by_name.strip()
        if not name:
            _err("--reuse-tab-by-name NAME is empty (whitespace-only)")
        return {"mode": "by_name", "tab_name": name,
                "navigate_home": False}

    if args.reuse_tab:
        if args.container or args.container_id:
            _err("--reuse-tab cannot be combined with --container or "
                 "--container-id (reuse targets the active tab, "
                 "whose container is whatever it already is)")
        return {"mode": "reuse_active"}

    if args.reuse_tab_in:
        if args.container or args.container_id:
            _err("--reuse-tab-in and --container/--container-id are "
                 "mutually exclusive — --reuse-tab-in already selects "
                 "a container")
        return {"mode": "reuse_in_container",
                "container": args.reuse_tab_in}

    if args.container:
        return {"mode": "new", "container": args.container}

    if args.container_id:
        return {"mode": "new", "container_id": args.container_id}

    if args.new_tab:
        return {"mode": "new"}

    return None