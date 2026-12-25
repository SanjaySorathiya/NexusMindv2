"""Connection options shared by the Kafka producer, consumers and admin client."""

import ssl
from typing import Any

from nexusmind.core.config import Settings


def _ssl_context(settings: Settings) -> ssl.SSLContext | None:
    """TLS with an optional client certificate (mTLS, used for AWS MSK)."""
    if settings.kafka_security_protocol != "SSL":
        return None
    context = ssl.create_default_context(cafile=settings.kafka_ssl_cafile or None)
    if settings.kafka_ssl_certfile:
        context.load_cert_chain(
            certfile=settings.kafka_ssl_certfile,
            keyfile=settings.kafka_ssl_keyfile or None,
        )
    return context


def kafka_options(settings: Settings) -> dict[str, Any]:
    return {
        "bootstrap_servers": settings.kafka_bootstrap_servers,
        "security_protocol": settings.kafka_security_protocol,
        "ssl_context": _ssl_context(settings),
    }
