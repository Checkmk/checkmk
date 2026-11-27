#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.


import hashlib
import re
from collections.abc import Iterable, Sequence
from contextlib import suppress
from dataclasses import dataclass
from ipaddress import ip_address, ip_network
from pathlib import Path
from typing import Final, Literal

from cryptography import x509
from cryptography.hazmat.primitives.serialization import Encoding, load_pem_private_key
from dateutil.relativedelta import relativedelta

from cmk.ccc.site import omd_site, SiteId
from cmk.ccc.store import save_bytes_to_file
from cmk.ccc.user import UserId
from cmk.crypto.certificate import (
    Certificate,
    CertificatePEM,
    CertificateRevocationList,
    CertificateRevocationListPEM,
    CertificateWithPrivateKey,
    PersistedCertificateWithPrivateKey,
    serial_number_string,
)
from cmk.crypto.issued_certificates import (
    find_issued_certificate,
    issued_certificates_file,
    IssuedCertificateEntry,
    IssuedCertificatesComponent,
)
from cmk.crypto.keys import is_supported_private_key_type, PrivateKey
from cmk.crypto.x509 import SAN, SubjectAlternativeNames
from cmk.utils.security_event import log_security_event, SecurityEvent

CertificateType = Literal["site", "site-ca", "agent-ca", "broker-ca", "broker"]


class _CNTemplate:
    """Template used to create the certs CN containing the sites name"""

    def __init__(self, template: str) -> None:
        self._temp = template
        self._match = re.compile("CN=" + template % "([^=+,]*)").search

    def format(self, site: SiteId | str) -> str:
        return self._temp % site

    def extract_site(self, rfc4514_string: str) -> SiteId | None:
        return None if (m := self._match(rfc4514_string)) is None else SiteId(m.group(1))


# TODO: remove the use of this in watolib/config_domains, then it can go away
CN_TEMPLATE = _CNTemplate("Site '%s' local CA")


def initialize_site_ca(
    omd_root: Path,
    site_id: SiteId,
    expiry: int | None = None,
    key_size: int | None = None,
) -> SiteCA:
    """Initial creation of the site CA certificate.

    This is intended to be used by omd upon site creation.
    """
    return SiteCA.create(
        cert_dir=cert_dir(omd_root),
        site_id=site_id,
        expiry=relativedelta(days=expiry) if expiry is not None else relativedelta(years=10),
        key_size=key_size or 4096,
    )


def initialize_agent_ca(
    omd_root: Path,
    site_id: SiteId,
    expiry: int | None = None,
    key_size: int | None = None,
) -> RootCA:
    """Initial creation of the agent signing CA certificate.

    This is intended to be used by omd upon site creation.
    """
    return RootCA.create(
        path=agent_root_ca_path(site_root_dir=omd_root),
        name=f"Site '{site_id}' agent signing CA",
        validity=relativedelta(days=expiry) if expiry is not None else relativedelta(years=10),
        key_size=key_size or 4096,
    )


def initialize_site_certificate(
    omd_root: Path,
    site_id: SiteId,
    expiry: int | None = None,
    key_size: int | None = None,
) -> None:
    """Initial creation of the site certificate.

    This is intended to be used by omd upon site creation.
    """
    certificate_directory = cert_dir(omd_root)
    site_ca = SiteCA.load(certificate_directory=certificate_directory)
    site_ca.create_site_certificate(
        site_id=site_id,
        additional_sans=[],
        expiry=relativedelta(days=expiry) if expiry is not None else relativedelta(years=10),
        key_size=key_size or 4096,
    )


def initialize_data_backend_ca(
    omd_root: Path,
    site_id: SiteId,
    key_size: int | None = None,
) -> DataBackendCA:
    return DataBackendCA.create(
        cert_dir=cert_dir(omd_root),
        site_id=site_id,
        key_size=key_size or 4096,
    )


def initialize_data_backend_certificate(
    omd_root: Path,
    site_id: SiteId,
    key_size: int | None = None,
) -> None:
    DataBackendCA.load(cert_dir(omd_root)).create_client_certificate(
        site_id=site_id,
        key_size=key_size or 4096,
    )


def initialize_relay_ca(
    omd_root: Path,
    site_id: SiteId,
    key_size: int | None = None,
) -> RelaysCA:
    """Initial creation of the relay signing CA certificate.

    This is intended to be used by omd upon site creation.
    """
    return RelaysCA.create(
        cert_dir=cert_dir(omd_root),
        site_id=site_id,
        key_size=key_size or 4096,
    )


class RootCA(CertificateWithPrivateKey):
    """A generic certificate authority for all our CA needs.

    This class should be replaced by individual classes for each use case, like the SiteCA and
    message-broker classes below.
    """

    @classmethod
    def create(
        cls,
        path: Path,
        name: str,
        validity: relativedelta = relativedelta(years=10),
        key_size: int = 4096,
    ) -> RootCA:
        ca = CertificateWithPrivateKey.generate_self_signed(
            common_name=name,
            organization=f"Checkmk Site {omd_site()}",
            expiry=validity,
            key_size=key_size,
            is_ca=True,
        )
        _save_cert_chain(path, [ca.certificate], ca.private_key)
        return cls(ca.certificate, ca.private_key)

    @classmethod
    def load(cls, path: Path) -> RootCA:
        cert = x509.load_pem_x509_certificate(pem_bytes := path.read_bytes())
        key = load_pem_private_key(pem_bytes, None)
        if not is_supported_private_key_type(key):
            raise ValueError(f"Unsupported private key type {type(key)}")
        return cls(certificate=Certificate(cert), private_key=PrivateKey(key))

    @classmethod
    def load_or_create(
        cls,
        path: Path,
        name: str,
        validity: relativedelta = relativedelta(years=10),
        key_size: int = 4096,
    ) -> RootCA:
        try:
            return cls.load(path)
        except FileNotFoundError:
            return cls.create(
                path=path,
                name=name,
                validity=validity,
                key_size=key_size,
            )


def cert_dir(site_root_dir: Path) -> Path:
    # TODO: some places in the code ask this function, some use cmk.utils.paths...
    return site_root_dir / "etc" / "ssl"


def agent_root_ca_path(site_root_dir: Path) -> Path:
    # TODO: some places in the code ask this function, some use cmk.utils.paths...
    return cert_dir(site_root_dir) / "agents" / "ca.pem"


def agent_ca_exists(site_root_dir: Path) -> bool:
    return agent_root_ca_path(site_root_dir).exists()


def issued_certificates_path(site_root_dir: Path, component: IssuedCertificatesComponent) -> Path:
    return issued_certificates_file(site_root_dir / "var" / "log", component)


def crl_path(ca_cert_path: Path) -> Path:
    return ca_cert_path.with_suffix(".crl")


def revoke_certificate(
    ca_path: Path, serial_number: int, cert_log: Path
) -> IssuedCertificateEntry | None:
    """Add a serial number to the revocation list of the CA that issued the certificate."""
    issued = find_issued_certificate(cert_log, serial_number)

    ca = PersistedCertificateWithPrivateKey.read_files(ca_path, ca_path)
    path = crl_path(ca_path)
    crl = (
        CertificateRevocationList.load_pem(CertificateRevocationListPEM(path.read_bytes()))
        if path.exists()
        else CertificateRevocationList.create(issuer=ca)
    )
    if crl.is_revoked(serial_number):
        raise ValueError(
            f"The certificate with serial number {serial_number_string(serial_number)} is already "
            f"revoked in '{path}'."
        )

    path.write_bytes(crl.revoke(serial_number, ca).dump_pem().bytes)
    _set_certfile_permissions(path)
    (
        issued.revoked()
        if issued is not None
        else IssuedCertificateEntry.revocation_of_unrecorded_certificate(serial_number)
    ).append_to(cert_log)
    return issued


def write_cert_store(source_dir: Path, store_path: Path) -> None:
    """Extract certificate part out of PEM files and concat
    to single cert store file."""
    pem_certs = (
        x509.load_pem_x509_certificate(pem_path.read_bytes()).public_bytes(Encoding.PEM)
        for pem_path in source_dir.glob("*.pem")
    )
    store_path.write_bytes(b"".join(pem_certs))


def _save_cert_chain(
    path_pem: Path,
    certificate_chain: Iterable[Certificate],
    key: PrivateKey,
) -> None:
    _prepare_certfile_path(path_pem)
    with path_pem.open(mode="wb") as f:
        f.write(key.dump_pem(password=None).bytes)
        for cert in certificate_chain:
            f.write(cert.dump_pem().bytes)
    _set_certfile_permissions(path_pem)


def _prepare_certfile_path(
    path_pem: Path,
) -> None:
    path_pem.parent.mkdir(mode=0o770, parents=True, exist_ok=True)


def _set_certfile_permissions(
    path_pem: Path,
) -> None:
    path_pem.chmod(mode=0o660)


class SiteCA:
    """Management of the site local CA and certificates issued by it"""

    def __init__(self, certificate_directory: Path, root_ca: CertificateWithPrivateKey) -> None:
        """Initialize SiteCA with a certificate directory and root CA.

        You should probably use `load_or_create` or `load` instead.
        """
        self.cert_dir = certificate_directory
        self.root_ca = root_ca

    @classmethod
    def load_or_create(
        cls,
        site_id: SiteId,
        certificate_directory: Path,
        expiry: relativedelta = relativedelta(years=10),
        key_size: int = 4096,
    ) -> SiteCA:
        """Load an existing CA for the given site or create a new one if it does not exist."""
        try:
            return cls.load(certificate_directory)

        except FileNotFoundError:
            return cls.create(
                certificate_directory,
                site_id,
                expiry,
                key_size,
            )

    @classmethod
    def create(
        cls,
        cert_dir: Path,
        site_id: SiteId,
        expiry: relativedelta,
        key_size: int,
    ) -> SiteCA:
        ca = CertificateWithPrivateKey.generate_self_signed(
            common_name=(f"{CN_TEMPLATE.format(site=site_id)}"),
            organization=f"Checkmk Site {site_id}",
            expiry=expiry,
            key_size=key_size,
            is_ca=True,
        )

        SiteCA._save_combined_pem(
            target_file=SiteCA._ca_file(cert_dir),
            certificate=ca.certificate,
            private_key=ca.private_key,
            issuer=None,
        )

        return cls(cert_dir, ca)

    @classmethod
    def load(cls, certificate_directory: Path) -> SiteCA:
        """Load an existing CA for the given site from the given directory."""
        return cls(
            certificate_directory,
            CertificateWithPrivateKey.load_combined_file_content(
                SiteCA._ca_file(certificate_directory).read_text(), passphrase=None
            ),
        )

    @classmethod
    def root_ca_path(cls, cert_dir: Path) -> Path:
        return cert_dir / "ca.pem"

    @classmethod
    def root_ca_exists(cls, cert_dir: Path) -> bool:
        return cls.root_ca_path(cert_dir).exists()

    @classmethod
    def site_certificate_path(cls, cert_dir: Path, site_id: SiteId) -> Path:
        return (cert_dir / "sites" / site_id).with_suffix(".pem")

    @classmethod
    def site_certificate_exists(cls, cert_dir: Path, site_id: SiteId) -> bool:
        return cls.site_certificate_path(cert_dir, site_id).exists()

    @classmethod
    def load_site_certificate(
        cls, cert_dir: Path, site_id: SiteId
    ) -> CertificateWithPrivateKey | None:
        return CertificateWithPrivateKey.load_combined_file_content(
            cls.site_certificate_path(cert_dir=cert_dir, site_id=site_id).read_text(),
            passphrase=None,
        )

    def create_site_certificate(
        self,
        site_id: SiteId,
        *,
        additional_sans: Sequence[str],
        expiry: relativedelta = relativedelta(years=10),
        key_size: int = 4096,
    ) -> None:
        """Creates the key / certificate for the given Checkmk site"""

        def _guess_san_type(entry: str) -> SAN:
            with suppress(ValueError):
                return SAN.ip_address(ip_address(entry))
            with suppress(ValueError):
                return SAN.ip_address(ip_network(entry, strict=False))
            return SAN.dns_name(entry)

        sans = SubjectAlternativeNames(
            # builtin names
            [
                SAN.dns_name(site_id),  # historic reasons
                SAN.checkmk_site(site_id=site_id),  # preferred
            ]
            # user configured
            + [_guess_san_type(name) for name in additional_sans]
        )

        new_cert, new_key = self.root_ca.issue_new_certificate(
            common_name=str(site_id),
            organization=f"Checkmk Site {site_id}",
            subject_alternative_names=sans,
            expiry=expiry,
            key_size=key_size,
            cert_log=issued_certificates_path(self.cert_dir.parent.parent, "sites"),
        )

        self._save_combined_pem(
            target_file=self.site_certificate_path(self.cert_dir, site_id),
            certificate=new_cert,
            private_key=new_key,
            issuer=self.root_ca.certificate,
        )

    @staticmethod
    def _ca_file(certificate_directory: Path) -> Path:
        return certificate_directory / "ca.pem"

    @staticmethod
    def _save_combined_pem(
        target_file: Path,
        certificate: Certificate,
        private_key: PrivateKey,
        issuer: Certificate | None,
    ) -> None:
        target_file.parent.mkdir(mode=0o770, parents=True, exist_ok=True)

        with target_file.open(mode="wb") as f:
            f.write(private_key.dump_pem(password=None).bytes)
            f.write(certificate.dump_pem().bytes)
            if issuer is not None:
                f.write(issuer.dump_pem().bytes)

        target_file.chmod(mode=0o660)


class RemoteSiteCertsStore:
    def __init__(self, path: Path) -> None:
        self.path: Final = path

    def save(self, site_id: SiteId, cert: Certificate) -> None:
        self.path.mkdir(parents=True, exist_ok=True)
        self._make_file_name(site_id).write_bytes(cert.dump_pem().bytes)

    def load(self, site_id: SiteId) -> Certificate:
        return Certificate.load_pem(CertificatePEM(self._make_file_name(site_id).read_bytes()))

    def _make_file_name(self, site_id: SiteId) -> Path:
        return self.path / f"{site_id}.pem"


@dataclass
class CertManagementEvent(SecurityEvent):
    """Indicates a certificate has been added or removed"""

    ComponentType = Literal[
        "saml",
        "agent controller",
        "backup encryption keys",
        "agent bakery",
        "trusted certificate authorities",
        "site certificate authority",
        "agent certificate authority",
        "site certificate",
        "broker certificate authority",
        "broker certificate",
        "relay certificate authority",
        "data backend certificate authority",
    ]

    def __init__(
        self,
        *,
        event: Literal[
            "certificate created",
            "certificate removed",
            "certificate uploaded",
            "certificate added",
            "certificate rotated",
        ],
        component: CertManagementEvent.ComponentType,
        actor: UserId | str | None,
        cert: Certificate | None,
    ) -> None:
        details = {
            "component": component,
            "actor": str(actor or "unknown user"),
        }
        if cert is not None:
            details |= {
                "issuer": str(cert.issuer.common_name or "none"),
                "subject": str(cert.subject.common_name or "none"),
                "not_valid_before": str(cert.not_valid_before.isoformat()),
                "not_valid_after": str(cert.not_valid_after.isoformat()),
                "fingerprint": cert.show_fingerprint(),
            }
        super().__init__(
            event,
            details,
            SecurityEvent.Domain.cert_management,
        )


class SiteBrokerCertificate:
    def __init__(self, cert_path: Path, key_path: Path) -> None:
        self.cert_path: Final = cert_path
        self.key_path: Final = key_path

    @classmethod
    def create_bundle(
        cls,
        site_name: str,
        issuer: CertificateWithPrivateKey,
        expiry: relativedelta = relativedelta(years=2),
        key_size: int = 4096,
        *,
        cert_log: Path,
    ) -> CertificateWithPrivateKey:
        """Have the site's certificate issued by the given CA.

        The certificate and key are not persisted to disk directly because this method is also used
        to create certificates for remote sites.
        """
        organization = f"Checkmk Site {site_name}"
        is_ca = False

        return issuer.issue_new_certificate(
            common_name=site_name,
            organization=organization,
            expiry=expiry,
            key_size=key_size,
            is_ca=is_ca,
            cert_log=cert_log,
        )

    def persist(self, cert_bundle: CertificateWithPrivateKey) -> None:
        self.cert_path.parent.mkdir(parents=True, exist_ok=True)
        PersistedCertificateWithPrivateKey.persist(cert_bundle, self.cert_path, self.key_path)

    def persist_broker_certificates(
        self,
        signing_ca: bytes,
        cert: bytes,
        additionally_trusted_ca: bytes,
        trusted_cas_store: MessagingTrustedCAs,
    ) -> None:
        """Persist the received certificates to disk."""
        ca = Certificate.load_pem(CertificatePEM(signing_ca))
        Certificate.load_pem(CertificatePEM(cert)).verify_is_signed_by(ca)

        self.cert_path.parent.mkdir(parents=True, exist_ok=True)

        trusted_cas_store.write(signing_ca + additionally_trusted_ca)
        self.cert_path.write_bytes(cert)

    def load(self) -> PersistedCertificateWithPrivateKey:
        return PersistedCertificateWithPrivateKey.read_files(self.cert_path, self.key_path)


class SiteBrokerCA:
    def __init__(self, cert_path: Path, key_path: Path) -> None:
        self.cert_path: Final = cert_path
        self.key_path: Final = key_path

    def create_and_persist(
        self, site_name: str, expiry: relativedelta = relativedelta(years=5), key_size: int = 4096
    ) -> PersistedCertificateWithPrivateKey:
        common_name = f"Msg Broker CA: {site_name}"
        organization = f"Checkmk Site {site_name}"
        is_ca = True

        cert = CertificateWithPrivateKey.generate_self_signed(
            common_name=common_name,
            organization=organization,
            subject_alternative_names=SubjectAlternativeNames(
                [
                    SAN.checkmk_site(site_id=site_name),
                ]
            ),
            expiry=expiry,
            key_size=key_size,
            is_ca=is_ca,
        )

        self.cert_path.parent.mkdir(parents=True, exist_ok=True)
        return PersistedCertificateWithPrivateKey.persist(cert, self.cert_path, self.key_path)

    def load(self) -> PersistedCertificateWithPrivateKey:
        return PersistedCertificateWithPrivateKey.read_files(self.cert_path, self.key_path)

    def delete(self) -> None:
        self.cert_path.unlink(missing_ok=True)
        self.key_path.unlink(missing_ok=True)

    def write_trusted_cas(self, trusted_cas_file: Path) -> None:
        if not self.cert_path.is_file():
            raise FileNotFoundError(
                f"Site Broker CA certificate file {self.cert_path} does not exist"
            )
        trusted_cas_file.write_bytes(self.cert_path.read_bytes())


class CustomerBrokerCA:
    def __init__(self, cert_path: Path, key_path: Path) -> None:
        self.cert_path: Final = cert_path
        self.key_path: Final = key_path

    @staticmethod
    def _format_customer_id(customer: str, max_length: int = 16) -> str:
        """Truncates a customer id to a specific length using an ellipsis in the center.
        If the id is within the max_length, it returns the id unchanged.

        Args:
            customer: The full id string.
            max_length: The character limit (default 16).

        Returns:
            A string formatted to fit within the max_length.

        >>> CustomerBrokerCA._format_customer_id("")
        ''
        >>> CustomerBrokerCA._format_customer_id("shortcustomer")
        'shortcustomer'
        >>> CustomerBrokerCA._format_customer_id("016charscustomer")
        '016charscustomer'
        >>> CustomerBrokerCA._format_customer_id("veryveryverylongcustomer")
        'veryve...ustomer'
        """
        if len(customer) <= max_length:
            return customer
        return f"{customer[:6]}...{customer[-7:]}"

    def create_and_persist(
        self, customer: str, site_name: str
    ) -> PersistedCertificateWithPrivateKey:
        common_name = (
            f"Msg Broker CA {self._format_customer_id(customer=customer, max_length=16)}: "
            f"{hashlib.sha256(customer.encode()).hexdigest()[:32]}"
        )
        organization = f"Checkmk Site {site_name}"
        expires = relativedelta(years=5)
        key_size = 4096
        is_ca = True

        cert = CertificateWithPrivateKey.generate_self_signed(
            common_name=common_name,
            organization=organization,
            subject_alternative_names=SubjectAlternativeNames(
                [
                    SAN.checkmk_site(site_id=site_name),
                    SAN.customer_id(customer),
                ]
            ),
            expiry=expires,
            key_size=key_size,
            is_ca=is_ca,
        )

        self.cert_path.parent.mkdir(parents=True, exist_ok=True)
        return PersistedCertificateWithPrivateKey.persist(cert, self.cert_path, self.key_path)

    def load(self) -> PersistedCertificateWithPrivateKey:
        return PersistedCertificateWithPrivateKey.read_files(self.cert_path, self.key_path)

    def delete(self) -> None:
        self.cert_path.unlink(missing_ok=True)
        self.key_path.unlink(missing_ok=True)


class LocalBrokerCertificate:
    def __init__(self, path: Path) -> None:
        self.cert_path: Final = path

    def load(self) -> Certificate:
        return Certificate.load_pem(CertificatePEM(self.cert_path.read_bytes()))

    def write(self, cert: bytes) -> None:
        _prepare_certfile_path(self.cert_path)

        # TODO: Do we load and dump the certificate for validation here, or can we skip that?
        with self.cert_path.open(mode="wb") as f:
            f.write(Certificate.load_pem(CertificatePEM(cert)).dump_pem().bytes)

        _set_certfile_permissions(self.cert_path)

    def exists(self) -> bool:
        return self.cert_path.exists()


class RelaysCA:
    def __init__(self, certificate_directory: Path, root_ca: CertificateWithPrivateKey) -> None:
        """Initialize SiteCA with a certificate directory and root CA.

        You should probably use `load_or_create` or `load` instead.
        """
        self.cert_dir: Final[Path] = certificate_directory
        self.root_ca: Final[CertificateWithPrivateKey] = root_ca

    @classmethod
    def load_or_create(
        cls,
        cert_dir: Path,
        site_id: SiteId,
        key_size: int = 4096,
    ) -> RelaysCA:
        try:
            return cls.load(cert_dir)
        except FileNotFoundError:
            return cls.create(cert_dir=cert_dir, site_id=site_id, key_size=key_size)

    @classmethod
    def root_ca_path(cls, cert_dir: Path) -> Path:
        return cert_dir / "relays" / "ca.pem"

    @classmethod
    def load(cls, cert_dir: Path) -> RelaysCA:
        cert_content = cls.root_ca_path(cert_dir).read_text()
        return cls(
            cert_dir,
            CertificateWithPrivateKey.load_combined_file_content(cert_content, passphrase=None),
        )

    @classmethod
    def create(cls, cert_dir: Path, site_id: SiteId, key_size: int = 4096) -> RelaysCA:
        expiry = relativedelta(years=10)
        ca = CertificateWithPrivateKey.generate_self_signed(
            common_name=site_id,
            organization=f"Site '{site_id}' relay signing CA",
            expiry=expiry,
            key_size=key_size,
            is_ca=True,
        )
        cls._save_combined_pem(
            target_file=cls.root_ca_path(cert_dir),
            certificate=ca.certificate,
            private_key=ca.private_key,
            issuer=None,
        )
        log_security_event(
            CertManagementEvent(
                event="certificate created",
                component="relay certificate authority",
                cert=ca.certificate,
                actor=None,
            )
        )
        return cls(cert_dir, ca)

    @staticmethod
    def _save_combined_pem(
        target_file: Path,
        certificate: Certificate,
        private_key: PrivateKey,
        issuer: Certificate | None,
    ) -> None:
        target_file.parent.mkdir(mode=0o770, parents=True, exist_ok=True)
        with target_file.open(mode="wb") as f:
            f.write(private_key.dump_pem(password=None).bytes)
            f.write(certificate.dump_pem().bytes)
            if issuer is not None:
                f.write(issuer.dump_pem().bytes)
        target_file.chmod(mode=0o660)


class DataBackendCA:
    def __init__(self, certificate_directory: Path, root_ca: CertificateWithPrivateKey) -> None:
        self.cert_dir: Final[Path] = certificate_directory
        self.root_ca: Final[CertificateWithPrivateKey] = root_ca

    @classmethod
    def root_ca_path(cls, cert_dir: Path) -> Path:
        return cert_dir / "data_backend_clients" / "ca.pem"

    @classmethod
    def client_certificate_path(cls, cert_dir: Path, site_id: SiteId) -> Path:
        return cert_dir / "data_backend_clients" / f"{site_id}.pem"

    @classmethod
    def load(cls, cert_dir: Path) -> DataBackendCA:
        return cls(
            cert_dir,
            CertificateWithPrivateKey.load_combined_file_content(
                cls.root_ca_path(cert_dir).read_text(), passphrase=None
            ),
        )

    @classmethod
    def create(cls, cert_dir: Path, site_id: SiteId, key_size: int = 4096) -> DataBackendCA:
        ca = CertificateWithPrivateKey.generate_self_signed(
            common_name=f"Site '{site_id}' data backend CA",
            organization=f"Checkmk Site {site_id}",
            expiry=relativedelta(years=10),
            key_size=key_size,
            is_ca=True,
        )
        _save_cert_chain(cls.root_ca_path(cert_dir), [ca.certificate], ca.private_key)
        log_security_event(
            CertManagementEvent(
                event="certificate created",
                component="data backend certificate authority",
                cert=ca.certificate,
                actor=None,
            )
        )
        return cls(cert_dir, ca)

    def create_client_certificate(self, site_id: SiteId, key_size: int = 4096) -> None:
        certificate, private_key = self.root_ca.issue_new_certificate(
            common_name=str(site_id),
            organization=f"Checkmk Site {site_id}",
            subject_alternative_names=SubjectAlternativeNames([SAN.checkmk_site(site_id=site_id)]),
            expiry=relativedelta(years=10),
            key_size=key_size,
            cert_log=issued_certificates_path(self.cert_dir.parent.parent, "data_backend"),
        )
        _save_cert_chain(
            self.client_certificate_path(self.cert_dir, site_id),
            [certificate, self.root_ca.certificate],
            private_key,
        )


class MessagingTrustedCAs:
    def __init__(self, path: Path) -> None:
        self.path: Final = path

    def write(self, certs: bytes) -> None:
        save_bytes_to_file(self.path, certs)

    def update_trust_cme(self, update_from: Iterable[Path]) -> None:
        """Add all customer CAs to the trusted CAs file. Only relevant in a multisite setup."""
        trusted_cas = []
        for path in update_from:
            with suppress(FileNotFoundError):
                trusted_cas.append(path.read_bytes())

        self.write(b"".join(trusted_cas))
