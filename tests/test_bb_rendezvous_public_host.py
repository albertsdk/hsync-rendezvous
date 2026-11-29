"""Black-box tests for ``--public-host`` (certificate SAN publication).

A client that validates the hostname it dials needs that name in the served
certificate. The suite starts a node with a persistent identity, reads the
certificate back through the public CLI (``identity show --pem``) and decodes
its SAN list — the same attribute a TLS client validates. No implementation
module is imported: ``cryptography`` is only a certificate *reader* here, the
same way ``aioquic`` is only a wire client.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from cryptography import x509
from harness import run_cli


def _sans(identity: Path) -> set[str]:
    """SAN names of the certificate the CLI prints for *identity*."""
    shown = run_cli(["identity", "show", "--identity", str(identity), "--pem"])
    assert shown.returncode == 0, shown.stderr
    certificate = x509.load_pem_x509_certificate(shown.stdout.encode("ascii"))
    extension = certificate.extensions.get_extension_for_class(x509.SubjectAlternativeName)
    return set(extension.value.get_values_for_type(x509.DNSName)) | set(
        extension.value.get_values_for_type(x509.IPAddress)
    )


@pytest.mark.parametrize("public_host", ["rdv.example.com", "203.0.113.9"])
def test_public_host_is_added_to_the_certificate_san(
    rendezvous_factory, tmp_path: Path, public_host: str
) -> None:
    # Given: a running node with a persistent identity and a public name
    identity = tmp_path / "identity"
    rendezvous_factory(
        ephemeral=False, args=("--identity", str(identity), "--public-host", public_host)
    )

    # When: the certificate it persisted is read back through the public CLI
    names = _sans(identity)

    # Then: the operator's public name is part of the SAN, beside the bind names
    assert public_host in {str(name) for name in names}, names
    assert names, "the certificate must carry at least the bind name"


def test_without_public_host_the_name_is_absent(rendezvous_factory, tmp_path: Path) -> None:
    # Given: a running node with a persistent identity and no --public-host
    identity = tmp_path / "identity"
    rendezvous_factory(ephemeral=False, args=("--identity", str(identity)))

    # When: the certificate SAN is decoded
    names = {str(name) for name in _sans(identity)}

    # Then: no operator name is published (only the bind names)
    assert "rdv.example.com" not in names
    assert names, "the certificate must carry at least the bind name"
