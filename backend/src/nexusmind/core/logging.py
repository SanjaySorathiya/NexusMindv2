"""One logging setup for both entry points (`api` and `worker`)."""

import logging

# LiteLLM logs every model lookup at DEBUG and adds its own handler. Keep it quiet.
_NOISY_LOGGERS = ("LiteLLM", "LiteLLM Router", "LiteLLM Proxy")


def configure_logging(level: str) -> None:
    """Apply `level` to our own loggers. Other libraries stay at INFO."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("nexusmind").setLevel(level.upper())
    for name in _NOISY_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)
    # Its INFO and ERROR logs can hold the text of user messages. We log failures ourselves.
    logging.getLogger("nemoguardrails").setLevel(logging.CRITICAL)
