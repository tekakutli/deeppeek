"""Model registry — maps the model name aider sends to a ModelSpec.

SINGLE SOURCE OF TRUTH for model names inside deeppeek.  Everything
that needs a default model name derives it from this module:

    · daemon/cli.py   `--model` default      (via DEFAULT_MODEL)
    · daemon/raw.py   startup banner         (via DEFAULT_MODEL)
    · llm/client.py   DEFAULT_LLM_MODEL      (re-exported)
    · answer.py       `--model` default      (transitively via llm)
    · editor.py       `--model` default      (transitively via llm)

Relation to `bridge.py` — where the URLs live
---------------------------------------------
The `site` field on each `ModelSpec` is a *routing key*, not a URL.
The concrete chat URLs are defined in `daemon/bridge.py`:

    SITES = {
        "deepseek": "https://chat.deepseek.com/",
        "gemini":   "https://gemini.google.com/app",
    }

`resolve_model(name).site` is used by `BrowserBridge._prepare_tab`
(and `_navigate_home`) to look up `SITES[site]` and decide which web
chat to open or navigate to.  Therefore:

    · A ModelSpec's `site` MUST be a key in `bridge.SITES`.
    · Changing a chat URL is a one-line edit in `bridge.SITES`.
    · Adding a new site requires touching both files: register a
      model name here whose `site` matches a new key, AND add that
      key to `bridge.SITES` with its URL.
    · Renaming the canonical model names (e.g. `deepseek` →
      `deeppeek`) is a `REGISTRY`-only change here, because `site`
      values are what `bridge.SITES` is keyed by, and those stay
      stable.

To rename a model, change it in `REGISTRY` here.  That's the whole
change inside deeppeek.

External caveat — llama-swap.  If you route deeppeek's HTTP traffic
through llama-swap (`~/files/org/dotfiles/llama-swap/config.yaml`),
llama-swap's `peers:` entries must use the same model names, because
llama-swap forwards the request body verbatim and the daemon
resolves the `model` field via `resolve_model()`.  llama-swap's
config is an external file that deeppeek cannot edit; keeping it in
sync is your responsibility.
"""
from dataclasses import dataclass


@dataclass(frozen=True)
class ModelSpec:
    id: str
    site: str | None = None
    max_input_tokens: int = 128_000
    max_output_tokens: int = 8_192


REGISTRY: dict[str, ModelSpec] = {
    # ---- canonical names ------------------------------------------
    "deepseek": ModelSpec(id="deepseek", site="deepseek"),
    "gemini": ModelSpec(id="gemini", site="gemini"),
}

# Canonical default model name.  Used by the daemon's `--model` flag
# default and by `llm/client.py`'s `DEFAULT_LLM_MODEL`.  Must be a
# key in `REGISTRY` above.
DEFAULT_MODEL = "deepseek"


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