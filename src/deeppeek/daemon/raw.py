"""OpenAI-compatible endpoint mode (`deeppeek daemon --raw`) for llama-swap."""
import argparse

from .models import DEFAULT_MODEL
from .server import serve


def register_raw_flags(parser: argparse.ArgumentParser) -> None:
    """Register `--raw` on the `daemon` parser."""
    parser.add_argument(
        "--raw",
        action="store_true",
        help="run as a llama-swap-ready OpenAI-compatible HTTP "
             "endpoint (bypassing llm_scripts) and print ONLY the "
             "final response content to stdout with no text wrapper.",
    )


def run_raw(
    args: argparse.Namespace,
    *,
    bridge,
    port: int,
    stderr,
    stdout,
) -> int:
    """Serve the OpenAI-compatible `/v1/chat/completions` and
    `/v1/models` API with `print_output=True` so ONLY the model's
    final response content goes to stdout."""
    base = f"http://127.0.0.1:{port}/v1"
    print("", file=stderr)
    print(
        f"[daemon --raw] OpenAI-compatible endpoint ready: {base}",
        file=stderr,
    )
    print(
        f"[daemon --raw] default model: {getattr(args, 'model', DEFAULT_MODEL)}",
        file=stderr,
    )
    print(
        f"[daemon --raw] llama-swap cmd example: "
        f"deeppeek daemon --raw --port {port} --model <model>",
        file=stderr,
    )
    print("", file=stderr)

    # print_output=True writes only the assistant reply content to
    # stdout (without wrapper text), while operational logs stay on
    # stderr.  raw_mode=True closes the HTTP connection after SSE
    # completion so clients that wait on EOF (such as Emacs url.el)
    # deliver the response immediately without affecting standard
    # `deeppeek daemon`.
    serve(bridge, port=port, print_output=True, raw_mode=True)
    _ = stdout
    return 0
