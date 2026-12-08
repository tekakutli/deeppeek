"""llm_scripts.comfy_image — run a ComfyUI img2img workflow on an image,
log it, and open the result in a running Emacs buffer.
"""
from __future__ import annotations

try:
    from ._comfy_common import (
        ctx_from_comfy_args as ctx_from_args,
        load_comfy_server,
        prompt_via_gui,
        register_comfy_flags,
        resolve_input_image,
        run_comfy_on_response,
    )
except ImportError:  # pragma: no cover — standalone import fallback
    from deeppeek.llm_scripts._comfy_common import (  # type: ignore[no-redef]
        ctx_from_comfy_args as ctx_from_args,
        load_comfy_server,
        prompt_via_gui,
        register_comfy_flags,
        resolve_input_image,
        run_comfy_on_response,
    )

NAME = "comfy_image"
DESCRIPTION = (
    "Run a ComfyUI img2img workflow on an image, log it, and open the result in Emacs"
)
requires_llm = False


def register_flags(parser):
    register_comfy_flags(parser)


def build_prompt(input_value, ctx: dict) -> str:
    server = load_comfy_server()

    img_path = resolve_input_image(input_value, ctx)
    if img_path is None:
        raise FileNotFoundError(
            f"Could not resolve an image from input={input_value!r} "
            f"or ctx keys={list(ctx.keys())}"
        )
    ctx["_resolved_image_path"] = str(img_path)

    workflow = (ctx.get("comfy_workflow") or "").strip() or None
    text_prompt = (ctx.get("comfy_text") or "").strip() or None

    if workflow is None:
        gui_workflow, gui_text = prompt_via_gui(img_path.name)
        if not gui_workflow:
            raise ValueError("No workflow selected in GUI; aborting")
        workflow = gui_workflow
        if gui_text:
            text_prompt = gui_text

    # Metadata tells us whether this workflow demands text; the catalog
    # (UI-restricted) is what the GUI offers, but a CLI user may pass
    # --comfy-workflow for an API-only stem (escape hatch). We only
    # enforce the text requirement when the server will enforce it.
    meta = server.get_workflow_metadata()
    if workflow in set(meta.get("text_workflows", [])) and not text_prompt:
        raise ValueError(
            f"Workflow {workflow!r} requires a text prompt (--comfy-text)"
        )

    ctx["_resolved_workflow"] = workflow
    ctx["_resolved_text_prompt"] = text_prompt
    ctx["_resolved_comfy_url"] = (
        (ctx.get("comfy_url") or "").strip()
        or getattr(server, "COMFYUI_URL", "http://127.0.0.1:8188")
    )

    # Return value is informational; run_comfy_on_response reads ctx.
    return f"comfy workflow={workflow} image={img_path}"


def on_response(response: str, ctx: dict) -> str:
    return run_comfy_on_response(response, ctx)