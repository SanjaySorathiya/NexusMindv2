"""Topic setup and the TLS options shared by producer, consumer and admin client."""

import ssl
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from aiokafka.errors import InvalidReplicationFactorError
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from nexusmind.core.config import TestSettings
from nexusmind.events import (
    CONVERSATION_SUMMARIZE,
    CONVERSATION_SUMMARIZE_DLQ,
    SOURCE_CREATED,
    SOURCE_CREATED_DLQ,
    SOURCE_STATUS,
)
from nexusmind.events.client import kafka_options
from nexusmind.events.setup import ensure_topics


class FakeAdmin:
    def __init__(self, topics: dict[str, int], error_code: int = 0) -> None:
        self.topics = topics
        self.error_code = error_code

    async def describe_topics(self) -> list[dict[str, Any]]:
        return [{"topic": n, "partitions": [{}] * count} for n, count in self.topics.items()]

    async def create_topics(self, new_topics: list[Any]) -> Any:
        if not self.error_code:
            self.topics.update({t.name: t.num_partitions for t in new_topics})
        return SimpleNamespace(topic_errors=[(t.name, self.error_code, "") for t in new_topics])

    async def create_partitions(self, topic_partitions: dict[str, Any]) -> None:
        self.topics.update({name: new.total_count for name, new in topic_partitions.items()})


EXPECTED = {
    SOURCE_CREATED: 3,
    SOURCE_STATUS: 3,
    SOURCE_CREATED_DLQ: 1,
    CONVERSATION_SUMMARIZE: 3,
    CONVERSATION_SUMMARIZE_DLQ: 1,
}


async def test_creates_missing_topics() -> None:
    admin = FakeAdmin({})
    await ensure_topics(admin, partitions=3, replication=1)
    assert admin.topics == EXPECTED


async def test_adds_partitions_and_is_safe_to_repeat() -> None:
    admin = FakeAdmin({SOURCE_CREATED: 1})
    await ensure_topics(admin, partitions=3, replication=1)
    assert admin.topics == EXPECTED
    assert await ensure_topics(admin, partitions=3, replication=1) == []


async def test_never_removes_partitions() -> None:
    admin = FakeAdmin({**EXPECTED, SOURCE_CREATED: 12})
    assert await ensure_topics(admin, partitions=3, replication=1) == []


async def test_topic_created_by_someone_else_meanwhile_is_fine() -> None:
    await ensure_topics(FakeAdmin({}, error_code=36), partitions=3, replication=1)


async def test_broker_refusal_is_raised() -> None:
    with pytest.raises(InvalidReplicationFactorError):
        await ensure_topics(FakeAdmin({}, error_code=38), partitions=3, replication=9)


def _write_cert(folder: Path) -> tuple[str, str]:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "test")])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    cert_file, key_file = folder / "cert.pem", folder / "key.pem"
    cert_file.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_file.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return str(cert_file), str(key_file)


def test_plaintext_has_no_ssl_context() -> None:
    options = kafka_options(TestSettings(kafka_security_protocol="PLAINTEXT"))
    assert options["security_protocol"] == "PLAINTEXT"
    assert options["ssl_context"] is None


def test_mtls_loads_ca_and_client_certificate(tmp_path: Path) -> None:
    cert, key = _write_cert(tmp_path)
    options = kafka_options(
        TestSettings(
            kafka_security_protocol="SSL",
            kafka_ssl_cafile=cert,
            kafka_ssl_certfile=cert,
            kafka_ssl_keyfile=key,
        )
    )
    context = options["ssl_context"]
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname
    assert len(context.get_ca_certs()) == 1


def test_mtls_with_a_missing_file_fails_at_startup(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        kafka_options(
            TestSettings(
                kafka_security_protocol="SSL", kafka_ssl_certfile=str(tmp_path / "nope.pem")
            )
        )
