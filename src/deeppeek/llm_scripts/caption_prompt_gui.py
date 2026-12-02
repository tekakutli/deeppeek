#!/usr/bin/env python3
"""GTK4 prompt and optional question selector matching caption.py / caption_server.py."""
from __future__ import annotations

import importlib.util
import json
import os
import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_CANDIDATE_BRIDGES = [
    _HERE / "caption_bridge.py",
    _HERE / ".." / "caption_bridge.py",
    Path(
        "/home/tekakutli/files/org/dotfiles/input_controller/krita_plugin/"
        "kritomatic/kritomatic_xremap/scripts/caption_bridge.py"
    ),
]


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


def _load_bridge():
    env_path = os.environ.get("DEEPPEEK_CAPTION_BRIDGE")
    candidates = [Path(os.path.expanduser(env_path))] if env_path else []
    candidates.extend(_CANDIDATE_BRIDGES)
    return _load_module_from_candidates(
        "caption_bridge_shared",
        candidates,
        "Could not locate caption_bridge.py",
    )


def _load_prompt_ui(bridge_path: Path):
    env_ui = os.environ.get("DEEPPEEK_CAPTION_PROMPT_UI")
    candidates = [Path(os.path.expanduser(env_ui))] if env_ui else []
    candidates.extend([
        bridge_path.parent / "caption_prompt_ui.py",
        _HERE / "caption_prompt_ui.py",
    ])
    return _load_module_from_candidates(
        "caption_prompt_ui_shared",
        candidates,
        "Could not locate caption_prompt_ui.py",
    )


def _load_server_module(bridge):
    env_server = os.environ.get("DEEPPEEK_CAPTION_SERVER")
    if env_server:
        return bridge.load_caption_server(Path(os.path.expanduser(env_server)))
    return bridge.load_caption_server()


def prompt_for_caption_options(image_label: str = "Image") -> dict | None:
    bridge = _load_bridge()
    bridge_file = Path(getattr(bridge, "__file__", _CANDIDATE_BRIDGES[-1])).resolve()
    ui_mod = _load_prompt_ui(bridge_file)
    server_mod = _load_server_module(bridge)

    raw_prompts = list(getattr(server_mod, "PROMPTS", {}).keys())
    if not raw_prompts:
        raise RuntimeError("No prompts found in caption_server.py")

    options = bridge.build_prompt_options(raw_prompts)
    question_prompts = set(getattr(server_mod, "QUESTION_PROMPTS", set()))
    default_prompt = bridge.resolve_default_prompt(server_mod, options)

    selected_prompt, question = ui_mod.run_prompt_dialog(
        application_id="local.deeppeek.caption.prompt",
        title_text=f"Caption — {image_label}",
        prompt_options=options,
        question_prompts=question_prompts,
        default_prompt=default_prompt,
        prompt_label_text="Prompt mode (--prompt)",
        question_placeholder="Enter question for this image...",
        sway_guard_start=bridge.start_sway_focus_guard,
        sway_guard_stop=bridge.stop_sway_focus_guard,
    )
    if not selected_prompt:
        return None

    return {
        "submitted": True,
        "prompt": selected_prompt,
        "question": question,
    }


def main() -> int:
    label = sys.argv[1] if len(sys.argv) > 1 and sys.argv[1].strip() else "Image"
    choice = prompt_for_caption_options(label)
    if choice is None:
        print(json.dumps({"submitted": False}))
        return 1
    print(json.dumps(choice, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
