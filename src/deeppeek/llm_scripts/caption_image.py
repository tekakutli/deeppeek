"""llm_scripts.caption_image — caption an image via caption_server.py,
append to /tmp/captions.txt, and open the result in a running Emacs buffer.
"""
from __future__ import annotations

try:
    from ._caption_common import (
        ctx_from_caption_args as ctx_from_args,
        load_bridge,
        prompt_via_gui,
        register_caption_flags,
        resolve_image_path,
        resolve_model,
        run_caption_on_response,
    )
except ImportError:  # pragma: no cover — standalone import fallback
    from deeppeek.llm_scripts._caption_common import (  # type: ignore[no-redef]
        ctx_from_caption_args as ctx_from_args,
        load_bridge,
        prompt_via_gui,
        register_caption_flags,
        resolve_image_path,
        resolve_model,
        run_caption_on_response,
    )

NAME = "caption_image"
DESCRIPTION = "Caption an image via caption_server.py, log it, and open in Emacs"
requires_llm = False


def register_flags(parser):
    register_caption_flags(parser, default_prompt_desc="caption_server DEFAULT_PROMPT_LABEL")


def build_prompt(input_value, ctx: dict) -> str:
    bridge = load_bridge()
    server = bridge.load_caption_server()

    img_path = resolve_image_path(input_value, ctx)
    ctx["_resolved_image_path"] = str(img_path)

    label = (ctx.get("caption_prompt") or "").strip() or None
    question = (ctx.get("caption_question") or "").strip() or None

    if label is None:
        gui_label, gui_question = prompt_via_gui(img_path.name)
        if gui_label:
            label = gui_label
            if gui_question:
                question = gui_question
        else:
            label = getattr(server, "DEFAULT_PROMPT_LABEL", "Descriptive")

    prompt_text = server.get_prompt_text(label, question=question)
    if prompt_text is None:
        raise ValueError(f"Prompt {label!r} requires a question (--question)")

    ctx["_resolved_prompt_label"] = label
    ctx["_resolved_question"] = question
    ctx["_resolved_model"] = resolve_model(server, ctx)
    return prompt_text


def on_response(response: str, ctx: dict) -> str:
    return run_caption_on_response(response, ctx)
