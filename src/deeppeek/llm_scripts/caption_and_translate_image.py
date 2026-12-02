"""llm_scripts.caption_and_translate_image — chain `caption_image` into
`translate_or_fix_clipboard` on an image, defaulting directly to
`Text Extractor` without opening the prompt selector GUI.

Pipeline:
  1. Resolve the image and use `Text Extractor` (unless `caption_prompt` is
     already provided in `ctx`) to get extracted text via `caption_image`.
  2. Feed that extracted text into `translate_or_fix_clipboard` using the
     active LLMClient so non-English text is translated to fluent English
     (or existing English is grammar/spelling-fixed), then deliver the
     final result via `translate_or_fix_clipboard.on_response`.
"""
from __future__ import annotations

try:
    from . import caption_image as _caption_mod
    from . import translate_or_fix_clipboard as _translate_mod
except ImportError:  # pragma: no cover — standalone import fallback
    from deeppeek.llm_scripts import caption_image as _caption_mod
    from deeppeek.llm_scripts import translate_or_fix_clipboard as _translate_mod

NAME = "caption_and_translate_image"
DESCRIPTION = "Extract text from an image via Text Extractor, then translate/fix English"
requires_llm = False

DEFAULT_IMAGE_PROMPT_LABEL = "Text Extractor"


def register_flags(parser):
    _caption_mod.register_flags(parser)


def ctx_from_args(args):
    return _caption_mod.ctx_from_args(args)


def build_prompt(input_value, ctx: dict) -> str:
    caption_ctx = dict(ctx)
    if not (caption_ctx.get("caption_prompt") or "").strip():
        caption_ctx["caption_prompt"] = DEFAULT_IMAGE_PROMPT_LABEL
    prompt_text = _caption_mod.build_prompt(input_value, caption_ctx)
    ctx.update(caption_ctx)
    return prompt_text


def _get_llm_client(ctx: dict):
    client = ctx.get("_llm_client")
    if client is not None:
        return client
    from deeppeek.llm import LLMClient

    kwargs = {}
    model = (ctx.get("model") or "").strip()
    if model and "vl" not in model.lower() and "vision" not in model.lower():
        kwargs["model"] = model
    return LLMClient(**kwargs)


def on_response(response: str, ctx: dict) -> str:
    # 1. Run caption_image without opening an intermediate Emacs buffer;
    #    the final translated/fixed output will open via translate_or_fix_clipboard.
    caption_ctx = dict(ctx)
    if not (caption_ctx.get("caption_prompt") or "").strip():
        caption_ctx["caption_prompt"] = DEFAULT_IMAGE_PROMPT_LABEL
    caption_ctx["open_emacs"] = False
    raw_caption = _caption_mod.on_response(response, caption_ctx)
    ctx.update(caption_ctx)

    if not raw_caption or raw_caption.startswith("__ERROR__:"):
        return raw_caption

    # 2. Chain into translate_or_fix_clipboard
    translate_prompt = _translate_mod.build_prompt(raw_caption, ctx)
    client = _get_llm_client(ctx)
    translated = client.call(
        translate_prompt,
        max_tokens=2048,
        temperature=0.2,
        tag=f"native:{NAME}",
    )
    if translated is None:
        reason = getattr(client, "last_error", None) or "LLM returned no reply"
        raise RuntimeError(f"translate_or_fix_clipboard stage failed: {reason}")

    return _translate_mod.on_response(translated, ctx)
