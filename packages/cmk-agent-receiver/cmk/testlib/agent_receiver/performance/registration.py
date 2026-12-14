#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

"""A host the agent receiver knows, and the TLS identity its agent calls with.

The receiver reads a registration from the agent output directory: a link named after the
UUID, pointing at the host's file. The identity comes from the client certificate - the
worker takes the UUID from its common name, so the certificate has to be issued by the
agent CA of the site, as a registration would.
"""

import os
import ssl
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID, uuid4

from dateutil.relativedelta import relativedelta

from cmk.crypto.certificate import CertificateWithPrivateKey
from cmk.testlib.agent_receiver.builder import AgentReceiverSite

#: Certificates of a measurement outlive the run and nothing else.
_CERT_EXPIRY = relativedelta(days=1)
_KEY_SIZE = 2048


@dataclass(frozen=True, slots=True)
class RegisteredAgent:
    uuid: UUID
    ssl_context: ssl.SSLContext


def register_agent(site: AgentReceiverSite, host_name: str, cert_dir: Path) -> RegisteredAgent:
    """Register `host_name` with a new UUID and hand back what it takes to call the receiver."""
    uuid = uuid4()
    agent_output_dir = site.config.agent_output_dir
    agent_output_dir.mkdir(parents=True, exist_ok=True)
    (agent_output_dir / str(uuid)).symlink_to(agent_output_dir / host_name)
    return RegisteredAgent(uuid=uuid, ssl_context=_agent_ssl_context(site, uuid, cert_dir))


def _agent_ssl_context(site: AgentReceiverSite, uuid: UUID, cert_dir: Path) -> ssl.SSLContext:
    """Trust the certificate of the site, and present one of its agent CA for `uuid`."""
    agent_ca = CertificateWithPrivateKey.load_combined_file_content(
        site.config.agent_ca_path.read_text(), passphrase=None
    )
    agent_cert = agent_ca.issue_new_certificate(
        common_name=str(uuid),
        organization=f"Checkmk Site {site.config.site_name}",
        expiry=_CERT_EXPIRY,
        key_size=_KEY_SIZE,
        cert_log=Path(os.devnull),
    )
    cert_path = cert_dir / "agent-cert.pem"
    key_path = cert_dir / "agent-key.pem"
    cert_path.write_bytes(agent_cert.certificate.dump_pem().bytes)
    key_path.write_bytes(agent_cert.private_key.dump_pem(None).bytes)

    context = ssl.create_default_context(cafile=str(site.config.agent_cert_store_path))
    context.load_cert_chain(certfile=str(cert_path), keyfile=str(key_path))
    return context
