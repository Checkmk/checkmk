// Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
// This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
// conditions defined in the file COPYING, which is part of this source code package.

use crate::constants;
use anyhow::{anyhow, bail, Context, Result as AnyhowResult};
use openssl::hash::MessageDigest;
use openssl::nid::Nid;
use openssl::pkey::PKey;
use openssl::rsa::Rsa;
use openssl::x509::{X509Name, X509Req};
use reqwest::blocking::{Client, ClientBuilder};
use rustls::client::danger::{
    DangerousClientConfigBuilder, HandshakeSignatureValid, ServerCertVerified, ServerCertVerifier,
};
use rustls::client::WebPkiServerVerifier;
use rustls::crypto::{verify_tls12_signature, verify_tls13_signature, CryptoProvider};
use rustls::pki_types::{CertificateDer, PrivateKeyDer, ServerName, UnixTime};
use rustls::{
    CertificateError, ClientConfig, DigitallySignedStruct, Error as RusttlsError, RootCertStore,
    SignatureScheme,
};
use rustls_pemfile::Item;
use std::sync::{Arc, OnceLock};
use x509_parser::prelude::FromDer;

pub fn make_csr(cn: &str) -> AnyhowResult<(String, String)> {
    // https://github.com/sfackler/rust-openssl/blob/master/openssl/examples/mk_certs.rs
    let rsa = Rsa::generate(constants::CERT_RSA_KEY_SIZE)?;
    let key_pair = PKey::from_rsa(rsa)?;

    let mut name = X509Name::builder()?;
    name.append_entry_by_nid(Nid::COMMONNAME, cn)?;
    let name = name.build();

    let mut crt_builder = X509Req::builder()?;
    crt_builder.set_subject_name(&name)?;
    crt_builder.set_pubkey(&key_pair)?;
    crt_builder.sign(&key_pair, MessageDigest::sha256())?;

    Ok((
        String::from_utf8(crt_builder.build().to_pem()?)?,
        String::from_utf8(key_pair.private_key_to_pem_pkcs8()?)?,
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

#[derive(Debug)]
struct CnIsNoUuidAcceptAnyHostname {
    crypto_provider: Arc<CryptoProvider>,
    verifier: Arc<dyn ServerCertVerifier>,
}

impl CnIsNoUuidAcceptAnyHostname {
    pub fn from_roots_and_crypto_provider(
        roots: RootCertStore,
        crypto_provider: &Arc<CryptoProvider>,
    ) -> AnyhowResult<Self> {
        Ok(Self {
            crypto_provider: crypto_provider.clone(),
            verifier: WebPkiServerVerifier::builder_with_provider(
                Arc::new(roots),
                crypto_provider.clone(),
            )
            .build()?,
        })
    }
}

impl ServerCertVerifier for CnIsNoUuidAcceptAnyHostname {
    fn verify_server_cert(
        &self,
        end_entity: &CertificateDer,
        intermediates: &[CertificateDer],
        _server_name: &ServerName,
        ocsp_response: &[u8],
        now: UnixTime,
    ) -> Result<ServerCertVerified, RusttlsError> {
        let cn_checker = CNCheckerUUID::try_from(end_entity)?;
        if cn_checker.cn_is_uuid() {
            return Err(RusttlsError::General(format!(
                "CN in server certificate is a valid UUID: {}",
                cn_checker.cn()
            )));
        }
        self.verifier.verify_server_cert(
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
        verify_tls12_signature(
            message,
            cert,
            dss,
            &self.crypto_provider.signature_verification_algorithms,
        )
    }
    fn verify_tls13_signature(
        &self,
        message: &[u8],
        cert: &CertificateDer<'_>,
        dss: &DigitallySignedStruct,
    ) -> Result<HandshakeSignatureValid, RusttlsError> {
        verify_tls13_signature(
            message,
            cert,
            dss,
            &self.crypto_provider.signature_verification_algorithms,
        )
    }

    fn supported_verify_schemes(&self) -> Vec<SignatureScheme> {
        self.crypto_provider
            .signature_verification_algorithms
            .supported_schemes()
    }
}

/// Accepts any certificate, emulating openssl's `SslVerifyMode::NONE`: the chain
/// is not validated at all (the handshake signatures still are). Used for the
/// trust-on-first-use certificate fetch, which reads the certificate from `seen`
/// once the server has proven to own its key.
#[derive(Debug)]
struct AcceptAnyCertChecker {
    crypto_provider: Arc<CryptoProvider>,
    seen: Arc<OnceLock<CertificateDer<'static>>>,
}

impl ServerCertVerifier for AcceptAnyCertChecker {
    fn verify_server_cert(
        &self,
        _end_entity: &CertificateDer,
        _intermediates: &[CertificateDer],
        _server_name: &ServerName,
        _ocsp_response: &[u8],
        _now: UnixTime,
    ) -> Result<ServerCertVerified, RusttlsError> {
        Ok(ServerCertVerified::assertion())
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
        let _ = self.seen.set(cert.clone().into_owned());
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
        let _ = self.seen.set(cert.clone().into_owned());
        Ok(valid)
    }

    fn supported_verify_schemes(&self) -> Vec<SignatureScheme> {
        self.crypto_provider
            .signature_verification_algorithms
            .supported_schemes()
    }
}

/// Accepts only this end-entity certificate within its validity period, the one
/// from the trust-on-first-use fetch.
#[derive(Debug)]
struct RegistrationCertChecker {
    crypto_provider: Arc<CryptoProvider>,
    pinned: CertificateDer<'static>,
}

impl ServerCertVerifier for RegistrationCertChecker {
    fn verify_server_cert(
        &self,
        end_entity: &CertificateDer,
        _intermediates: &[CertificateDer],
        _server_name: &ServerName,
        _ocsp_response: &[u8],
        now: UnixTime,
    ) -> Result<ServerCertVerified, RusttlsError> {
        if end_entity != &self.pinned {
            return Err(RusttlsError::General(String::from(
                "Server certificate differs from the one fetched before",
            )));
        }
        check_validity_period(end_entity, now).map_err(RusttlsError::InvalidCertificate)?;
        Ok(ServerCertVerified::assertion())
    }

    fn verify_tls12_signature(
        &self,
        message: &[u8],
        cert: &CertificateDer<'_>,
        dss: &DigitallySignedStruct,
    ) -> Result<HandshakeSignatureValid, RusttlsError> {
        verify_tls12_signature(
            message,
            cert,
            dss,
            &self.crypto_provider.signature_verification_algorithms,
        )
    }

    fn verify_tls13_signature(
        &self,
        message: &[u8],
        cert: &CertificateDer<'_>,
        dss: &DigitallySignedStruct,
    ) -> Result<HandshakeSignatureValid, RusttlsError> {
        verify_tls13_signature(
            message,
            cert,
            dss,
            &self.crypto_provider.signature_verification_algorithms,
        )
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
    pub server_root_cert: &'a str,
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
        CnIsNoUuidAcceptAnyHostname::from_roots_and_crypto_provider(
            root_cert_store([handshake_credentials.server_root_cert].into_iter())?,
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
    /// A certificate that this root certificate signed.
    Root(String),
}

pub fn registration_client(trust: &ServerTrust, use_proxy: bool) -> AnyhowResult<Client> {
    match trust {
        ServerTrust::Root(root_cert) => client(
            HandshakeCredentials {
                server_root_cert: root_cert,
                client_identity: None,
            },
            use_proxy,
        ),
        ServerTrust::Confirmed(cert) => {
            let tls_config = DangerousClientConfigBuilder {
                cfg: ClientConfig::builder(),
            }
            .with_custom_certificate_verifier(Arc::new(RegistrationCertChecker {
                crypto_provider: CryptoProvider::get_default()
                    .ok_or(anyhow!("No default crypto provider set"))?
                    .clone(),
                pinned: rustls_certificate(cert)?,
            }))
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
    let seen = Arc::new(OnceLock::new());
    let tls_config = DangerousClientConfigBuilder {
        cfg: ClientConfig::builder(),
    }
    .with_custom_certificate_verifier(Arc::new(AcceptAnyCertChecker {
        crypto_provider: CryptoProvider::get_default()
            .ok_or(anyhow!("No default crypto provider set"))?
            .clone(),
        seen: seen.clone(),
    }))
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
    Ok(String::from_utf8(
        openssl::x509::X509::from_der(server_cert.as_ref())?.to_pem()?,
    )?)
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

pub fn render_asn1_time(asn1_tine: &x509_parser::time::ASN1Time) -> String {
    match asn1_tine.to_rfc2822() {
        Ok(s) => s,
        Err(s) => s,
    }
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

/// A self-signed certificate and its private key, both PEM-encoded, valid
/// between the two UNIX timestamps.
#[cfg(test)]
pub fn self_signed_cert(not_before: i64, not_after: i64) -> (String, String) {
    let key = openssl::pkey::PKey::from_rsa(openssl::rsa::Rsa::generate(2048).unwrap()).unwrap();
    let mut name = openssl::x509::X509NameBuilder::new().unwrap();
    name.append_entry_by_nid(openssl::nid::Nid::COMMONNAME, "heute")
        .unwrap();
    let name = name.build();
    let mut builder = openssl::x509::X509::builder().unwrap();
    builder.set_version(2).unwrap();
    builder.set_subject_name(&name).unwrap();
    builder.set_issuer_name(&name).unwrap();
    builder.set_pubkey(&key).unwrap();
    builder
        .set_not_before(&openssl::asn1::Asn1Time::from_unix(not_before).unwrap())
        .unwrap();
    builder
        .set_not_after(&openssl::asn1::Asn1Time::from_unix(not_after).unwrap())
        .unwrap();
    builder
        .sign(&key, openssl::hash::MessageDigest::sha256())
        .unwrap();
    (
        String::from_utf8(builder.build().to_pem().unwrap()).unwrap(),
        String::from_utf8(key.private_key_to_pem_pkcs8().unwrap()).unwrap(),
    )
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
        let (csr, _key_pair) = make_csr("stuff").unwrap();
        let csr_obj = X509Req::from_pem(csr.as_bytes()).unwrap();
        // A CSR is a simple x509 structure without any extensions, and must be of version 1,
        // which equals to a raw version value of 0.
        // See also https://www.rfc-editor.org/rfc/rfc2986 .
        // This is actually tested in recent versions of python-cryptography and a registration call
        // with a non-compliant CSR would fail.
        assert!(csr_obj.version() == 0)
    }

    #[test]
    fn test_cn_extraction() {
        let cn_checker =
            CNCheckerUUID::try_from(&rustls_certificate(constants::TEST_CERT_OK).unwrap()).unwrap();
        assert_eq!(cn_checker.cn(), "heute");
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

    fn verifier() -> AnyhowResult<CnIsNoUuidAcceptAnyHostname> {
        CnIsNoUuidAcceptAnyHostname::from_roots_and_crypto_provider(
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

    /// Serves one HTTPS request on a free local port with this certificate.
    fn serve_https((cert_pem, key_pem): (String, String)) -> u16 {
        let config = Arc::new(
            rustls::ServerConfig::builder_with_provider(Arc::new(default_provider()))
                .with_safe_default_protocol_versions()
                .unwrap()
                .with_no_client_auth()
                .with_single_cert(
                    vec![rustls_certificate(&cert_pem).unwrap()],
                    rustls_private_key(&key_pem).unwrap(),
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
        port
    }

    /// CMK-38212
    #[test]
    fn test_fetch_server_cert_pem_returns_the_served_cert() {
        let _ = default_provider().install_default();
        let (cert_pem, key_pem) = self_signed_cert(0, 32_503_680_000);
        let port = serve_https((cert_pem.clone(), key_pem));

        assert_eq!(
            rustls_certificate(&fetch_server_cert_pem("127.0.0.1", &port, false).unwrap()).unwrap(),
            rustls_certificate(&cert_pem).unwrap()
        );
    }

    fn pinned_to_cert_ok() -> RegistrationCertChecker {
        RegistrationCertChecker {
            crypto_provider: Arc::new(default_provider()),
            pinned: rustls_certificate(constants::TEST_CERT_OK).unwrap(),
        }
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
        let port = serve_https(self_signed_cert(0, 32_503_680_000));

        assert!(registration_error(
            &ServerTrust::Confirmed(String::from(constants::TEST_CERT_OK)),
            port
        )
        .contains("differs from the one fetched before"));
    }

    /// CMK-38212
    #[test]
    fn test_pin_accepts_the_fetched_cert() {
        let _ = default_provider().install_default();
        let (cert_pem, key_pem) = self_signed_cert(0, 32_503_680_000);
        let port = serve_https((cert_pem.clone(), key_pem));

        assert!(RegistrationCertChecker {
            crypto_provider: Arc::new(default_provider()),
            pinned: rustls_certificate(&fetch_server_cert_pem("127.0.0.1", &port, false).unwrap())
                .unwrap(),
        }
        .verify_server_cert(
            &rustls_certificate(&cert_pem).unwrap(),
            &[],
            &ServerName::try_from("whatever").unwrap(),
            &[],
            UnixTime::now(),
        )
        .is_ok());
    }

    /// CMK-38212
    #[test]
    fn test_confirmed_registration_rejects_expired_server_cert() {
        let (cert_pem, key_pem) = self_signed_cert(946_684_800, 978_307_200);
        let port = serve_https((cert_pem.clone(), key_pem));

        assert!(registration_error(&ServerTrust::Confirmed(cert_pem), port)
            .contains("certificate expired"));
    }

    /// TEST_CERT_OK is valid from 2022 to 3020.
    fn verify_cert_ok_at(
        checker: &RegistrationCertChecker,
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
        assert!(
            check_valid_now(&self_signed_cert(32_503_680_000, 32_535_216_000).0)
                .unwrap_err()
                .to_string()
                .contains("Check the system clock of this host")
        );
    }
}
