#!/usr/bin/env python3
# Copyright (C) 2025 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""
This module contains the entry point for the cmk-cert utility.

Certificate initialization functionality is used by omd during site creation and must be quick.
If cmk-cert is run interactively in 'rotate' mode, the GUI functionality is imported on demand.
"""

import argparse
import os
import re
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Final, Literal

import cmk.utils.paths
from cmk.ccc.site import omd_site, SiteId
from cmk.ccc.version import Edition, edition
from cmk.crypto.certificate import serial_number_string
from cmk.crypto.issued_certificates import IssuedCertificatesComponent
from cmk.utils.certs import (
    agent_root_ca_path,
    cert_dir,
    crl_path,
    DataBackendCA,
    initialize_agent_ca,
    initialize_data_backend_ca,
    initialize_data_backend_certificate,
    initialize_relay_ca,
    initialize_site_ca,
    initialize_site_certificate,
    issued_certificates_path,
    RelaysCA,
    revoke_certificate,
    SiteCA,
)

# Lazy, as only the rotation needs the whole GUI
lazy from cmk.gui import main_modules

from .cmkcert_rotate import (
    finalize_rotate_site_ca_certificate,
    request_relay_certificate_rotation,
    rotate_agent_ca_certificate,
    rotate_site_certificate,
    start_rotate_site_ca_certificate,
)

CertificateType = Literal["site", "site-ca", "agent-ca"]
IssuingCA = Literal["agent-ca", "relay-ca"]

_RELAY_EDITIONS: Final = frozenset({Edition.ULTIMATE, Edition.ULTIMATEMT, Edition.CLOUD})


def _parse_serial_number(value: str) -> int:
    if not re.fullmatch("[0-9a-fA-F]+", digits := value.replace(":", "")):
        raise argparse.ArgumentTypeError(f"'{value}' is not a hexadecimal serial number.")
    return int(digits, 16)


# The relay CA is created upon site creation, but cannot be rotated (yet).
InitCertificateType = CertificateType | Literal["relay-ca", "data-backend-ca", "data-backend"]


def _parse_args(args: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="""
Utility to initialize, rotate and revoke Checkmk certificates.

The utility supports three modes of operation: 'init', 'rotate' and 'revoke'.
See '%(prog)s <mode> --help' for more information about each mode.
"""
    )

    modes = parser.add_subparsers(dest="mode", required=True, description="Operation mode")
    mode_init = modes.add_parser(
        "init",
        help="Create a certificate that does not yet exist.",
        description="""
The 'init' mode creates a new certificate that does not yet exist with the default parameters.
It is intended for internal use during site creation.
""",
    )
    mode_init.add_argument(
        "target_certificate",
        choices=["site", "site-ca", "agent-ca", "relay-ca", "data-backend-ca", "data-backend"],
        help="Specify which certificate to create.",
    )
    mode_init.add_argument(
        "--if-missing",
        dest="if_missing",
        action="store_true",
        default=False,
        help="Exit successfully instead of failing if the certificate already exists.",
    )

    mode_rotate = modes.add_parser(
        "rotate",
        help="Replace an existing certificate with a new one.",
        description="""\
The 'rotate' mode can be used to replace an existing certificate with a new one. \
Be sure to consult the notes below on the specific steps required for each certificate type.
""",
        epilog="""
Notes on rotating the available certificate types:

'site' certificate: The site certificate can be rotated directly. The new certificate \
will be signed by the existing Site CA certificate and take settings configured in WATO \
into account. After rotation, you need to reload the affected services to make use of the new \
certificate.

'site-ca' certificate: Rotating the Site CA certificate is a two-step process. \
First, a new Site CA certificate is generated and added to the trusted certificate store \
alongside the existing one. After reviewing and activating the pending changes in the GUI, \
the rotation can be finalized using '%(prog)s site-ca --finalize', which replaces the old \
Site CA certificate with the new one and generates a new site certificate signed by the new Site \
CA. After the finalization step, changes need to be activated in the GUI again to make use of the new \
Site CA and site certificates.
When finalizing, every relay is asked to trust the new Site CA certificate in addition to the ones \
it already trusts, so the relays have to be reachable during the finalization. If a relay does not \
confirm this within 120 seconds, the finalization is aborted and the current Site CA certificate is \
kept.
In a distributed monitoring setup, the rotation should be run from the central site to ensure \
that remote sites' trust stores are updated automatically.
Warning: following the Site CA certificate rotation, all agents will need to be manually \
re-registered to trust the updated certificate. It may also break the Kubernetes monitoring in \
push mode.

'agent-ca' certificate: The agent signing CA certificate can be rotated directly. The current CA \
is kept alongside the new one, so that already registered agents stay trusted and can renew their \
certificate with the new CA. Use '--ca-pem' to install your own CA instead of a generated one. \
Since the agent receiver authorizes registered agents by the common name of their certificate's \
issuer, the provided CA has to have the same common name as the current one. Use '--force' to \
install a CA with a different common name anyway, which requires registering all agents again. \
The provided CA also has to be a currently valid CA certificate that carries subject and \
authority key identifiers and a key of at least RSA 2048 bits or an equivalent elliptic curve \
key.
Once no agent uses a certificate issued by the previous CA anymore, delete it from \
'etc/ssl/agents' and reload the agent receiver to drop it from the trusted certificate store.
""",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    mode_rotate.add_argument(
        "target_certificate",
        choices=["site", "site-ca", "agent-ca"],
        help="Specify which certificate to rotate.",
    )

    mode_rotate.add_argument(
        "--expiry",
        type=int,
        default=None,
        help=(
            "Specify the expiry time in days. "
            "The default expiry time is 10 years for all certificate types."
        ),
    )

    mode_rotate.add_argument(
        "--remote-site",
        dest="remote_site",
        type=str,
        help=("Specify the remote site id for which you want to rotate the certificate."),
    )
    mode_rotate.add_argument(
        "--ca-pem",
        dest="ca_pem",
        type=Path,
        default=None,
        help=(
            "'agent-ca' certificate only -- "
            "Install the CA from the given PEM file instead of generating a new CA. The file has "
            "to contain both the CA certificate and its unencrypted private key."
        ),
    )
    mode_rotate.add_argument(
        "--force",
        action="store_true",
        default=False,
        help=(
            "'agent-ca' certificate only -- "
            "Install the CA given by '--ca-pem' even if its common name differs from the current "
            "CA's. The agent receiver will then reject all registered agents until they are "
            "registered again."
        ),
    )
    mode_rotate.add_argument(
        "--finalize",
        action="store_true",
        default=False,
        help=(
            "'site-ca' certificate only -- "
            "Finalize the Site CA certificate rotation by replacing the old certificate with the new one and generating a new site certificate."
        ),
    )

    mode_revoke = modes.add_parser(
        "revoke",
        help="Revoke a certificate issued by one of the site's CAs.",
        description="""
The 'revoke' mode adds the serial number of a certificate to the certificate revocation list \
(CRL) of the CA that issued it. Each CA has its own CRL, stored next to its certificate, which is \
created if it does not exist yet. The revocation is also recorded in the certificate log of the CA \
in 'var/log'. Certificates that are not recorded as issued there, for example because they were \
issued before the log was introduced, can be revoked all the same.

A revoked certificate is refused the next time its owner establishes a connection. \
Connections that are already established are not terminated.
""",
    )
    mode_revoke.add_argument(
        "issuing_ca",
        choices=["agent-ca", "relay-ca"],
        help="Specify the CA that issued the certificate to revoke.",
    )
    mode_revoke.add_argument(
        "serial_number",
        type=_parse_serial_number,
        help=(
            "Serial number of the certificate to revoke, in hexadecimal notation, with or "
            "without colons (e.g. '65:2e:18:0f' or '652e180f')."
        ),
    )

    return parser.parse_args(args)


def _certificate_path(
    omd_root: Path,
    site_id: SiteId,
    target_certificate: InitCertificateType,
) -> Path:
    match target_certificate:
        case "site":
            return SiteCA.site_certificate_path(cert_dir=cert_dir(omd_root), site_id=site_id)
        case "site-ca":
            return SiteCA.root_ca_path(cert_dir=cert_dir(omd_root))
        case "agent-ca":
            return agent_root_ca_path(site_root_dir=omd_root)
        case "relay-ca":
            return RelaysCA.root_ca_path(cert_dir=cert_dir(omd_root))
        case "data-backend-ca":
            return DataBackendCA.root_ca_path(cert_dir=cert_dir(omd_root))
        case "data-backend":
            return DataBackendCA.client_certificate_path(
                cert_dir=cert_dir(omd_root), site_id=site_id
            )


def _run_init(
    omd_root: Path,
    site_id: SiteId,
    target_certificate: InitCertificateType,
    key_size: int | None = None,
    if_missing: bool = False,
) -> None:
    if _certificate_path(omd_root, site_id, target_certificate).exists():
        if if_missing:
            return
        raise ValueError(f"Certificate '{target_certificate}' for site '{site_id}' already exists.")

    match target_certificate:
        case "site-ca":
            initialize_site_ca(site_id=site_id, omd_root=omd_root, key_size=key_size)
        case "agent-ca":
            initialize_agent_ca(site_id=site_id, omd_root=omd_root, key_size=key_size)
        case "site":
            initialize_site_certificate(site_id=site_id, omd_root=omd_root, key_size=key_size)
        case "relay-ca":
            initialize_relay_ca(site_id=site_id, omd_root=omd_root, key_size=key_size)
        case "data-backend-ca":
            initialize_data_backend_ca(site_id=site_id, omd_root=omd_root, key_size=key_size)
        case "data-backend":
            initialize_data_backend_certificate(
                site_id=site_id, omd_root=omd_root, key_size=key_size
            )


def _run_rotate(
    omd_root: Path,
    site_id: SiteId,
    target_certificate: CertificateType,
    expiry: int | None,
    finalize: bool,
    ca_pem: Path | None = None,
    force: bool = False,
) -> None:
    # Pending changes need the config domains, remote automations the licensing handlers
    main_modules.register(edition(omd_root), debug=False)

    if (
        site_id == omd_site()
        and not (old_cert := _certificate_path(omd_root, site_id, target_certificate)).exists()
    ):
        raise ValueError(f"Certificate '{target_certificate}' not found at '{old_cert}'.")

    match target_certificate:
        case "site-ca":
            if finalize:
                finalize_rotate_site_ca_certificate(
                    omd_root=omd_root,
                    site_id=site_id,
                    expiry=expiry,
                    key_size=4096,
                    request_relay_rotation=(
                        request_relay_certificate_rotation
                        if edition(omd_root) in _RELAY_EDITIONS
                        else None
                    ),
                )
            else:
                start_rotate_site_ca_certificate(
                    omd_root=omd_root,
                    site_id=site_id,
                    expiry=expiry,
                    key_size=4096,
                )
        case "site":
            rotate_site_certificate(
                omd_root=omd_root,
                site_id=site_id,
                expiry=expiry,
                key_size=4096,
            )
        case "agent-ca":
            rotate_agent_ca_certificate(
                omd_root=omd_root,
                site_id=site_id,
                expiry=expiry,
                key_size=4096,
                ca_pem=ca_pem,
                force=force,
            )


def _issuing_ca_file(omd_root: Path, site_id: SiteId, issuing_ca: IssuingCA) -> Path:
    match issuing_ca:
        case "agent-ca":
            return _certificate_path(omd_root, site_id, issuing_ca)
        case "relay-ca":
            return RelaysCA.root_ca_path(cert_dir=cert_dir(omd_root))


def _issued_certificates_component(issuing_ca: IssuingCA) -> IssuedCertificatesComponent:
    match issuing_ca:
        case "agent-ca":
            return "agents"
        case "relay-ca":
            return "relays"


def _run_revoke(
    omd_root: Path,
    site_id: SiteId,
    issuing_ca: IssuingCA,
    serial_number: int,
) -> None:
    ca_path = _issuing_ca_file(omd_root, site_id, issuing_ca)
    if not ca_path.exists():
        raise ValueError(f"The '{issuing_ca}' CA is not available at '{ca_path}'.")

    cert_log = issued_certificates_path(omd_root, _issued_certificates_component(issuing_ca))
    issued = revoke_certificate(ca_path, serial_number, cert_log)
    sys.stdout.write(
        f"The certificate with serial number {serial_number_string(serial_number)} is revoked "
        f"in '{crl_path(ca_path)}'.\n"
    )
    if issued is None:
        sys.stdout.write(
            f"Note: no certificate with this serial number is recorded as issued in '{cert_log}'. "
            "Check the serial number if you did not expect this.\n"
        )


def main(args: Sequence[str] | None = None) -> int:
    if args is None:
        args = sys.argv[1:]
    parsed_args = _parse_args(args)

    site_id = os.environ.get("OMD_SITE")
    if not site_id:
        sys.stderr.write("cmk-cert: OMD_SITE not set.\n")
        return -1

    try:
        if parsed_args.mode == "init":
            _run_init(
                cmk.utils.paths.omd_root,
                SiteId(site_id),
                parsed_args.target_certificate,
                if_missing=parsed_args.if_missing,
            )

        elif parsed_args.mode == "rotate":
            if parsed_args.target_certificate == "site-ca":
                if parsed_args.finalize and parsed_args.expiry is not None:
                    sys.stderr.write(
                        "cmk-cert: --expiry may only be used in the first step of rotating the 'site-ca' certificate, not when finalizing.\n"
                    )
                    return -1
            elif parsed_args.finalize:
                sys.stderr.write(
                    "cmk-cert: --finalize can only be used when rotating the 'site-ca' certificate.\n"
                )
                return -1

            if parsed_args.target_certificate == "agent-ca":
                if parsed_args.remote_site:
                    sys.stderr.write(
                        "cmk-cert: --remote-site cannot be used when rotating the 'agent-ca' certificate.\n"
                    )
                    return -1
            elif parsed_args.ca_pem is not None:
                sys.stderr.write(
                    "cmk-cert: --ca-pem can only be used when rotating the 'agent-ca' certificate.\n"
                )
                return -1
            elif parsed_args.force:
                sys.stderr.write(
                    "cmk-cert: --force can only be used when rotating the 'agent-ca' certificate.\n"
                )
                return -1

            target_site = SiteId(parsed_args.remote_site or site_id)
            _run_rotate(
                cmk.utils.paths.omd_root,
                target_site,
                parsed_args.target_certificate,
                parsed_args.expiry,
                parsed_args.finalize,
                parsed_args.ca_pem,
                parsed_args.force,
            )

        elif parsed_args.mode == "revoke":
            _run_revoke(
                cmk.utils.paths.omd_root,
                SiteId(site_id),
                parsed_args.issuing_ca,
                parsed_args.serial_number,
            )

        else:
            sys.stderr.write(f"cmk-cert: Unknown mode '{parsed_args.mode}'.\n")
            return -1

    except (OSError, ValueError, RuntimeError) as e:
        sys.stderr.write(f"cmk-cert: {e}\n")
        return -1

    return 0
