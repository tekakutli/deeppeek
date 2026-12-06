"""BrowserBridge — orchestrates one chat completion through the extension."""
import os
import queue
import sys
import threading
import time
import uuid

from .models import DEFAULT_MODEL, resolve_model
from .serialize import serialize_messages


TAB_OPEN_TIMEOUT = 30.0
SUBMIT_TIMEOUT = 45.0
WATCH_START_TIMEOUT = 10.0
# Default wait after `open-tab` ack before submitting.  The old 2.0s
# value was chosen to mask slow tab loads; the submit path already
# retries 3× with a 2s backoff, so the initial wait only needs to
# cover the common "tab renders the composer in <500ms" case.  Slow
# loads are caught by the retry loop.
TAB_WAIT_DEFAULT = 0.5
WATCH_MAX_WAIT = 600.0

SITES: dict[str, str] = {
    "deepseek": "https://chat.deepseek.com/",
    "gemini": "https://gemini.google.com/app",
}
DEFAULT_SITE = "deepseek"

# How long the extension waits for ANY first content (thinking or
# answer) before declaring submit failure.  The historical 120s
# default was tuned for interactive DeepSeek use; reasoning models
# routinely think for 3-5 minutes on hard prompts.  10 min default,
# override with DEEPPEEK_FIRST_CONTENT_TIMEOUT_MS (milliseconds).
FIRST_CONTENT_TIMEOUT_MS = int(
    os.environ.get("DEEPPEEK_FIRST_CONTENT_TIMEOUT_MS", "600000")
)
# Hard cap on a single watch cycle (thinking + answer).  15 min
# default, override with DEEPPEEK_MAX_DURATION_MS (milliseconds).
DEFAULT_MAX_DURATION_MS = int(
    os.environ.get("DEEPPEEK_MAX_DURATION_MS", "900000")
)


class BridgeError(Exception):
    """Raised when the browser bridge cannot fulfill a request."""


class BrowserBridge:
    """Serialize + submit + stream one chat completion via the extension.

    One lock serializes requests against the single browser tab.
    Concurrent requests from aider (main chat + summarizer) queue.

    Tab selection is per-request: the constructor sets *defaults*,
    and each `stream()` / `complete()` call may pass a `tab_options`
    dict that overrides them.  Recognised keys:

        mode            "new" | "reuse_active" | "reuse_in_container"
                        | "by_id" | "by_name"
        container       str | None   (mode == "new" / "reuse_in_container")
        container_id    str | None   (mode == "new" / "reuse_in_container")
        tab_id          int | None   (mode == "by_id")
        tab_name        str | None   (mode == "by_name")
        site            "deepseek" | "gemini"  (legacy explicit override)
        navigate_home   bool         (mode == "by_id" / "by_name";
                                      navigate tab to the site's stock
                                      URL before submit)

    The target web chat *site* is derived from the `model` argument
    (via `daemon/models.py` `resolve_model()`), whose canonical names
    are `deepseek` (DeepSeek web) and `gemini` (Gemini web).  Unknown
    models fall back to `self.default_model` (the daemon's `--model`
    value), which itself defaults to `DEFAULT_MODEL`.  An explicit
    `site` in `tab_options` still wins for backward compatibility.

    `default_model` (added 2026-12-04): the daemon's `--model` value.
    Previously `--model` was purely cosmetic — it only appeared in the
    `--raw` startup banner.  When a client (aider, llama-swap peer,
    raw curl) sends a `model` field that doesn't resolve to a known
    site — including a stale name left over from an old registry, or
    no model field at all — the bridge now falls back to
    `default_model`'s site instead of `DEFAULT_SITE`.  This makes
    `deeppeek daemon --model gemini` actually route to Gemini even if
    the client sends `model: "gemini_model"` or nothing at all.

    Named tabs (2026-12-05)
    -----------------------
    The `by_id` mode pins to a numeric tab id (via `--reuse-tab-by` /
    `--fresh-tab-by`).  The `by_name` mode is the string-name analog:
    the user calls `deeppeek daemon --which-tab-gets-name NAME` while
    the target tab is focused, which asks the extension to remember
    NAME→tab_id in its in-memory map.  Subsequent requests can then
    pass `--reuse-tab-by-name NAME` (or `--fresh-tab-by-name NAME`)
    and the bridge resolves NAME to the current tab id via a
    `resolve-tab-name` SSE event at `_prepare_tab` time.  If the
    named tab has been closed, `resolve-tab-name` fails with a clear
    error, and the extension has already dropped the stale binding.

    The name map lives in the extension's background script; it does
    not survive a Firefox restart (by design — the user asked for an
    in-memory mapping).  It IS freed automatically when the named tab
    closes (`tabs.onRemoved` in `bg-bind.js`).

    `mode == "new"` opens a fresh tab for the resolved site (in
    `container` / `container_id` when given).  `reuse_active` targets
    whichever tab is focused (no tab id is sent).  `reuse_in_container`
    asks the extension to find an existing tab in the container
    (matching `site`) and reuse it, opening a new one only if none
    exists — the extension honours the `reuse: "if_exists"` field of
    the `open-tab` payload.  `by_id` skips `open-tab` entirely and
    pins to the given tab id; `by_name` does the same after a
    name→id resolve.  Site is otherwise ignored in both of those
    modes (the tab's URL determines its site), except that with
    `navigate_home: true` the extension navigates the tab to
    `SITES[site]` (the stock chat URL — `chat.deepseek.com/` or
    `gemini.google.com/app`), waits for `status: "complete"`, and
    then the daemon submits — giving each request a fresh chat
    context even when the tab is shared with a human or a prior
    request.  The extension reloads with `bypassCache` if the tab is
    already at the stock URL, so a stale SPA state can't survive.

    `get_active_tab()` is a read-only query used by
    `deeppeek daemon --which-tab` to discover a tab id to pass to
    `--reuse-tab-by` / `--fresh-tab-by`.  `assign_tab_name()` is the
    write counterpart used by `deeppeek daemon --which-tab-gets-name`
    to bind a string name to the focused tab.  Both use a
    non-blocking lock so they fail fast when a completion is in
    flight (they would otherwise race on the shared result queue).

    Server-side error banners (quota exhaustion, rate limits, model
    unavailable, context length) are surfaced as BridgeError by
    `_watch()` when the extension emits `reason: "error_banner"` with
    a structured `error` payload.  This prevents the daemon from
    silently returning the previous turn's assistant message as if
    it were the current reply — the browser-side error detector
    (injected-error-patterns.js) runs before any content extraction.
    """

    def __init__(
        self,
        server,
        *,
        default_mode: str = "new",
        default_container: str | None = None,
        default_container_id: str | None = None,
        default_tab_id: int | None = None,
        default_tab_name: str | None = None,
        default_navigate_home: bool = False,
        default_model: str | None = None,
        tab_wait: float = TAB_WAIT_DEFAULT,
        poll_interval_ms: int = 300,
        settle_ticks: int = 5,
        max_duration_ms: int = DEFAULT_MAX_DURATION_MS,
        first_content_timeout_ms: int = FIRST_CONTENT_TIMEOUT_MS,
    ):
        if default_mode not in (
                "new", "reuse_active", "reuse_in_container",
                "by_id", "by_name"):
            raise ValueError(f"unknown default_mode: {default_mode!r}")
        if default_navigate_home and default_mode not in (
                "by_id", "by_name"):
            raise ValueError(
                f"default_navigate_home=True requires default_mode "
                f"in ('by_id', 'by_name'), got {default_mode!r}")
        if default_mode == "by_name" and not default_tab_name:
            raise ValueError(
                "default_mode='by_name' requires default_tab_name")
        self.server = server
        self.default_mode = default_mode
        self.default_container = default_container
        self.default_container_id = default_container_id
        self.default_tab_id = default_tab_id
        self.default_tab_name = default_tab_name
        self.default_navigate_home = default_navigate_home
        # Fallback model name for site resolution when the request's
        # `model` field is absent or doesn't resolve to a known site.
        self.default_model = default_model or DEFAULT_MODEL
        self.tab_wait = tab_wait
        self.poll_interval_ms = poll_interval_ms
        self.settle_ticks = settle_ticks
        self.max_duration_ms = max_duration_ms
        self.first_content_timeout_ms = first_content_timeout_ms
        self._lock = threading.Lock()
        # Set by _prepare_tab; passed to submit/watch so they pin to
        # the same tab even if the user switches windows mid-request.
        self.tab_id: int | None = None

    # ---- public ----------------------------------------------------

    def complete(self, messages: list[dict], model: str,
                 tab_options: dict | None = None) -> str:
        """Blocking, non-streaming completion."""
        return "".join(self.stream(messages, model,
                                   tab_options=tab_options))

    def stream(self, messages: list[dict], model: str,
               tab_options: dict | None = None):
        """Generator of content deltas."""
        with self._lock:
            self._drain_queue()
            # Reset per-request state: a previous request's tab_id
            # must not leak into this one.
            self.tab_id = None
            try:
                self._prepare_tab(tab_options, model)
                prompt = serialize_messages(messages)
                self._submit(prompt)
                yield from self._watch()
            except BridgeError:
                raise
            except Exception as e:
                raise BridgeError(f"bridge failure: {e}") from e

    def get_active_tab(self) -> dict:
        """Ask the extension which tab is active.  Read-only.

        Returns the extension's reply verbatim:

            {"success": True,
             "tab_id": int,
             "url": str,
             "title": str | None,
             "cookie_store_id": str | None,
             "source": "active" | "only-supported"}

        or, on failure:

            {"success": False,
             "reason": str,
             "candidates": [{"tab_id": ..., "url": ..., "active": ...}]}

        Uses a non-blocking lock so ``--which-tab`` fails fast instead
        of queueing behind a long in-flight completion; the same
        result queue is shared with ``stream()``, so concurrency here
        would otherwise race the delta reader.
        """
        if not self._lock.acquire(blocking=False):
            raise BridgeError(
                "daemon is busy processing a chat completion; "
                "retry --which-tab once it's idle")
        try:
            return self._call("get-active-tab", {},
                              ack="get-active-tab", timeout=10.0)
        finally:
            self._lock.release()

    def assign_tab_name(self, name: str) -> dict:
        """Assign `name` to the currently-focused supported chat tab.

        Backs ``deeppeek daemon --which-tab-gets-name NAME``.  The
        extension stores ``name -> tab_id`` in its in-memory map
        (freed automatically when that tab closes; cleared on
        Firefox restart).  Returns the extension's reply verbatim:

            {"success": True,
             "name": str,
             "tab_id": int,
             "url": str,
             "title": str | None,
             "cookie_store_id": str | None}

        or, on failure (no focused supported tab, name already bound
        to a different tab, …):

            {"success": False, "reason": str, "existing_tab_id": int?}

        Uses a non-blocking lock so ``--which-tab-gets-name`` fails
        fast instead of queueing behind a long in-flight completion.
        """
        if not self._lock.acquire(blocking=False):
            raise BridgeError(
                "daemon is busy processing a chat completion; "
                "retry --which-tab-gets-name once it's idle")
        try:
            return self._call("assign-tab-name", {"name": name},
                              ack="assign-tab-name", timeout=10.0)
        finally:
            self._lock.release()

    # ---- internals -------------------------------------------------

    def _drain_queue(self) -> None:
        """Discard any queued acks from a previous (abandoned) request."""
        while True:
            try:
                self.server.result_queue.get_nowait()
            except queue.Empty:
                break

    def _resolve_tab_options(self, request_opts: dict | None,
                             model: str | None = None) -> dict:
        """Merge model-derived site + request-level tab options over
        daemon defaults.

        Priority (lowest to highest):
            1. `self.default_model`'s site (the daemon's `--model`),
               falling back to `DEFAULT_SITE` if that also doesn't
               resolve.
            2. `model`'s spec.site (via `resolve_model`), when the
               request carries a model that resolves to a known site.
            3. `request_opts["site"]` (legacy explicit override).

        Layer 1 (added 2026-12-04) is what makes `--model` actually
        matter: a request with no `model` field, or with a model name
        that doesn't resolve (e.g. a stale llama-swap peer name),
        falls back to the daemon's `--model` instead of the hard-coded
        `DEFAULT_SITE`.
        """
        # Layer 1: daemon's --model site (defaults to DEFAULT_MODEL
        # if --model was never passed, which itself has a site).
        default_spec = resolve_model(self.default_model)
        initial_site = default_spec.site or DEFAULT_SITE
        opts = {
            "mode": self.default_mode,
            "site": initial_site,
            "container": self.default_container,
            "container_id": self.default_container_id,
            "tab_id": self.default_tab_id,
            "tab_name": self.default_tab_name,
            "navigate_home": self.default_navigate_home,
        }
        # Layer 2: model-derived site (per-request override).
        if model:
            spec = resolve_model(model)
            if spec.site is not None:
                opts["site"] = spec.site
        # Layer 3: explicit request_opts (backward compat).
        if request_opts:
            for key in ("mode", "site", "container", "container_id",
                        "tab_id", "tab_name", "navigate_home"):
                if key in request_opts and request_opts[key] is not None:
                    opts[key] = request_opts[key]
        if opts["mode"] not in (
                "new", "reuse_active", "reuse_in_container",
                "by_id", "by_name"):
            raise BridgeError(f"unknown tab mode: {opts['mode']!r}")
        if opts["site"] not in SITES:
            raise BridgeError(f"unknown site: {opts['site']!r}")
        if opts["navigate_home"] and opts["mode"] not in (
                "by_id", "by_name"):
            raise BridgeError(
                f"navigate_home is only valid with mode 'by_id' or "
                f"'by_name' (got mode={opts['mode']!r})")
        return opts

    def _prepare_tab(self, request_opts: dict | None = None,
                     model: str | None = None) -> None:
        opts = self._resolve_tab_options(request_opts, model)
        mode = opts["mode"]
        site = opts["site"]
        url = SITES[site]

        if mode == "reuse_active":
            print("[daemon] reusing active tab", file=sys.stderr)
            return

        if mode == "by_id":
            if opts["tab_id"] is None:
                raise BridgeError(
                    "tab mode 'by_id' requires a tab_id")
            self.tab_id = int(opts["tab_id"])
            print(f"[daemon] targeting tab {self.tab_id}",
                  file=sys.stderr)
            if opts.get("navigate_home"):
                # `url` here is SITES[site] for the site resolved from
                # `model` or `self.default_model`.  This is the one
                # place `by_id` honours `site`, because navigation
                # needs a concrete target URL.
                self._navigate_home(url)
            return

        if mode == "by_name":
            if not opts.get("tab_name"):
                raise BridgeError(
                    "tab mode 'by_name' requires a tab_name")
            self._resolve_tab_name(opts["tab_name"])
            if opts.get("navigate_home"):
                self._navigate_home(url)
            return

        # mode is "new" or "reuse_in_container"
        payload: dict = {"url": url, "site": site}
        container_desc = ""
        if opts.get("container"):
            payload["container"] = opts["container"]
            container_desc = f" in container {opts['container']!r}"
        elif opts.get("container_id"):
            payload["container_id"] = opts["container_id"]
            container_desc = (
                f" in container-id {opts['container_id']!r}")

        if mode == "reuse_in_container":
            if not container_desc:
                raise BridgeError(
                    "tab mode 'reuse_in_container' requires "
                    "container or container_id")
            payload["reuse"] = "if_exists"
            print(
                f"[daemon] find-or-open {site} tab{container_desc}",
                file=sys.stderr,
            )
        else:
            print(
                f"[daemon] opening new {site} tab{container_desc}",
                file=sys.stderr,
            )

        result = self._call(
            "open-tab",
            payload,
            ack="open-tab",
            timeout=TAB_OPEN_TIMEOUT,
        )
        # The extension acks with `success: false` when, e.g., the
        # requested container name doesn't resolve or matches more
        # than one container.
        if not result.get("success"):
            raise BridgeError(
                f"open-tab failed: "
                f"{result.get('reason') or '(no reason)'}"
            )
        self.tab_id = result.get("tab_id")
        cs_id = result.get("cookie_store_id")
        reused = bool(result.get("reused"))
        detail = f"tab {self.tab_id} -> {result.get('url')}"
        if cs_id:
            detail += f"  (container: {cs_id})"
        if reused:
            detail += "  [reused]"
        print(f"[daemon] opened {detail}", file=sys.stderr)
        if self.tab_wait > 0:
            time.sleep(self.tab_wait)

    def _resolve_tab_name(self, name: str) -> None:
        """Ask the extension to resolve `name` to a tab id, and set
        `self.tab_id`.

        Backs the `by_name` mode (`--reuse-tab-by-name` /
        `--fresh-tab-by-name`).  The extension owns the name map
        (in-memory in its background script).  On failure — name
        never assigned, or the named tab has since been closed — the
        extension replies with `success: false` and, for the
        "unknown name" case, a `known_names` list so the error is
        actionable.
        """
        print(f"[daemon] resolving tab name {name!r}", file=sys.stderr)
        result = self._call(
            "resolve-tab-name",
            {"name": name},
            ack="resolve-tab-name",
            timeout=10.0,
        )
        if not result.get("success"):
            reason = result.get("reason") or "(no reason)"
            known = result.get("known_names") or []
            msg = f"tab name {name!r} not resolvable: {reason}"
            if known:
                msg += f"  (known names: {', '.join(map(repr, known))})"
            raise BridgeError(msg)
        new_tab_id = result.get("tab_id")
        if new_tab_id is None:
            raise BridgeError(
                f"resolve-tab-name {name!r}: no tab_id in reply")
        self.tab_id = int(new_tab_id)
        print(
            f"[daemon] resolved name {name!r} -> tab {self.tab_id} "
            f"-> {result.get('url')}",
            file=sys.stderr,
        )

    def _navigate_home(self, url: str) -> None:
        """Ask the extension to navigate the pinned tab to `url` (the
        site's stock chat URL) and wait for the page to finish
        loading.

        Backs `--fresh-tab-by` and `--fresh-tab-by-name`.  Identical
        tab targeting to `--reuse-tab-by` / `--reuse-tab-by-name`,
        plus a `tabs.update({url})` navigation (or
        `tabs.reload({bypassCache})` when the tab is already at the
        stock URL) so the SPA hydrates a clean conversation view
        before the daemon submits.
        """
        if self.tab_id is None:
            raise BridgeError("cannot navigate: no tab pinned")
        print(f"[daemon] navigating tab {self.tab_id} -> {url}",
              file=sys.stderr)
        result = self._call(
            "navigate-tab",
            {"tab_id": self.tab_id, "url": url},
            ack="navigate-tab",
            timeout=TAB_OPEN_TIMEOUT,
        )
        if not result.get("success"):
            raise BridgeError(
                f"navigate-tab failed: "
                f"{result.get('reason') or '(no reason)'}"
            )
        new_tab_id = result.get("tab_id")
        if new_tab_id is not None:
            self.tab_id = int(new_tab_id)
        detail = f"[daemon] navigated tab {self.tab_id} -> " \
                 f"{result.get('url')}"
        if result.get("reason"):
            detail += f"  ({result['reason']})"
        print(detail, file=sys.stderr)
        if self.tab_wait > 0:
            time.sleep(self.tab_wait)

    def _submit(self, prompt: str) -> None:
        print(f"[daemon] submitting {len(prompt):,} chars", file=sys.stderr)
        payload = {"text": prompt}
        if self.tab_id is not None:
            payload["tab_id"] = self.tab_id
        last_error: Exception | None = None
        for attempt in range(3):
            if attempt > 0:
                time.sleep(2.0)
                print(
                    f"[daemon] submit retry {attempt}/2", file=sys.stderr,
                )
            try:
                result = self._call(
                    "submit", payload,
                    ack="submit", timeout=SUBMIT_TIMEOUT,
                )
            except BridgeError as e:
                last_error = e
                continue
            if result.get("success"):
                return
            last_error = BridgeError(
                f"submit failed: {result.get('reason') or '(no reason)'}"
            )
        raise BridgeError(f"submit failed after retries: {last_error}")

    def _watch(self):
        batch_id = uuid.uuid4().hex[:12]
        print("[daemon] starting watch", file=sys.stderr)
        watch_payload = {
            "batch_id": batch_id,
            "include_forked": False,
            "poll_interval_ms": self.poll_interval_ms,
            "settle_ticks": self.settle_ticks,
            "max_duration_ms": self.max_duration_ms,
            "first_content_timeout_ms": self.first_content_timeout_ms,
        }
        if self.tab_id is not None:
            watch_payload["tab_id"] = self.tab_id
        self.server._broadcast("watch", watch_payload)

        # Wait for the watch start ack.
        deadline = time.monotonic() + WATCH_START_TIMEOUT
        started = False
        while time.monotonic() < deadline:
            try:
                msg = self.server.wait_for_result(timeout=0.5)
            except queue.Empty:
                continue
            if (msg.get("__ack") == "watch"
                    and msg.get("batch_id") == batch_id):
                started = True
                break
        if not started:
            raise BridgeError("watch start ack not received")

        # Consume deltas until watch-done.
        total = 0
        watch_start = time.monotonic()
        max_wait = max(
            WATCH_MAX_WAIT, (self.max_duration_ms / 1000.0) + 10.0
        )
        deadline = watch_start + max_wait
        last_heartbeat = watch_start
        while time.monotonic() < deadline:
            try:
                msg = self.server.wait_for_result(timeout=0.5)
            except queue.Empty:
                now = time.monotonic()
                if now - last_heartbeat >= 10.0:
                    print(
                        f"[daemon] still waiting for content "
                        f"({now - watch_start:.0f}s elapsed, "
                        f"{total:,} chars so far) — browser is "
                        f"generating (thought phase)",
                        file=sys.stderr,
                    )
                    last_heartbeat = now
                continue
            if msg.get("batch_id") != batch_id:
                continue
            ack = msg.get("__ack")
            if ack == "watch-delta":
                delta = msg.get("delta", "")
                if delta:
                    total += len(delta)
                    last_heartbeat = time.monotonic()
                    yield delta
            elif ack == "watch-rewrite":
                content = msg.get("content", "")
                print(
                    f"[daemon] watch-rewrite ({len(content)} chars) — "
                    f"passing through",
                    file=sys.stderr,
                )
                total += len(content)
                last_heartbeat = time.monotonic()
                yield content
            elif ack == "watch-done":
                reason = msg.get("reason")

                # Structured error from the extension's error-banner
                # detector (injected-error-patterns.js).  Checked
                # BEFORE the total==0 branch: if stale content was
                # emitted before the banner appeared, we still want
                # to surface the error (an error always wins over a
                # partial reply).
                error = msg.get("error")
                if error:
                    err_cat = error.get("category", "unknown")
                    err_text = error.get("text", "(no text)")
                    err_hint = error.get("hint") or ""
                    err_msg = (
                        f"Site error [{err_cat}]: {err_text}"
                    )
                    if err_hint:
                        err_msg += f" — {err_hint}"
                    if total > 0:
                        err_msg += (
                            f" (discarding {total:,} chars of "
                            f"stale content already emitted)"
                        )
                    raise BridgeError(err_msg)

                if total == 0:
                    if reason == "submit_failed":
                        raise BridgeError(
                            "submit appears to have been blocked — no "
                            "new message appeared in the chat within "
                            "10s of pressing Enter. Common causes:\n"
                            "  · a userscript intercepted the Enter "
                            "keypress (e.g. Anti-recall)\n"
                            "  · another browser extension is "
                            "listening on the composer\n"
                            "  · the chat tab is not responsive\n"
                            "Try disabling interfering userscripts, or "
                            "reloading the chat tab (F5), then "
                            "retry."
                        )
                    if reason == "no_first_content":
                        raise BridgeError(
                            "model produced no output within the "
                            "first-content timeout — the prompt may "
                            "not have been submitted, or the web UI "
                            "is not streaming to IndexedDB. Check the "
                            "tab.  (Raise "
                            "DEEPPEEK_FIRST_CONTENT_TIMEOUT_MS if the "
                            "thinking phase is legitimately long.)"
                        )
                    if reason in (
                            "no_deepseek_tab",
                            "no_chat_tab",
                            "no_target_tab",
                            "no_supported_tab",
                            "pinned tab closed or navigated away",
                    ):
                        raise BridgeError(
                            "the chat tab closed or navigated away mid-watch"
                        )
                    if reason == "poll_error":
                        raise BridgeError(
                            "watch poll errored — see browser console"
                        )
                    print(
                        f"[daemon] WARNING: watch done with 0 chars "
                        f"(reason={reason!r})",
                        file=sys.stderr,
                    )
                else:
                    print(
                        f"[daemon] watch done ({total:,} chars, "
                        f"reason={reason!r})",
                        file=sys.stderr,
                    )
                return

        raise BridgeError(
            f"watch timed out after {max_wait:.0f}s "
            f"(received {total:,} chars)"
        )

    def _call(
        self,
        event: str,
        payload: dict,
        *,
        ack: str,
        timeout: float,
    ) -> dict:
        batch_id = uuid.uuid4().hex[:12]
        self.server._broadcast(event, {**payload, "batch_id": batch_id})
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                msg = self.server.wait_for_result(timeout=0.5)
            except queue.Empty:
                continue
            if (msg.get("__ack") == ack
                    and msg.get("batch_id") == batch_id):
                return msg.get("result") or {}
        raise BridgeError(f"{ack} ack not received within {timeout}s")