"""Hot-reload the running extension via the existing SSE channel.

Equivalent to clicking Reload in about:debugging for a temporary
add-on.  Relies on the extension handling a `reload` SSE event by
acking via POST /export and then calling browser.runtime.reload()
(see bg-sse.js).

The ack lets us return as soon as the extension has confirmed the
signal, instead of sleeping for a fixed grace period.  Total wall
time is dominated by the extension's EventSource reconnect latency
(~500ms-1s while idle); the ack round-trip itself is <50ms on
localhost.
"""
import queue
import sys
import uuid

from ..transport.server import ExportServer

CONNECT_TIMEOUT_S = 5.0
ACK_TIMEOUT_S = 2.0


def reload_extension() -> int:
    try:
        server = ExportServer(port=8765, watch_mode=False)
        server.start()
    except OSError as e:
        if "Address already in use" in str(e):
            print(
                "error: another deeppeek CLI is running on port 8765",
                file=sys.stderr,
            )
            print(
                "  stop it first (the reload signal goes through that "
                "server's SSE stream)",
                file=sys.stderr,
            )
            return 1
        raise

    try:
        if not server.wait_for_extension(CONNECT_TIMEOUT_S):
            print(
                "error: no deeppeek extension connected on "
                "http://127.0.0.1:8765/events",
                file=sys.stderr,
            )
            print(
                "  load it via about:debugging \u2192 Load Temporary "
                "Add-on (or `deeppeek extension dev` for instructions)",
                file=sys.stderr,
            )
            return 1

        # Route the ack through register_pending(batch_id) so it can't
        # collide with any other __ack traffic the extension might emit
        # (e.g. a config ack racing our reload).
        batch_id = f"reload-{uuid.uuid4().hex[:8]}"
        pending = server.register_pending(batch_id)
        try:
            server._broadcast("reload", {"batch_id": batch_id})
            try:
                ack = pending.get(timeout=ACK_TIMEOUT_S)
            except queue.Empty:
                ack = None
        finally:
            server.unregister_pending(batch_id)

        if ack is None:
            print(
                "warning: reload signal sent, but the extension did "
                "not ack within %.0fs" % ACK_TIMEOUT_S,
                file=sys.stderr,
            )
            print(
                "  check the extension console; the reload may still "
                "have fired",
                file=sys.stderr,
            )
            return 0

        if ack.get("__ack") != "reload":
            print(
                f"warning: unexpected ack from extension: {ack!r}",
                file=sys.stderr,
            )
            return 0

        print("Reload requested \u2014 check the extension console.")
        return 0
    finally:
        server.stop()