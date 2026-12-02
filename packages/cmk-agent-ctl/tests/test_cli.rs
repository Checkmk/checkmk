// Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
// This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
// conditions defined in the file COPYING, which is part of this source code package.

// Test files are compiled to seperate crates, so there
// may be some unused functions in the common module
#![allow(dead_code)]

#[cfg(not(feature = "build_system_bazel"))]
mod common;

#[cfg(feature = "build_system_bazel")]
extern crate common;

#[cfg(unix)]
use anyhow::Result as AnyhowResult;

use common::agent;

use assert_cmd::prelude::OutputAssertExt;
use cmk_agent_ctl::configuration::config;
use cmk_agent_ctl::configuration::write_lock::WriteLock;
#[cfg(unix)]
use predicates::prelude::predicate;
use std::fs;
use std::path::Path;

const SUPPORTED_MODES: [&str; 12] = [
    "daemon",
    "delete",
    "delete-all",
    "dump",
    "help",
    "import",
    "proxy-register",
    "pull",
    "push",
    "register",
    "register-new",
    "status",
];

lazy_static::lazy_static! {
    static ref REQUIRED_ARGUMENTS: std::collections::HashMap<&'static str, Vec<&'static str>> = {
        std::collections::HashMap::from([
            ("delete", vec!["some-connection"]),
            ("register", vec!["-s", "server", "-i", "site", "-U", "user", "-H", "host"]),
            ("proxy-register", vec!["-s", "server", "-i", "site", "-U", "user", "-H", "host"]),
            ("register-new", vec!["-s", "server", "-i", "site", "-U", "user"]),
        ])
    };
}

fn test_supported_modes(help_stdout: String) -> bool {
    let mut n_modes_found = 0;
    for line in help_stdout.split('\n') {
        for mode in SUPPORTED_MODES {
            if line.starts_with(format!("  {mode}").as_str()) {
                n_modes_found += 1;
                break;
            }
        }
    }
    n_modes_found == SUPPORTED_MODES.len()
}

#[test]
fn test_help() {
    let output = assert_cmd::Command::new(common::controller_command_path())
        .arg("-h")
        .unwrap();
    let stdout = std::str::from_utf8(&output.stdout).unwrap();
    assert!(stdout.contains("Checkmk agent controller"));
    assert!(test_supported_modes(String::from(stdout)));
    assert_eq!(&output.stderr, b"");
    output.assert().success();
}

const PASSWORD_VARIABLE: &str = "CMK_AGENT_CTL_REGISTRATION_PASSWORD";

#[test]
fn test_help_names_the_password_variable_without_its_value() {
    for mode in ["register", "register-new", "proxy-register"] {
        let output = assert_cmd::Command::new(common::controller_command_path())
            .env(PASSWORD_VARIABLE, "secret-from-environment")
            .args([mode, "--help"])
            .unwrap();

        let stdout = String::from_utf8_lossy(&output.stdout);
        assert!(stdout.contains(PASSWORD_VARIABLE), "{mode}: {stdout}");
        assert!(
            !stdout.contains("secret-from-environment"),
            "{mode}: {stdout}"
        );
    }
}

/// Serves one TLS handshake on a free local port and closes the port afterwards.
fn serve_one_handshake() -> u16 {
    let key_pair = rcgen::KeyPair::generate().unwrap();
    let cert = rcgen::CertificateParams::new(vec![String::from("site")])
        .unwrap()
        .self_signed(&key_pair)
        .unwrap();
    let config = std::sync::Arc::new(
        rustls::ServerConfig::builder_with_provider(std::sync::Arc::new(
            rustls::crypto::ring::default_provider(),
        ))
        .with_safe_default_protocol_versions()
        .unwrap()
        .with_no_client_auth()
        .with_single_cert(
            vec![cert.der().clone()],
            rustls::pki_types::PrivateKeyDer::Pkcs8(rustls::pki_types::PrivatePkcs8KeyDer::from(
                key_pair.serialize_der(),
            )),
        )
        .unwrap(),
    );
    let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
    let port = listener.local_addr().unwrap().port();
    std::thread::spawn(move || {
        let (mut stream, _) = listener.accept().unwrap();
        drop(listener);
        let _ = rustls::ServerConnection::new(config)
            .unwrap()
            .complete_io(&mut stream);
    });
    port
}

#[test]
fn test_the_password_variable_replaces_the_prompt() {
    if agent::is_elevation_required() {
        println!("Test is skipped, must be in elevated mode");
        return;
    }

    let test_dir = common::setup_test_dir("cmk_agent_ctl_test_password_variable-");
    // The port serves only the certificate fetch, so the registration fails at its
    // first request to the site. The controller sends it only once it has the password.
    let port = serve_one_handshake();

    let output = assert_cmd::Command::new(common::controller_command_path())
        .timeout(std::time::Duration::from_secs(60))
        .env("DEBUG_HOME_DIR", test_dir.path())
        .env(PASSWORD_VARIABLE, "secret-from-environment")
        .args(["proxy-register", "--trust-cert", "-i", "site", "-H", "host"])
        .args(["-U", "user", "-s", &format!("127.0.0.1:{port}")])
        .output()
        .unwrap();

    let stderr = String::from_utf8_lossy(&output.stderr);
    assert!(!stderr.contains("Password for Checkmk user"), "{stderr}");
    assert!(
        stderr.contains("Calling registration endpoint failed"),
        "{stderr}"
    );
}

#[test]
fn test_the_password_variable_is_refused_with_a_one_time_token() {
    let output = assert_cmd::Command::new(common::controller_command_path())
        .timeout(std::time::Duration::from_secs(60))
        .env(PASSWORD_VARIABLE, "secret-from-environment")
        .args(["proxy-register", "-s", "127.0.0.1:8000", "-i", "site"])
        .args(["-H", "host", "--ott", "token"])
        .output()
        .unwrap();

    let stderr = String::from_utf8_lossy(&output.stderr);
    assert!(stderr.contains("cannot be used with"), "{stderr}");
    assert!(!stderr.contains("secret-from-environment"), "{stderr}");
}

#[cfg(unix)]
#[tokio::test(flavor = "multi_thread")]
async fn test_dump() -> AnyhowResult<()> {
    let test_dir = common::setup_test_dir("cmk_agent_ctl_test_dump-");

    let test_agent_output = "some test agent output";
    let agent_socket_address = agent::linux::setup_agent_socket_path(test_dir.path());
    let expected_remote_address = Some("\n");
    let agent_stream_thread = tokio::spawn(agent::linux::one_time_agent_response(
        agent_socket_address,
        test_agent_output,
        expected_remote_address,
    ));

    let mut cmd = assert_cmd::Command::new(common::controller_command_path());

    cmd.env("DEBUG_HOME_DIR", test_dir.path())
        .arg("-vv")
        .arg("dump")
        .unwrap()
        .assert()
        .success()
        .stdout(predicate::str::contains(test_agent_output));

    agent_stream_thread.await??;
    test_dir.close()?;

    Ok(())
}

/// Tests that 'cmk-agent-ctl' errors if it cannot switch to the correct user.
#[cfg(unix)]
#[test]
fn test_fail_become_user() {
    // If the environment variable DEBUG_HOME_DIR is set this test will hang.
    std::env::remove_var("DEBUG_HOME_DIR");
    for mode in SUPPORTED_MODES {
        if mode == "help" {
            continue;
        }
        let mut cmd = assert_cmd::Command::new(common::controller_command_path());
        let err = cmd
            .arg(mode)
            .args(REQUIRED_ARGUMENTS.get(mode).unwrap_or(&vec![]))
            .unwrap_err();
        let output = err.as_output().unwrap();
        assert_eq!(output.status.code(), Some(1));
        assert_eq!(output.stdout, b"");
        assert!(std::str::from_utf8(&output.stderr)
            .unwrap()
            .contains("Failed to run as user 'cmk-agent'."));
    }
}

#[cfg(unix)]
#[test]
fn test_fail_socket_missing() {
    let error_message_socket = "Something seems wrong with the agent socket";

    for mode in SUPPORTED_MODES {
        let mut cmd = assert_cmd::Command::new(common::controller_command_path());
        let output_res = cmd
            .timeout(std::time::Duration::from_secs(1))
            .env("DEBUG_HOME_DIR", "whatever")
            .arg(mode)
            .args(REQUIRED_ARGUMENTS.get(mode).unwrap_or(&vec![]))
            .ok();

        match mode {
            // these commands are expected to fail due to missing socket
            "register" | "register-new" | "import" => {
                let err = output_res.unwrap_err();
                let stderr = std::str::from_utf8(&err.as_output().unwrap().stderr).unwrap();
                assert!(stderr.contains(error_message_socket));
            }
            // for other failing commands, we make sure that the failure is *not* due to the socket
            _ => {
                if let Err(err) = output_res {
                    let stderr = std::str::from_utf8(&err.as_output().unwrap().stderr).unwrap();
                    assert!(!stderr.contains(error_message_socket));
                }
            }
        }
    }
}

fn write_legacy_registry(path: impl AsRef<Path>) {
    fs::write(
        path,
        r#"{
        "push": {},
        "pull": {
          "server:8000/site": {
            "uuid": "9a2c4eb5-35f5-4bf7-82c0-e2f2c06215ea",
            "private_key": "private_key",
            "certificate": "certificate",
            "root_cert": "root_cert"
          }
        },
        "pull_imported": []
      }"#,
    )
    .unwrap();
}

#[test]
#[cfg_attr(target_os = "windows", ignore)] // skipped in windows as a flaky
fn test_migration_is_always_triggered() {
    let test_dir = common::setup_test_dir("cmk-agent-ctl_test_migration_is_always_triggered");
    let path_registry = test_dir.path().join("registered_connections.json");

    for mode in SUPPORTED_MODES {
        if mode == "help" {
            continue;
        }
        write_legacy_registry(&path_registry);
        assert!(config::Registry::from_file(&path_registry).is_err());
        let mut cmd = assert_cmd::Command::new(common::controller_command_path());
        cmd.timeout(std::time::Duration::from_secs(5))
            .env("DEBUG_HOME_DIR", test_dir.path())
            .arg(mode)
            .args(REQUIRED_ARGUMENTS.get(mode).unwrap_or(&vec![]))
            .assert();
        assert!(config::Registry::from_file(&path_registry).is_ok())
    }
}

/// CMK-42587 AC2
#[test]
fn test_a_registry_saved_while_waiting_skips_the_legacy_format_migration() {
    let test_dir = common::setup_test_dir("cmk-agent-ctl_test_skips_the_legacy_format_migration");
    let path_registry = test_dir.path().join("registered_connections.json");
    write_legacy_registry(&path_registry);
    let other_writer = WriteLock::acquire(
        &test_dir.path().join("registered_connections.lock"),
        std::num::NonZeroU32::MIN,
        std::time::Duration::ZERO,
    )
    .unwrap();

    let mut waiting = std::process::Command::new(common::controller_command_path())
        .env("DEBUG_HOME_DIR", test_dir.path())
        .arg("status")
        .arg("--no-query-remote")
        .spawn()
        .unwrap();
    // Lets the controller find the legacy format and reach the lock.
    std::thread::sleep(std::time::Duration::from_secs(1));
    fs::write(
        &path_registry,
        r#"{"push": {}, "pull_imported": [], "pull": {"server/site": {
            "uuid": "8f0e3a1c-5b2d-4e6f-9a7b-0c1d2e3f4a5b", "private_key": "key",
            "certificate": "cert", "root_certs": ["root"], "receiver_port": 8000,
            "agent_update_authorization": "community_edition"}}}"#,
    )
    .unwrap();
    drop(other_writer);

    assert!(waiting.wait().unwrap().success());
    assert_eq!(
        config::Registry::from_file(&path_registry)
            .unwrap()
            .get_standard_pull_connections()
            .count(),
        1
    );
}

/// CMK-39588 AC7. proxy-register needs no test: it writes no connection that
/// could become the source.
#[test]
fn test_import_does_not_record_an_update_source() {
    if agent::is_elevation_required() {
        println!("Test is skipped, must be in elevated mode");
        return;
    }

    let test_dir =
        common::setup_test_dir("cmk-agent-ctl_test_import_does_not_record_an_update_source");
    // A plain file passes the check for a writable agent socket, which import requires.
    #[cfg(unix)]
    fs::write(agent::linux::setup_agent_socket_path(test_dir.path()), "").unwrap();

    assert_cmd::Command::new(common::controller_command_path())
        .timeout(std::time::Duration::from_secs(5))
        .env("DEBUG_HOME_DIR", test_dir.path())
        .arg("import")
        // One line, as proxy-register prints it: the import reads one line from stdin.
        .write_stdin(concat!(
            r#"{"agent_controller_version": "3.0.0", "connection": {"#,
            r#""uuid": "9a2c4eb5-35f5-4bf7-82c0-e2f2c06215ea", "private_key": "private_key", "#,
            r#""certificate": "certificate", "root_certs": ["root_cert"]}}"#,
        ))
        .assert()
        .success();

    assert!(test_dir.path().join("registered_connections.json").exists());
    assert!(!test_dir.path().join("agent-update-state.json").exists());
}

#[cfg(unix)]
fn run_in(home_dir: &Path, args: &[&str]) -> std::process::Output {
    assert_cmd::Command::new(common::controller_command_path())
        .env("DEBUG_HOME_DIR", home_dir)
        .env_remove("RUST_LOG")
        .args(args)
        .assert()
        .success()
        .get_output()
        .clone()
}

/// The daemon runs until the timeout kills it.
#[cfg(unix)]
fn run_daemon_in(home_dir: &Path) -> std::process::Output {
    assert_cmd::Command::new(common::controller_command_path())
        .timeout(std::time::Duration::from_secs(2))
        .env("DEBUG_HOME_DIR", home_dir)
        .env_remove("RUST_LOG")
        .arg("daemon")
        .output()
        .unwrap()
}

/// CMK-41736 AC1, AC5
#[cfg(unix)]
#[test]
fn test_the_daemon_logs_info_to_the_file_and_not_to_stderr() {
    let test_dir = common::setup_test_dir("cmk_agent_ctl_test_log_file-");

    let output = run_daemon_in(test_dir.path());

    let log = fs::read_to_string(test_dir.path().join("cmk-agent-ctl.log")).unwrap();
    assert!(log.contains("Loaded config"), "{log}");
    assert!(!String::from_utf8_lossy(&output.stderr).contains("Loaded config"));
}

/// CMK-41736 AC3
#[cfg(unix)]
#[test]
fn test_status_writes_no_log_file() {
    let test_dir = common::setup_test_dir("cmk_agent_ctl_test_log_file-");

    run_in(test_dir.path(), &["status", "--no-query-remote"]);

    assert!(!test_dir.path().join("cmk-agent-ctl.log").exists());
}

/// CMK-41736 AC7
#[cfg(unix)]
#[test]
fn test_an_unwritable_log_file_only_warns() {
    let test_dir = common::setup_test_dir("cmk_agent_ctl_test_log_file-");
    fs::create_dir(test_dir.path().join("cmk-agent-ctl.log")).unwrap();

    let output = run_daemon_in(test_dir.path());

    assert!(String::from_utf8_lossy(&output.stderr).contains("Not logging to"));
}

fn build_status_command_with_log(
    test_dir: &tempfile::TempDir,
    with_log_file: bool,
) -> assert_cmd::Command {
    let mut cmd = assert_cmd::Command::new(common::controller_command_path());
    cmd.timeout(std::time::Duration::from_secs(5))
        .env("DEBUG_HOME_DIR", test_dir.path())
        .env("MK_LOGDIR", test_dir.path())
        .env(
            "CMK_AGENT_CTL_LOG_TO_FILE",
            if with_log_file { "1" } else { "0" },
        )
        .arg("-vv")
        .arg("status")
        .arg("--no-query-remote");
    cmd
}

#[cfg(windows)]
#[test]
fn test_log_to_file() {
    if agent::is_elevation_required() {
        println!("Test is skipped, must be in elevated mode");
        return;
    }

    let test_dir = common::setup_test_dir("cmk-agent-ctl-logging");
    let log_file = test_dir.path().join("cmk-agent-ctl_rCURRENT.log");

    build_status_command_with_log(&test_dir, false).assert();
    assert!(!log_file.exists());
    build_status_command_with_log(&test_dir, true).assert();
    assert!(fs::read_to_string(&log_file)
        .unwrap()
        .contains("Mode status"));
}

/// Acts as the HTTP proxy for one CONNECT request to receiver.invalid:8000 and
/// serves one HTTPS request with this certificate inside the tunnel.
fn serve_one_request_behind_proxy(cert_pem: &[u8], key_pem: &[u8]) -> u16 {
    let config = std::sync::Arc::new(
        rustls::ServerConfig::builder_with_provider(std::sync::Arc::new(
            rustls::crypto::ring::default_provider(),
        ))
        .with_safe_default_protocol_versions()
        .unwrap()
        .with_no_client_auth()
        .with_single_cert(
            vec![
                cmk_agent_ctl::certs::rustls_certificate(std::str::from_utf8(cert_pem).unwrap())
                    .unwrap(),
            ],
            cmk_agent_ctl::certs::rustls_private_key(std::str::from_utf8(key_pem).unwrap())
                .unwrap(),
        )
        .unwrap(),
    );
    let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
    let port = listener.local_addr().unwrap().port();
    std::thread::spawn(move || {
        use std::io::{Read, Write};
        let (mut stream, _) = listener.accept().unwrap();
        drop(listener);
        let mut request = Vec::new();
        let mut byte = [0; 1];
        while !request.ends_with(b"\r\n\r\n") {
            if stream.read(&mut byte).unwrap_or(0) == 0 {
                return;
            }
            request.push(byte[0]);
        }
        if !request.starts_with(b"CONNECT receiver.invalid:8000 ") {
            return;
        }
        stream
            .write_all(b"HTTP/1.1 200 Connection established\r\n\r\n")
            .unwrap();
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
fn test_the_certificate_fetch_takes_the_proxy() {
    if agent::is_elevation_required() {
        println!("Test is skipped, must be in elevated mode");
        return;
    }

    let test_dir = common::setup_test_dir("cmk_agent_ctl_test_fetch_via_proxy-");
    let certs = common::certs::X509Certs::new("Test CA", "receiver-behind-proxy", "unused");
    let proxy = format!(
        "http://127.0.0.1:{}",
        serve_one_request_behind_proxy(&certs.receiver_cert, &certs.receiver_private_key)
    );

    // Only the proxy knows receiver.invalid.
    let output = assert_cmd::Command::new(common::controller_command_path())
        .timeout(std::time::Duration::from_secs(60))
        .env("DEBUG_HOME_DIR", test_dir.path())
        .env("HTTPS_PROXY", &proxy)
        .env("https_proxy", &proxy)
        .env_remove("NO_PROXY")
        .env_remove("no_proxy")
        .args([
            "proxy-register",
            "--detect-proxy",
            "-i",
            "site",
            "-H",
            "host",
        ])
        .args(["-U", "user", "-s", "receiver.invalid:8000"])
        .write_stdin("n\n")
        .output()
        .unwrap();

    let stderr = String::from_utf8_lossy(&output.stderr);
    assert!(
        stderr.contains("Issued to:\n\treceiver-behind-proxy"),
        "{stderr}"
    );
}
