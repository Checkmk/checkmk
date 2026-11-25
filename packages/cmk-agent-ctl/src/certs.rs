// Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
// This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
// conditions defined in the file COPYING, which is part of this source code package.

pub mod trusted_cas;

use crate::constants;
use anyhow::{anyhow, bail, Context, Result as AnyhowResult};
use reqwest::blocking::{Client, ClientBuilder};
use rsa::pkcs8::{EncodePrivateKey, LineEnding};
use rustls::client::danger::{
    DangerousClientConfigBuilder, HandshakeSignatureValid, ServerCertVerified, ServerCertVerifier,
};
use rustls::client::WebPkiServerVerifier;
use rustls::crypto::{verify_tls12_signature, verify_tls13_signature, CryptoProvider};
use rustls::pki_types::{CertificateDer, PrivateKeyDer, PrivatePkcs8KeyDer, ServerName, UnixTime};
use rustls::{
    CertificateError, ClientConfig, DigitallySignedStruct, Error as RusttlsError, RootCertStore,
    SignatureScheme,
};
use rustls_pemfile::Item;
use std::sync::{Arc, OnceLock};
use x509_parser::oid_registry::OID_X509_EXT_AUTHORITY_KEY_IDENTIFIER;
use x509_parser::prelude::FromDer;

pub fn make_csr(cn: &str) -> AnyhowResult<(String, String)> {
    let private_key = rsa::RsaPrivateKey::new(
        &mut rand::thread_rng(),
        constants::CERT_RSA_KEY_SIZE as usize,
    )?;
    let private_key_der = private_key.to_pkcs8_der()?;
    let private_key_pem = private_key.to_pkcs8_pem(LineEnding::LF)?;

    let key_pair = rcgen::KeyPair::from_pkcs8_der_and_sign_algo(
        &PrivatePkcs8KeyDer::from(private_key_der.as_bytes()),
        &rcgen::PKCS_RSA_SHA256,
    )?;
    let mut params = rcgen::CertificateParams::default();
    params.distinguished_name = rcgen::DistinguishedName::new();
    params
        .distinguished_name
        .push(rcgen::DnType::CommonName, cn);

    Ok((
        pem_rfc7468::encode_string(
            "CERTIFICATE REQUEST",
            LineEnding::LF,
            params.serialize_request(&key_pair)?.der().as_ref(),
        )
        .map_err(|e| anyhow!("Failed to PEM-encode certificate request: {e}"))?,
        private_key_pem.to_string(),
    ))
}

pub fn root_cert_store<'a>(
    root_certs: impl Iterator<Item = &'a str>,
) -> AnyhowResult<RootCertStore> {
    let mut cert_store = RootCertStore::empty();

    for root_cert in root_certs {
        cert_store.add(rustls_certificate(root_cert)?)?;
    }

    Ok(cert_store)
}

pub struct CNCheckerUUID {
    cn: String,
}

impl CNCheckerUUID {
    pub fn cn(&self) -> &str {
        &self.cn
    }

    pub fn cn_is_uuid(&self) -> bool {
        uuid::Uuid::parse_str(&self.cn).is_ok()
    }
}

impl std::convert::TryFrom<&CertificateDer<'_>> for CNCheckerUUID {
    type Error = RusttlsError;

    fn try_from(certificate: &CertificateDer) -> Result<Self, RusttlsError> {
        let (_rem, cert) =
            x509_parser::certificate::X509Certificate::from_der(certificate.as_ref())
                .map_err(|_e| RusttlsError::InvalidCertificate(CertificateError::BadEncoding))?;

        let common_names =
            common_names(cert.subject()).map_err(|e| RusttlsError::General(e.to_string()))?;

        if common_names.len() != 1 {
            return Err(RusttlsError::General(format!(
                "Expected exactly one CN in certificate, found: {}",
                common_names.join(", ")
            )));
        }

        Ok(Self {
            cn: String::from(common_names[0]),
        })
    }
}

/// How [`ServerCertChecker`] validates the peer certificate chain. The
/// handshake-signature checks (proving the peer holds the key) are identical
/// for every policy — only the chain validation differs.
#[derive(Debug)]
enum ServerCertPolicy {
    /// Accept any certificate, emulating openssl's `SslVerifyMode::NONE`: the
    /// chain is not validated at all (the handshake signatures still are). Used
    /// for the trust-on-first-use certificate fetch, which reads the certificate
    /// from the cell once the server has proven to own its key.
    AcceptAny(Arc<OnceLock<CertificateDer<'static>>>),
    /// Accept only this end-entity certificate within its validity period, the
    /// one from the trust-on-first-use fetch.
    Pinned(CertificateDer<'static>),
    /// Full WebPKI verification against the configured roots, with hostname
    /// checking bypassed, plus rejection of certificates whose CN is a UUID.
    CnIsNoUuidAcceptAnyHostname(Arc<dyn ServerCertVerifier>),
}

#[derive(Debug)]
struct ServerCertChecker {
    crypto_provider: Arc<CryptoProvider>,
    policy: ServerCertPolicy,
}

impl ServerCertChecker {
    fn accept_any(
        seen: Arc<OnceLock<CertificateDer<'static>>>,
        crypto_provider: &Arc<CryptoProvider>,
    ) -> Self {
        Self {
            crypto_provider: crypto_provider.clone(),
            policy: ServerCertPolicy::AcceptAny(seen),
        }
    }

    fn pinned(cert: CertificateDer<'static>, crypto_provider: &Arc<CryptoProvider>) -> Self {
        Self {
            crypto_provider: crypto_provider.clone(),
            policy: ServerCertPolicy::Pinned(cert),
        }
    }

    fn record(&self, cert: &CertificateDer<'_>) {
        if let ServerCertPolicy::AcceptAny(seen) = &self.policy {
            let _ = seen.set(cert.clone().into_owned());
        }
    }

    fn cn_is_no_uuid_accept_any_hostname(
        roots: RootCertStore,
        crypto_provider: &Arc<CryptoProvider>,
    ) -> AnyhowResult<Self> {
        Ok(Self {
            crypto_provider: crypto_provider.clone(),
            policy: ServerCertPolicy::CnIsNoUuidAcceptAnyHostname(
                WebPkiServerVerifier::builder_with_provider(
                    Arc::new(roots),
                    crypto_provider.clone(),
                )
                .build()?,
            ),
        })
    }
}

impl ServerCertVerifier for ServerCertChecker {
    fn verify_server_cert(
        &self,
        end_entity: &CertificateDer,
        intermediates: &[CertificateDer],
        _server_name: &ServerName,
        ocsp_response: &[u8],
        now: UnixTime,
    ) -> Result<ServerCertVerified, RusttlsError> {
        let verifier = match &self.policy {
            ServerCertPolicy::AcceptAny(_) => return Ok(ServerCertVerified::assertion()),
            ServerCertPolicy::Pinned(cert) if end_entity == cert => {
                check_validity_period(end_entity, now).map_err(RusttlsError::InvalidCertificate)?;
                return Ok(ServerCertVerified::assertion());
            }
            ServerCertPolicy::Pinned(_) => {
                return Err(RusttlsError::General(String::from(
                    "Server certificate differs from the one fetched before",
                )))
            }
            ServerCertPolicy::CnIsNoUuidAcceptAnyHostname(verifier) => verifier,
        };

        let cn_checker = CNCheckerUUID::try_from(end_entity)?;
        if cn_checker.cn_is_uuid() {
            return Err(RusttlsError::General(format!(
                "CN in server certificate is a valid UUID: {}",
                cn_checker.cn()
            )));
        }
        verifier.verify_server_cert(
            end_entity,
            intermediates,
            // emulate reqwest::ClientBuilder::danger_accept_invalid_hostnames
            &ServerName::try_from(cn_checker.cn()).map_err(|e| {
                RusttlsError::General(format!(
                    "CN in server certificate cannot be used as server name: {e}"
                ))
            })?,
            ocsp_response,
            now,
        )
    }

    fn verify_tls12_signature(
        &self,
        message: &[u8],
        cert: &CertificateDer<'_>,
        dss: &DigitallySignedStruct,
    ) -> Result<HandshakeSignatureValid, RusttlsError> {
        let valid = verify_tls12_signature(
            message,
            cert,
            dss,
            &self.crypto_provider.signature_verification_algorithms,
        )?;
        self.record(cert);
        Ok(valid)
    }

    fn verify_tls13_signature(
        &self,
        message: &[u8],
        cert: &CertificateDer<'_>,
        dss: &DigitallySignedStruct,
    ) -> Result<HandshakeSignatureValid, RusttlsError> {
        let valid = verify_tls13_signature(
            message,
            cert,
            dss,
            &self.crypto_provider.signature_verification_algorithms,
        )?;
        self.record(cert);
        Ok(valid)
    }

    fn supported_verify_schemes(&self) -> Vec<SignatureScheme> {
        self.crypto_provider
            .signature_verification_algorithms
            .supported_schemes()
    }
}

fn check_validity_period(cert: &CertificateDer, now: UnixTime) -> Result<(), CertificateError> {
    let (_rem, cert) = x509_parser::certificate::X509Certificate::from_der(cert.as_ref())
        .map_err(|_e| CertificateError::BadEncoding)?;
    let unix_time = |time: &x509_parser::time::ASN1Time| {
        UnixTime::since_unix_epoch(std::time::Duration::from_secs(
            u64::try_from(time.timestamp()).unwrap_or(0),
        ))
    };
    let not_before = unix_time(&cert.validity().not_before);
    let not_after = unix_time(&cert.validity().not_after);
    if now < not_before {
        return Err(CertificateError::NotValidYetContext {
            time: now,
            not_before,
        });
    }
    if now > not_after {
        return Err(CertificateError::ExpiredContext {
            time: now,
            not_after,
        });
    }
    Ok(())
}

pub fn check_valid_now(cert_pem: &str) -> AnyhowResult<()> {
    let pem = parse_pem(cert_pem)?;
    let validity = pem.parse_x509()?.validity().clone();
    match check_validity_period(
        &CertificateDer::from(pem.contents.as_slice()),
        UnixTime::now(),
    ) {
        Ok(()) => Ok(()),
        Err(CertificateError::NotValidYetContext { .. }) => Err(anyhow!(
            "The certificate is not valid before {}. Check the system clock of this host.",
            render_asn1_time(&validity.not_before)
        )),
        Err(CertificateError::ExpiredContext { .. }) => Err(anyhow!(
            "The certificate expired on {}.",
            render_asn1_time(&validity.not_after)
        )),
        Err(error) => Err(anyhow!("{error}")),
    }
}

pub struct TLSIdentity {
    pub cert_chain: Vec<CertificateDer<'static>>,
    pub key_der: PrivateKeyDer<'static>,
}

pub struct HandshakeCredentials<'a> {
    /// The site CAs trusted to verify the receiver's server certificate. More than one may be
    /// present during graceful SiteCA rotation, so that both the old and the new CA are accepted.
    pub server_root_certs: Vec<&'a str>,
    pub client_identity: Option<TLSIdentity>,
}

fn tls_config(
    handshake_credentials: HandshakeCredentials,
    crypto_provider: &Arc<CryptoProvider>,
) -> AnyhowResult<ClientConfig> {
    let builder = DangerousClientConfigBuilder {
        cfg: ClientConfig::builder(),
    }
    .with_custom_certificate_verifier(Arc::new(
        ServerCertChecker::cn_is_no_uuid_accept_any_hostname(
            root_cert_store(handshake_credentials.server_root_certs.iter().copied())?,
            crypto_provider,
        )?,
    ));
    Ok(match handshake_credentials.client_identity {
        Some(identity) => builder.with_client_auth_cert(identity.cert_chain, identity.key_der)?,
        None => builder.with_no_client_auth(),
    })
}

pub fn client(
    handshake_credentials: HandshakeCredentials,
    use_proxy: bool,
) -> AnyhowResult<Client> {
    build(
        ClientBuilder::new().use_preconfigured_tls(tls_config(
            handshake_credentials,
            CryptoProvider::get_default().ok_or(anyhow!("No default crypto provider set"))?,
        )?),
        use_proxy,
    )
}

/// How a registration verifies the certificate of the agent receiver.
#[derive(Debug, PartialEq)]
pub enum ServerTrust {
    /// Only this certificate, from the trust-on-first-use fetch.
    Confirmed(String),
    /// A certificate that one of these root certificates signed.
    Roots(Vec<String>),
}

pub fn registration_client(trust: &ServerTrust, use_proxy: bool) -> AnyhowResult<Client> {
    match trust {
        ServerTrust::Roots(root_certs) => client(
            HandshakeCredentials {
                server_root_certs: root_certs.iter().map(String::as_str).collect(),
                client_identity: None,
            },
            use_proxy,
        ),
        ServerTrust::Confirmed(cert) => {
            let crypto_provider =
                CryptoProvider::get_default().ok_or(anyhow!("No default crypto provider set"))?;
            let tls_config = DangerousClientConfigBuilder {
                cfg: ClientConfig::builder(),
            }
            .with_custom_certificate_verifier(Arc::new(ServerCertChecker::pinned(
                rustls_certificate(cert)?,
                crypto_provider,
            )))
            .with_no_client_auth();
            build(
                ClientBuilder::new().use_preconfigured_tls(tls_config),
                use_proxy,
            )
        }
    }
}

fn build(client_builder: ClientBuilder, use_proxy: bool) -> AnyhowResult<Client> {
    let client_builder = if use_proxy {
        client_builder
    } else {
        client_builder.no_proxy()
    };
    Ok(client_builder.build()?)
}

/// Takes the route of the registration request, through the proxy if `use_proxy` is set.
pub fn fetch_server_cert_pem(server: &str, port: &u16, use_proxy: bool) -> AnyhowResult<String> {
    let crypto_provider =
        CryptoProvider::get_default().ok_or(anyhow!("No default crypto provider set"))?;
    let seen = Arc::new(OnceLock::new());
    let tls_config = DangerousClientConfigBuilder {
        cfg: ClientConfig::builder(),
    }
    .with_custom_certificate_verifier(Arc::new(ServerCertChecker::accept_any(
        seen.clone(),
        crypto_provider,
    )))
    .with_no_client_auth();
    let request = build(
        ClientBuilder::new()
            .use_preconfigured_tls(tls_config)
            .redirect(reqwest::redirect::Policy::none()),
        use_proxy,
    )?
    .head(format!("https://{server}:{port}"))
    .send();

    // A server that has proven to own its key shows its certificate, even if it doesn't speak HTTP.
    let server_cert = match (seen.get(), request) {
        (Some(cert), _) => cert,
        (None, Err(err)) => return Err(err.into()),
        (None, Ok(_)) => bail!("The server presented no certificate"),
    };
    pem_rfc7468::encode_string("CERTIFICATE", LineEnding::LF, server_cert.as_ref())
        .map_err(|e| anyhow!("Failed to PEM-encode server certificate: {e}"))
}

pub fn parse_pem(cert: &str) -> AnyhowResult<x509_parser::pem::Pem> {
    x509_parser::pem::Pem::iter_from_buffer(cert.as_bytes())
        .next()
        .context("Input data does not contain a PEM block")?
        .context("PEM data invalid")
}

pub fn common_names<'a>(x509_name: &'a x509_parser::x509::X509Name) -> AnyhowResult<Vec<&'a str>> {
    x509_name
        .iter_common_name()
        .map(|n| {
            n.as_str()
                .map_err(|e| anyhow!(format!("Failed to parse CN to string: {e}")))
        })
        .collect::<AnyhowResult<Vec<_>>>()
}

pub fn has_authority_key_identifier(
    certificate: &x509_parser::certificate::X509Certificate,
) -> bool {
    matches!(
        certificate.get_extension_unique(&OID_X509_EXT_AUTHORITY_KEY_IDENTIFIER),
        Ok(Some(_))
    )
}

pub fn render_asn1_time(asn1_tine: &x509_parser::time::ASN1Time) -> String {
    match asn1_tine.to_rfc2822() {
        Ok(s) => s,
        Err(s) => s,
    }
}

/// SHA-256 fingerprint of a DER-encoded certificate, rendered as uppercase hex
/// bytes separated by colons (e.g. "AB:CD:...:9F"). This matches the format the
/// Checkmk GUI uses for certificate fingerprints.
pub fn sha256_fingerprint(der: &[u8]) -> String {
    use sha2::{Digest, Sha256};
    Sha256::digest(der)
        .iter()
        .map(|byte| format!("{byte:02X}"))
        .collect::<Vec<_>>()
        .join(":")
}

pub fn rustls_private_key(key_pem: &str) -> AnyhowResult<PrivateKeyDer<'static>> {
    if let Item::Pkcs8Key(it) = rustls_pemfile::read_one(&mut key_pem.to_owned().as_bytes())?
        .context("Could not load private key")?
    {
        Ok(PrivateKeyDer::Pkcs8(it))
    } else {
        bail!("Could not process private key")
    }
}

pub fn rustls_certificate(cert_pem: &str) -> AnyhowResult<CertificateDer<'static>> {
    if let Item::X509Certificate(it) =
        rustls_pemfile::read_one(&mut cert_pem.to_owned().as_bytes())?
            .context("Could not load certificate")?
    {
        Ok(it)
    } else {
        bail!("Could not process certificate")
    }
}

#[cfg(test)]
mod test_cn_no_uuid {
    use super::super::constants;
    use super::*;
    use rustls::crypto::ring::default_provider;
    use std::io::{Read, Write};
    use std::net::TcpListener;

    #[test]
    fn test_csr_version() {
        let (csr, key) = make_csr("stuff").unwrap();
        let csr_pem = parse_pem(&csr).unwrap();
        let (_rem, csr_obj) =
            x509_parser::certification_request::X509CertificationRequest::from_der(
                &csr_pem.contents,
            )
            .unwrap();
        // A CSR is a simple x509 structure without any extensions, and must be of version 1,
        // which equals to a raw version value of 0.
        // See also https://www.rfc-editor.org/rfc/rfc2986 .
        // This is actually tested in recent versions of python-cryptography and a registration call
        // with a non-compliant CSR would fail.
        assert!(csr_obj.certification_request_info.version.0 == 0);
        assert_eq!(
            common_names(&csr_obj.certification_request_info.subject).unwrap(),
            ["stuff"]
        );
        // The private key must remain consumable by our TLS stack.
        assert!(rustls_private_key(&key).is_ok());
    }

    #[test]
    fn test_cn_extraction() {
        let cn_checker =
            CNCheckerUUID::try_from(&rustls_certificate(constants::TEST_CERT_OK).unwrap()).unwrap();
        assert_eq!(cn_checker.cn(), "heute");
    }

    #[test]
    fn test_missing_authority_key_identifier() {
        // TEST_CERT_CN_UUID has the shape of an agent certificate from an older Checkmk
        // version: subject alternative name and basic constraints, but no authority key
        // identifier.
        let cert = rustls_certificate(constants::TEST_CERT_CN_UUID).unwrap();
        let (_rem, cert) =
            x509_parser::certificate::X509Certificate::from_der(cert.as_ref()).unwrap();
        assert!(!has_authority_key_identifier(&cert));
    }

    #[test]
    fn test_verify_no_uuid() {
        let cn_checker =
            CNCheckerUUID::try_from(&rustls_certificate(constants::TEST_CERT_OK).unwrap()).unwrap();
        assert!(!cn_checker.cn_is_uuid());
    }

    #[test]
    fn test_verify_uiid() {
        let cn_checker =
            CNCheckerUUID::try_from(&rustls_certificate(constants::TEST_CERT_CN_UUID).unwrap())
                .unwrap();
        assert!(cn_checker.cn_is_uuid());
    }

    fn verifier() -> AnyhowResult<ServerCertChecker> {
        ServerCertChecker::cn_is_no_uuid_accept_any_hostname(
            root_cert_store([constants::TEST_ROOT_CERT].into_iter())?,
            &Arc::new(default_provider()),
        )
    }

    #[test]
    fn test_verify_server_cert_ok() {
        assert!(verifier()
            .unwrap()
            .verify_server_cert(
                &rustls_certificate(constants::TEST_CERT_OK).unwrap(),
                &[],
                &ServerName::try_from("lsdafhgldfhg").unwrap(),
                &[],
                UnixTime::now(),
            )
            .is_ok());
    }

    #[test]
    fn test_verify_server_cert_cn_is_uuid() {
        assert_eq!(
            match verifier()
                .unwrap()
                .verify_server_cert(
                    &rustls_certificate(constants::TEST_CERT_CN_UUID).unwrap(),
                    &[],
                    &ServerName::try_from("lsdafhgldfhg").unwrap(),
                    &[],
                    UnixTime::now(),
                )
                .unwrap_err()
            {
                rustls::Error::General(s) => s,
                _ => panic!("Wrong error type"),
            },
            "CN in server certificate is a valid UUID: cf771eeb-b666-4673-95c9-683960fb2939"
        )
    }

    #[test]
    fn test_verify_server_cert_invalid_signature() {
        assert!(verifier()
            .unwrap()
            .verify_server_cert(
                &rustls_certificate(constants::TEST_CERT_INVALID_SIGNATURE).unwrap(),
                &[],
                &ServerName::try_from("lsdafhgldfhg").unwrap(),
                &[],
                UnixTime::now(),
            )
            .is_err());
    }

    fn pinned_to_cert_ok() -> ServerCertChecker {
        ServerCertChecker::pinned(
            rustls_certificate(constants::TEST_CERT_OK).unwrap(),
            &Arc::new(default_provider()),
        )
    }

    /// CMK-38212
    #[test]
    fn test_pinned_accepts_the_confirmed_cert() {
        assert!(pinned_to_cert_ok()
            .verify_server_cert(
                &rustls_certificate(constants::TEST_CERT_OK).unwrap(),
                &[],
                &ServerName::try_from("whatever").unwrap(),
                &[],
                UnixTime::now(),
            )
            .is_ok());
    }

    /// CMK-38212
    #[test]
    fn test_pinned_rejects_another_cert() {
        assert!(pinned_to_cert_ok()
            .verify_server_cert(
                &rustls_certificate(constants::TEST_CERT_CN_UUID).unwrap(),
                &[],
                &ServerName::try_from("whatever").unwrap(),
                &[],
                UnixTime::now(),
            )
            .is_err());
    }

    fn registration_error(trust: &ServerTrust, port: u16) -> String {
        let _ = default_provider().install_default();
        format!(
            "{:#}",
            anyhow::Error::from(
                registration_client(trust, false)
                    .unwrap()
                    .get(format!("https://127.0.0.1:{port}"))
                    .send()
                    .unwrap_err()
            )
        )
    }

    /// CMK-38212
    #[test]
    fn test_confirmed_registration_rejects_another_server_cert() {
        let (port, _) =
            serve_https(rcgen::CertificateParams::new(vec![String::from("heute")]).unwrap());

        assert!(registration_error(
            &ServerTrust::Confirmed(String::from(constants::TEST_CERT_OK)),
            port
        )
        .contains("differs from the one fetched before"));
    }

    /// CMK-38212
    #[test]
    fn test_confirmed_registration_rejects_expired_server_cert() {
        let mut params = rcgen::CertificateParams::new(vec![String::from("heute")]).unwrap();
        params.not_before = rcgen::date_time_ymd(2000, 1, 1);
        params.not_after = rcgen::date_time_ymd(2001, 1, 1);
        let (port, cert) = serve_https(params);

        assert!(registration_error(
            &ServerTrust::Confirmed(
                pem_rfc7468::encode_string("CERTIFICATE", LineEnding::LF, cert.as_ref()).unwrap()
            ),
            port
        )
        .contains("certificate expired"));
    }

    /// TEST_CERT_OK is valid from 2022 to 3020.
    fn verify_cert_ok_at(
        checker: &ServerCertChecker,
        secs_since_epoch: u64,
    ) -> Result<ServerCertVerified, RusttlsError> {
        checker.verify_server_cert(
            &rustls_certificate(constants::TEST_CERT_OK).unwrap(),
            &[],
            &ServerName::try_from("whatever").unwrap(),
            &[],
            UnixTime::since_unix_epoch(std::time::Duration::from_secs(secs_since_epoch)),
        )
    }

    /// CMK-38212
    #[test]
    fn test_pinned_rejects_the_confirmed_cert_before_its_validity_period() {
        assert!(matches!(
            verify_cert_ok_at(&pinned_to_cert_ok(), 0),
            Err(RusttlsError::InvalidCertificate(
                CertificateError::NotValidYetContext { .. }
            ))
        ));
    }

    /// CMK-38212
    #[test]
    fn test_pinned_rejects_the_confirmed_cert_after_its_validity_period() {
        assert!(matches!(
            verify_cert_ok_at(&pinned_to_cert_ok(), 40_000_000_000),
            Err(RusttlsError::InvalidCertificate(
                CertificateError::ExpiredContext { .. }
            ))
        ));
    }

    /// CMK-38212
    #[test]
    fn test_check_valid_now_names_the_clock_for_a_cert_not_valid_yet() {
        let mut params = rcgen::CertificateParams::new(vec![String::from("heute")]).unwrap();
        params.not_before = rcgen::date_time_ymd(3000, 1, 1);
        params.not_after = rcgen::date_time_ymd(3001, 1, 1);
        let cert = params
            .self_signed(&rcgen::KeyPair::generate().unwrap())
            .unwrap();

        assert!(check_valid_now(
            &pem_rfc7468::encode_string("CERTIFICATE", LineEnding::LF, cert.der()).unwrap()
        )
        .unwrap_err()
        .to_string()
        .contains("Check the system clock of this host"));
    }

    #[test]
    fn test_accept_any_accepts_untrusted_cert() {
        // The accept-any policy must accept a certificate the verifying policy
        // rejects (untrusted / invalid signature); only the handshake-signature
        // check remains, which this static certificate does not exercise.
        let checker = ServerCertChecker::accept_any(Arc::default(), &Arc::new(default_provider()));
        assert!(checker
            .verify_server_cert(
                &rustls_certificate(constants::TEST_CERT_INVALID_SIGNATURE).unwrap(),
                &[],
                &ServerName::try_from("whatever").unwrap(),
                &[],
                UnixTime::now(),
            )
            .is_ok());
    }

    /// Serves one HTTPS request on a free local port, with a self-signed
    /// certificate made from `params`.
    fn serve_https(params: rcgen::CertificateParams) -> (u16, CertificateDer<'static>) {
        let key_pair = rcgen::KeyPair::generate().unwrap();
        let cert = params.self_signed(&key_pair).unwrap().der().clone();
        let config = Arc::new(
            rustls::ServerConfig::builder_with_provider(Arc::new(default_provider()))
                .with_safe_default_protocol_versions()
                .unwrap()
                .with_no_client_auth()
                .with_single_cert(
                    vec![cert.clone()],
                    PrivateKeyDer::Pkcs8(PrivatePkcs8KeyDer::from(key_pair.serialize_der())),
                )
                .unwrap(),
        );
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let port = listener.local_addr().unwrap().port();
        std::thread::spawn(move || {
            let (stream, _) = listener.accept().unwrap();
            let mut tls =
                rustls::StreamOwned::new(rustls::ServerConnection::new(config).unwrap(), stream);
            let mut request = Vec::new();
            let mut buffer = [0; 1024];
            while !request.ends_with(b"\r\n\r\n") {
                match tls.read(&mut buffer) {
                    Ok(0) | Err(_) => return,
                    Ok(n) => request.extend_from_slice(&buffer[..n]),
                }
            }
            let _ = tls.write_all(b"HTTP/1.1 404 Not Found\r\ncontent-length: 0\r\n\r\n");
            tls.conn.send_close_notify();
            let _ = tls.flush();
        });
        (port, cert)
    }

    /// CMK-38212
    #[test]
    fn test_fetch_server_cert_pem_returns_the_served_cert() {
        let _ = default_provider().install_default();
        let (port, cert) =
            serve_https(rcgen::CertificateParams::new(vec![String::from("heute")]).unwrap());

        assert_eq!(
            rustls_certificate(&fetch_server_cert_pem("127.0.0.1", &port, false).unwrap()).unwrap(),
            cert
        );
    }
}
