"""`deeppeek tabs` — list the currently selected (highlighted) browser tabs.

Read-only query: asks the extension for the tabs the user has
highlighted (Ctrl+click / Shift+click — or just the active tab when
only one is selected).  Never opens, closes, navigates, or mutates
any tab.

Transport is the same one `pipe` uses: `submit_request` over the
short-lived ExportServer on 8765, routed through a running daemon's
`/internal/relay` endpoint if one is bound on the target port.

"Selected" semantics (Firefox `tabs.query({highlighted: true})`):
  - when one tab is focused, that tab is `highlighted: true`
  - when the user Ctrl+clicked / Shift+clicked a group, every tab in
    the group is `highlighted: true`; the focused one is also
    `active: true`

Scope flags:
  (default)        highlighted tabs in the current window
  --all-windows    highlighted tabs across every window
  --active         only the single active (focused) tab — shortcut
                   for the case where the user has a multi-selection
                   but you want just the focused tab

Output modes (mutually exclusive):
  (default)  human-readable, two lines per tab (id + active marker
             + title on line 1, URL on line 2, column-aligned)
  --json     JSON array of {tab_id, url, title, active, window_id,
             cookie_store_id}
  --urls     URLs only, one per line

Exit codes:
  0  success (empty list is still success — see stderr note)
  1  transport/connection failure or extension-side query error
  3  argument error
"""
import argparse
import json
import sys

from ._composer import submit_request


def register(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser(
        "tabs",
        help="List the currently selected (highlighted) browser tabs",
    )
    scope = p.add_mutually_exclusive_group()
    scope.add_argument(
        "--all-windows", action="store_true",
        help="query highlighted tabs across every browser window "
             "(default: current window only).  Use --json to see "
             "which window_id each tab came from.",
    )
    scope.add_argument(
        "--active", action="store_true",
        help="return only the single active (focused) tab, ignoring "
             "any multi-selection.  Useful when the user has "
             "Ctrl+clicked a group but you want just the focused tab.",
    )
    fmt = p.add_mutually_exclusive_group()
    fmt.add_argument(
        "--json", action="store_true", dest="as_json",
        help="emit a JSON array of full tab objects.  Fields: "
             "tab_id, url, title, active, window_id, cookie_store_id.  "
             "Scriptable: `deeppeek tabs --json | jq -r '.[].url'`.",
    )
    fmt.add_argument(
        "--urls", action="store_true",
        help="emit just the URLs, one per line.  Convenience alias "
             "for `--json | jq -r '.[].url'`.",
    )
    p.add_argument(
        "--timeout", type=float, default=30.0, metavar="SECONDS",
        help="how long to wait for the extension to connect and "
             "acknowledge (default: 30)",
    )
    p.add_argument("--port", type=int, default=8765)
    p.set_defaults(func=run)


def _print_human(tabs: list[dict]) -> None:
    """Two lines per tab, column-aligned.  `active` marks the focused
    tab; a blank marker means it's a non-focused member of a
    multi-selection."""
    for t in tabs:
        tab_id = t.get("tab_id", "?")
        marker = "active" if t.get("active") else "      "
        title = t.get("title") or "(untitled)"
        url = t.get("url") or "(no url)"
        print(f"  {tab_id:>6}  {marker}  {title}")
        print(f"  {'':>6}  {'':6}  {url}")


def _print_json(tabs: list[dict]) -> None:
    print(json.dumps(tabs, indent=2))


def _print_urls(tabs: list[dict]) -> None:
    for t in tabs:
        url = t.get("url")
        if url:
            print(url)


def run(args: argparse.Namespace) -> int:
    # argparse enforces scope + format mutual exclusion; the only
    # cross-group check is the no-op default.  Nothing else to validate.

    payload = {
        "active_only": bool(args.active),
        "all_windows": bool(args.all_windows),
    }

    rc, result = submit_request(
        "get-selected-tabs",
        payload,
        timeout=args.timeout, ack_name="get-selected-tabs",
        port=args.port,
    )

    if rc == 1:
        # transport / connection failure — submit_request already
        # printed its own diagnostics to stderr.
        return 1

    if rc == 2:
        print(
            f"error: {result.get('reason') or 'extension query failed'}",
            file=sys.stderr,
        )
        return 1

    tabs = (result or {}).get("tabs") or []

    if not tabs:
        # A valid state (e.g. no browser window is focused).  Still
        # emit the empty-formatted output so scripts see the right
        # shape; the human notice goes to stderr.
        print(
            "No tabs returned (nothing highlighted, or no browser "
            "window is focused).",
            file=sys.stderr,
        )
        if args.as_json:
            print("[]")
        return 0

    if args.as_json:
        _print_json(tabs)
    elif args.urls:
        _print_urls(tabs)
    else:
        _print_human(tabs)
    return 0