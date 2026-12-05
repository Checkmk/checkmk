#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""The agent must report a broken credential chain, not crash on it.

The failing provider is injected the way a real deployment configures one: an AWS
config file pointing at a credential_process. No Checkmk code is patched.
"""

import json
import stat
from pathlib import Path

import pytest

from cmk.plugins.aws_v2.special_agent.agent_aws_v2 import agent_aws_main, parse_arguments

AGENT_ARGS = [
    "--hostname",
    "aws-host",
    "--piggyback-naming-convention",
    "ip_region_instance",
    "--region",
    "eu-central-1",
    "--service",
    "ec2",
]

# Keyless: the default profile of the AWS config file, which the tests point at a
# credential_process.
KEYLESS_ARGS = [*AGENT_ARGS, "--profile", "default"]


# Whatever a credential_process prints may hold secrets, so the agent must not repeat it.
PROCESS_OUTPUT = "token=hunter2"


def _use_aws_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, config: str) -> None:
    config_file = tmp_path / "aws_config"
    config_file.write_text(config)

    monkeypatch.delenv("AWS_PROFILE", raising=False)
    monkeypatch.delenv("AWS_ACCESS_KEY_ID", raising=False)
    monkeypatch.delenv("AWS_SECRET_ACCESS_KEY", raising=False)
    monkeypatch.setenv("AWS_CONFIG_FILE", str(config_file))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "does_not_exist"))
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")


@pytest.fixture(name="failing_credential_process")
def _failing_credential_process(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Point the boto3 credential chain at a provider that fails."""
    process = tmp_path / "credential_process.sh"
    process.write_text(f"#!/bin/sh\necho '{PROCESS_OUTPUT}' >&2\nexit 1\n")
    process.chmod(process.stat().st_mode | stat.S_IEXEC)

    _use_aws_config(tmp_path, monkeypatch, f"[default]\ncredential_process = {process}\n")


@pytest.mark.usefixtures("failing_credential_process")
def test_connection_test_reports_a_failing_credential_process(
    capsys: pytest.CaptureFixture[str],
) -> None:
    exit_code = agent_aws_main(parse_arguments([*KEYLESS_ARGS, "--connection-test"]))

    assert exit_code == 2
    reported = capsys.readouterr().err
    assert "Connection failed with:" in reported
    assert "credential_process" in reported


@pytest.mark.usefixtures("failing_credential_process")
def test_agent_does_not_report_what_a_failing_credential_process_printed(
    capsys: pytest.CaptureFixture[str],
) -> None:
    agent_aws_main(parse_arguments([*KEYLESS_ARGS, "--connection-test"]))
    agent_aws_main(parse_arguments(KEYLESS_ARGS))

    captured = capsys.readouterr()
    assert PROCESS_OUTPUT not in captured.out + captured.err


@pytest.mark.usefixtures("failing_credential_process")
def test_agent_run_reports_a_failing_credential_process_in_the_agent_info(
    capsys: pytest.CaptureFixture[str],
) -> None:
    exit_code = agent_aws_main(parse_arguments(KEYLESS_ARGS))

    assert (exit_code, _agent_info_status(capsys.readouterr().out)) == (0, "error")


def _credential_process_printing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, output: str
) -> None:
    process = tmp_path / "credential_process.sh"
    process.write_text(f"#!/bin/sh\ncat <<'END'\n{output}\nEND\n")
    process.chmod(process.stat().st_mode | stat.S_IEXEC)
    _use_aws_config(tmp_path, monkeypatch, f"[default]\ncredential_process = {process}\n")


MALFORMED_PROCESS_OUTPUTS = [
    pytest.param(PROCESS_OUTPUT, id="not JSON"),
    pytest.param("[]", id="not a JSON object"),
    pytest.param(
        json.dumps(
            {
                "Version": 1,
                "AccessKeyId": "AKIDEXAMPLE",
                "SecretAccessKey": "secret",
                "SessionToken": "token",
                "Expiration": "not a date",
            }
        ),
        id="bad expiration",
    ),
]


@pytest.mark.parametrize("output", MALFORMED_PROCESS_OUTPUTS)
def test_agent_run_reports_a_malformed_credential_process_output_in_the_agent_info(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    output: str,
) -> None:
    _credential_process_printing(tmp_path, monkeypatch, output)

    exit_code = agent_aws_main(parse_arguments(KEYLESS_ARGS))

    assert (exit_code, _agent_info_status(capsys.readouterr().out)) == (0, "error")


def test_agent_does_not_report_what_a_malformed_credential_process_printed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _credential_process_printing(tmp_path, monkeypatch, PROCESS_OUTPUT)

    agent_aws_main(parse_arguments([*KEYLESS_ARGS, "--connection-test"]))
    agent_aws_main(parse_arguments(KEYLESS_ARGS))

    captured = capsys.readouterr()
    assert PROCESS_OUTPUT not in captured.out + captured.err


def test_connection_test_reports_a_bad_region_as_a_bad_region(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # botocore's InvalidRegionError is also a ValueError, as is bad credential_process output.
    _credential_process_printing(
        tmp_path,
        monkeypatch,
        json.dumps({"Version": 1, "AccessKeyId": "AKIDEXAMPLE", "SecretAccessKey": "secret"}),
    )

    agent_aws_main(
        parse_arguments([*KEYLESS_ARGS, "--global-service-region", "eu-", "--connection-test"])
    )

    reported = capsys.readouterr().err
    assert "eu-" in reported
    assert "credential_process" not in reported


# A profile that does not exist. boto3 raises in the Session constructor.
MISSING_PROFILE_ARGS = [*AGENT_ARGS, "--profile", "doesnotexist"]


def test_connection_test_reports_a_missing_profile(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The session constructor can fail too, not only the client call."""
    exit_code = agent_aws_main(parse_arguments([*MISSING_PROFILE_ARGS, "--connection-test"]))

    assert exit_code == 2
    assert "Connection failed with:" in capsys.readouterr().err


def test_agent_run_reports_a_missing_profile_in_the_agent_info(
    capsys: pytest.CaptureFixture[str],
) -> None:
    exit_code = agent_aws_main(parse_arguments(MISSING_PROFILE_ARGS))

    assert (exit_code, _agent_info_status(capsys.readouterr().out)) == (0, "error")


@pytest.fixture(name="missing_credential_process")
def _missing_credential_process(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _use_aws_config(
        tmp_path,
        monkeypatch,
        f"[default]\ncredential_process = {tmp_path / 'aws_signing_helper'}\n",
    )


@pytest.mark.usefixtures("missing_credential_process")
def test_connection_test_reports_a_missing_credential_process(
    capsys: pytest.CaptureFixture[str],
) -> None:
    exit_code = agent_aws_main(parse_arguments([*KEYLESS_ARGS, "--connection-test"]))

    assert exit_code == 2
    assert "aws_signing_helper" in capsys.readouterr().err


@pytest.mark.usefixtures("missing_credential_process")
def test_agent_run_reports_a_missing_credential_process_in_the_agent_info(
    capsys: pytest.CaptureFixture[str],
) -> None:
    exit_code = agent_aws_main(parse_arguments(KEYLESS_ARGS))

    assert (exit_code, _agent_info_status(capsys.readouterr().out)) == (0, "error")


def test_connection_test_reports_a_missing_named_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _use_aws_config(tmp_path, monkeypatch, "[profile other]\nregion = eu-central-1\n")

    exit_code = agent_aws_main(
        parse_arguments([*KEYLESS_ARGS, "--profile", "checkmk", "--connection-test"])
    )

    assert exit_code == 2
    assert "checkmk" in capsys.readouterr().err


def test_native_login_does_not_use_the_aws_config_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ran = tmp_path / "ran"
    process = tmp_path / "credential_process.sh"
    process.write_text(f"#!/bin/sh\ntouch {ran}\nexit 1\n")
    process.chmod(process.stat().st_mode | stat.S_IEXEC)
    _use_aws_config(tmp_path, monkeypatch, f"[default]\ncredential_process = {process}\n")

    agent_aws_main(parse_arguments([*AGENT_ARGS, "--auth-native", "workload", "--connection-test"]))

    assert not ran.exists()


PROXY_ARGS = ["--proxy", "http://proxy.example.com:3128"]


def _variable_seen_by_credential_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, args: list[str], variable: str
) -> str:
    """Run the connection test with a credential_process that records an environment variable."""
    seen = tmp_path / "seen"
    process = tmp_path / "credential_process.sh"
    process.write_text(f'#!/bin/sh\nprintf %s "${variable}" > {seen}\nexit 1\n')
    process.chmod(process.stat().st_mode | stat.S_IEXEC)
    _use_aws_config(tmp_path, monkeypatch, f"[default]\ncredential_process = {process}\n")
    # The agent sets these in its own environment. This restores them after the test.
    for name in ("HTTPS_PROXY", "NO_PROXY", "no_proxy"):
        monkeypatch.setenv(name, "")

    agent_aws_main(parse_arguments([*KEYLESS_ARGS, *args, "--connection-test"]))

    return seen.read_text()


def test_credential_process_gets_the_proxy_if_asked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert (
        _variable_seen_by_credential_process(
            tmp_path,
            monkeypatch,
            [*PROXY_ARGS, "--proxy-credential-process"],
            "HTTPS_PROXY",
        )
        == "http://proxy.example.com:3128"
    )


def test_credential_process_gets_no_proxy_by_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert (
        _variable_seen_by_credential_process(tmp_path, monkeypatch, PROXY_ARGS, "HTTPS_PROXY") == ""
    )


def test_credential_process_bypasses_the_environment_proxy_without_a_proxy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    args = ["--proxy", "NO_PROXY", "--proxy-credential-process"]

    assert _variable_seen_by_credential_process(tmp_path, monkeypatch, args, "NO_PROXY") == "*"


def _agent_info_status(output: str) -> object:
    lines = output.splitlines()
    return json.loads(lines[lines.index("<<<aws_v2_agent_info:sep(0)>>>") + 1])["status"]
