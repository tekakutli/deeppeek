"""Model registry — maps the model name aider sends to a ModelSpec."""
from dataclasses import dataclass


@dataclass(frozen=True)
class ModelSpec:
    id: str
    site: str | None = None
    max_input_tokens: int = 128_000
    max_output_tokens: int = 8_192


REGISTRY: dict[str, ModelSpec] = {
    "deepseek-web": ModelSpec(id="deepseek-web", site="deepseek"),
    "deepseek-reasoner-web": ModelSpec(
        id="deepseek-reasoner-web", site="deepseek"),
    "gemini-web": ModelSpec(id="gemini-web", site="gemini"),
    # llama-swap-facing aliases.  These exist so a user can pick the
    # browser site with `--model` instead of a separate `--site` flag.
    # Register both names in llama-swap/config.yaml `peers:` — both
    # entries point at the same daemon port; the daemon uses the
    # model field to pick the web chat site.
    "deeppeek_model": ModelSpec(id="deeppeek_model", site="deepseek"),
    "gemini_model": ModelSpec(id="gemini_model", site="gemini"),
}

DEFAULT_MODEL = "deepseek-web"


def resolve_model(name: str) -> ModelSpec:
    """Return the ModelSpec for ``name``, stripping any provider prefix.

    aider sends ``openai/<model>``.  Strip the prefix and look up the
    bare name.  Unknown models get a default spec with ``site=None``,
    so the bridge falls back to its daemon-wide default site.  No
    up-front rejection, because aider's ``--model`` flag can be any
    string.
    """
    bare = (name or "").split("/", 1)[-1] or DEFAULT_MODEL
    return REGISTRY.get(bare, ModelSpec(id=bare))