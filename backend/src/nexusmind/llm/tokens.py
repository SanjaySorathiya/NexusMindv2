"""Token counting with the `cl100k_base` tokenizer.

Exact for OpenAI `text-embedding-3-*`. For Jina models it is an estimate.
"""

# LiteLLM ships the tokenizer file. Loading it from there needs no download at startup.
from litellm.litellm_core_utils.default_encoding import encoding


def count_tokens(text: str) -> int:
    """Number of tokens. Text such as `<|endoftext|>` is counted as normal text."""
    return len(encoding.encode(text, disallowed_special=()))
