#!/usr/bin/env python3
"""GTK4 workflow + text-prompt selector matching comfy_server.py."""
from __future__ import annotations

import importlib.util
import json
import os
import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent


def _load_comfy_common():
    common_path = _HERE / "_comfy_common.py"
    spec = importlib.util.spec_from_file_location(
        "deeppeek_comfy_common", str(common_path)
    )
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load _comfy_common from {common_path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules.setdefault(spec.name, mod)
    spec.loader.exec_module(mod)
    return mod


def _load_module_from_candidates(module_name: str, candidates: list[Path], error_msg: str):
    for cand in candidates:
        res = cand.resolve()
        if res.is_file():
            spec = importlib.util.spec_from_file_location(module_name, str(res))
            if spec is not None and spec.loader is not None:
                mod = importlib.util.module_from_spec(spec)
                sys.modules.setdefault(spec.name, mod)
                spec.loader.exec_module(mod)
                return mod
    raise FileNotFoundError(error_msg)


def _load_prompt_ui(bridge_path: Path):
    env_ui = os.environ.get("DEEPPEEK_COMFY_PROMPT_UI")
    candidates = [Path(os.path.expanduser(env_ui))] if env_ui else []
    candidates.extend([
        bridge_path.parent / "comfy_prompt_ui.py",
        _HERE / "comfy_prompt_ui.py",
    ])
    return _load_module_from_candidates(
        "comfy_prompt_ui_shared",
        candidates,
        "Could not locate comfy_prompt_ui.py",
    )


def prompt_for_comfy_options(image_label: str = "Image") -> dict | None:
    common = _load_comfy_common()
    bridge = common.load_comfy_bridge()
    bridge_file = Path(getattr(bridge, "__file__", common.COMFY_BRIDGE_PATH)).resolve()
    ui_mod = _load_prompt_ui(bridge_file)
    server_mod = common.load_comfy_server()

    meta = server_mod.get_workflow_metadata()
    options = list(meta.get("options", []))
    if not options:
        raise RuntimeError(
            "No UI-format workflows found in comfy_workflow_ui/. "
            "Add a .json there and retry."
        )

    text_workflows = set(meta.get("text_workflows", []))
    default_workflow = meta.get("default", "")

    selected_workflow, text_prompt = ui_mod.run_workflow_dialog(
        application_id="local.deeppeek.comfy.prompt",
        title_text=f"Comfy img2img — {image_label}",
        workflow_options=options,
        text_workflows=text_workflows,
        default_workflow=default_workflow,
        workflow_label_text="Workflow (--workflow)",
        text_placeholder="Text prompt for this workflow...",
        sway_guard_start=bridge.start_sway_focus_guard,
        sway_guard_stop=bridge.stop_sway_focus_guard,
    )
    if not selected_workflow:
        return None

    return {
        "submitted": True,
        "workflow": selected_workflow,
        "text": text_prompt,
    }


def main() -> int:
    label = sys.argv[1] if len(sys.argv) > 1 and sys.argv[1].strip() else "Image"
    choice = prompt_for_comfy_options(label)
    if choice is None:
        print(json.dumps({"submitted": False}))
        return 1
    print(json.dumps(choice, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())