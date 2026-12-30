"""A no-network provider used to check Seams's public plug-in interface."""

from codeseams.models.api import PROVIDER_API_VERSION, Message, Usage


class SampleProvider:
    """Return a fixed reply without requiring a key or a network connection."""

    SEAMS_PROVIDER_API = PROVIDER_API_VERSION
    schema_support = "schema"
    context_tokens = 128_000

    def __init__(self, reply: str = "sample provider reply", **_: object) -> None:
        self.name = "sample"
        self.reply = reply
        self.last_usage = Usage()

    def complete(
        self, messages: list[Message], *, schema: dict[str, object] | None = None,
        max_tokens: int = 1024, temperature: float = 0,
    ) -> str:
        """Return the configured stub reply."""
        return self.reply
