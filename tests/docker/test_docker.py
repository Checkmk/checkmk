#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.


import contextlib  # noqa: I001, RUF100 # needed for docker vs. tests/docker confusion
import logging
import os
import subprocess
from http import HTTPStatus
from pathlib import Path
from random import randint, sample

import pytest
import requests
from pytest import LogCaptureFixture

import docker
from tests.testlib.common.version import (
    CMKEdition,
    CMKPackageInfo,
    edition_from_env,
    get_min_version,
    version_from_env,
)
from tests.testlib.system.docker import (
    build_checkmk,
    build_path,
    CheckmkApp,
    package_name,
    prepare_package,
)

# Apply the skipif marker to all tests in this file for SaaS edition
pytestmark = [
    pytest.mark.skipif(
        edition_from_env().is_cloud_edition(),
        reason="Checkmk Cloud has its own docker entrypoint which is covered in SaaS tests",
    )
]

logger = logging.getLogger()


def test_start_simple(checkmk: CheckmkApp) -> None:
    cmds = [p[-1] for p in checkmk.container.top()["Processes"]]
    assert "cron -f" in cmds

    # Check postfix / syslog not running by default
    assert "syslogd" not in cmds
    assert "/usr/lib/postfix/sbin/master" not in cmds

    # Check omd standard config
    exit_code, output_bytes = checkmk.container.exec_run(["omd", "config", "show"], user="cmk")
    assert isinstance(output_bytes, bytes)  # stream/socket/demux not used above
    output = output_bytes.decode("utf-8")
    assert "TMPFS: off" in output
    assert "APACHE_TCP_ADDR: 0.0.0.0" in output
    assert "APACHE_TCP_PORT: 5000" in output
    assert "MKEVENTD: on" in output

    if edition_from_env().is_community_edition():
        assert "CORE: nagios" in output
    else:
        assert "CORE: cmc" in output

    # check sites uid/gid
    _, output_bytes = checkmk.container.exec_run(["id", "-u", "cmk"])
    assert isinstance(output_bytes, bytes)  # stream/socket/demux not used above
    assert output_bytes.decode("utf-8").rstrip() == "1000"

    _, output_bytes = checkmk.container.exec_run(["id", "-g", "cmk"])
    assert isinstance(output_bytes, bytes)  # stream/socket/demux not used above
    assert output_bytes.decode("utf-8").rstrip() == "1000"

    assert exit_code == 0


def test_needed_packages(checkmk: CheckmkApp) -> None:
    """Ensure that important tools can be executed in the container"""
    assert checkmk.container.exec_run(["logrotate", "--version"])[0] == 0


def test_start_cmkadmin_password(client: docker.DockerClient) -> None:
    htpasswd = "/omd/sites/cmk/etc/htpasswd"
    cmk_admin = "cmkadmin"
    cmk_password = "blabla"
    with CheckmkApp(client, password=cmk_password) as cmk:
        assert (
            cmk.container.exec_run(["htpasswd", "-vb", htpasswd, cmk_admin, cmk_password])[0] == 0
        )
        assert (
            cmk.container.exec_run(["htpasswd", "-vb", htpasswd, cmk_admin, f"!{cmk_password}"])[0]
            == 3
        )


def test_start_custom_site_id(client: docker.DockerClient) -> None:
    with CheckmkApp(client, site_id="xyz") as cmk:
        assert cmk.container.exec_run(["omd", "status"], user="xyz")[0] == 0


def test_start_enable_livestatus(client: docker.DockerClient) -> None:
    with CheckmkApp(
        client,
        environment={"CMK_LIVESTATUS_TCP": "on"},
    ) as cmk:
        exit_code, output_bytes = cmk.container.exec_run(
            ["omd", "config", "show", "LIVESTATUS_TCP"], user="cmk"
        )
        assert exit_code == 0
        assert isinstance(output_bytes, bytes)  # stream/socket/demux not used above
        assert output_bytes.decode("utf-8") == "on\n"


def test_start_execute_custom_command(checkmk: CheckmkApp) -> None:
    exit_code, output_bytes = checkmk.container.exec_run(["echo", "1"], user="cmk")
    assert exit_code == 0
    assert isinstance(output_bytes, bytes)  # stream/socket/demux not used above
    assert output_bytes.decode("utf-8") == "1\n"


def test_start_with_custom_command(client: docker.DockerClient) -> None:
    image = build_checkmk(client, CMKPackageInfo(version_from_env(), edition_from_env()))
    output = client.containers.run(
        image=image, detach=False, command=["bash", "-c", "echo 1"]
    ).decode("utf-8")

    assert "Created new site" in output
    assert output.endswith("1\n")


def test_start_setting_custom_timezone(client: docker.DockerClient) -> None:
    with CheckmkApp(
        client,
        environment={"TZ": "nonvalidatedvalue"},
    ) as cmk:
        config_file = "/omd/sites/cmk/etc/environment"
        exit_code, output_bytes = cmk.container.exec_run(
            ["grep", "^TZ=", config_file],
            user="cmk",
        )
        assert exit_code == 0, f"Did not find timezone setting in {config_file}"
        assert isinstance(output_bytes, bytes)  # stream/socket/demux not used above
        assert output_bytes.decode("utf-8") == 'TZ="nonvalidatedvalue"\n'


def _site_environment_lines(cmk: CheckmkApp) -> list[str]:
    exit_code, output_bytes = cmk.container.exec_run(
        ["cat", f"/omd/sites/{cmk.site_id}/etc/environment"], user=cmk.site_id
    )
    if exit_code != 0:
        raise AssertionError(f"Could not read etc/environment of the site: {output_bytes!r}")
    assert isinstance(output_bytes, bytes)  # stream/socket/demux not used above
    return output_bytes.decode("utf-8").splitlines()


def test_start_writes_only_aws_credential_chain_to_site_environment(
    client: docker.DockerClient,
) -> None:
    with CheckmkApp(
        client,
        environment={
            "AWS_CONTAINER_CREDENTIALS_FULL_URI": "http://[fd00:ec2::23]/v1/credentials",
            "AWS_ROLE_ARN": "arn:aws:iam::123456789012:role/checkmk",
            "AWS_ROLE_SESSION_NAME": "with=equals",
            "AWS_SECRET_ACCESS_KEY": "not-for-the-site",
        },
    ) as cmk:
        lines = _site_environment_lines(cmk)

    assert 'AWS_CONTAINER_CREDENTIALS_FULL_URI="http://[fd00:ec2::23]/v1/credentials"' in lines
    assert 'AWS_ROLE_ARN="arn:aws:iam::123456789012:role/checkmk"' in lines
    assert 'AWS_ROLE_SESSION_NAME="with=equals"' in lines
    assert not any("AWS_SECRET_ACCESS_KEY" in line for line in lines)


def test_start_skips_aws_credential_chain_value_the_site_cannot_read(
    client: docker.DockerClient,
) -> None:
    with CheckmkApp(
        client,
        environment={"AWS_ROLE_SESSION_NAME": 'with"quote'},
    ) as cmk:
        lines = _site_environment_lines(cmk)
        logs = cmk.logs

    assert not any(line.startswith("AWS_ROLE_SESSION_NAME=") for line in lines)
    assert "WARNING: Not passing AWS_ROLE_SESSION_NAME to the site" in logs


def test_restart_drops_aws_credential_chain_but_keeps_other_lines(
    client: docker.DockerClient,
) -> None:
    container_name = f"checkmk-aws-credential-chain_{randint(10000000, 99999999)}"
    container_volumes = [f"{container_name}:/omd/sites"]
    with CheckmkApp(
        client,
        name=container_name,
        environment={
            "AWS_ROLE_ARN": "arn:aws:iam::123456789012:role/checkmk",
            "TZ": "Europe/Berlin",
        },
        volumes=container_volumes,
    ) as cmk_first:
        if 'AWS_ROLE_ARN="arn:aws:iam::123456789012:role/checkmk"' not in (
            _site_environment_lines(cmk_first)
        ):
            raise AssertionError("The first start did not write AWS_ROLE_ARN")
        cmk_first.container.stop()
        cmk_first.container.rename(f"{container_name}-old")

        with CheckmkApp(
            client,
            is_update=True,  # The site exists already, it is not created again
            name=container_name,
            volumes=container_volumes,
        ) as cmk_second:
            lines = _site_environment_lines(cmk_second)

    assert not any(line.startswith("AWS_ROLE_ARN=") for line in lines)
    assert 'TZ="Europe/Berlin"' in lines


# Test that the local deb package is used by making the build fail because of an empty file
def test_build_using_local_deb(
    client: docker.DockerClient,
    caplog: LogCaptureFixture,
) -> None:
    pkg_info = CMKPackageInfo(version_from_env(), edition_from_env())
    pkg_name = package_name(pkg_info)
    pkg_path = Path(build_path, pkg_name)
    pkg_path_sav = Path(build_path, f"{pkg_name}.sav")
    try:
        os.rename(pkg_path, pkg_path_sav)
        pkg_path.write_bytes(b"")
        with pytest.raises(subprocess.CalledProcessError) as excinfo:
            caplog.set_level(logging.CRITICAL)  # avoid error messages in the log
            build_checkmk(client, pkg_info, prepare_pkg=False)
        assert "gpg: verify signatures failed" in excinfo.value.stderr
        os.unlink(pkg_path)
        prepare_package(pkg_info)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(pkg_path)
        os.rename(pkg_path_sav, pkg_path)


# Test that the local GPG file is used by making the build fail because of an empty file
def test_build_using_local_gpg_pubkey(
    client: docker.DockerClient,
    caplog: LogCaptureFixture,
) -> None:
    key_name = "Check_MK-pubkey.gpg"
    key_path = Path(build_path, key_name)
    key_path_sav = Path(build_path, f"{key_name}.sav")
    try:
        os.rename(key_path, key_path_sav)
        key_path.write_text("")
        with pytest.raises(subprocess.CalledProcessError) as excinfo:
            caplog.set_level(logging.CRITICAL)  # avoid error messages in the log
            build_checkmk(client, CMKPackageInfo(version_from_env(), edition_from_env()))
        assert "gpg: no valid OpenPGP data found" in excinfo.value.stderr
    finally:
        os.unlink(key_path)
        os.rename(key_path_sav, key_path)


def test_start_enable_mail(client: docker.DockerClient) -> None:
    with CheckmkApp(
        client,
        environment={"MAIL_RELAY_HOST": "mailrelay.mydomain.com"},
        hostname="myhost.mydomain.com",
    ) as cmk:
        cmds = [p[-1] for p in cmk.container.top()["Processes"]]

        assert "syslogd" in cmds
        # Might have a param like `-w`
        assert "/usr/lib/postfix/sbin/master" in " ".join(cmds)

        assert cmk.container.exec_run(["which", "mail"], user="cmk")[0] == 0

        _, output = cmk.container.exec_run(["postconf", "myorigin"])
        assert isinstance(output, bytes)  # stream/socket/demux not used above
        assert output.decode("utf-8").rstrip() == "myorigin = myhost.mydomain.com"

        _, output = cmk.container.exec_run(["postconf", "relayhost"])
        assert isinstance(output, bytes)  # stream/socket/demux not used above
        assert output.decode("utf-8").rstrip() == "relayhost = mailrelay.mydomain.com"


def test_http_access_base_redirects_work(checkmk: CheckmkApp) -> None:
    for url, expectedLocation in {
        checkmk.url: f"{checkmk.url}/cmk/",
        f"{checkmk.url}/cmk": f"{checkmk.url}/cmk/check_mk/",
    }.items():
        for checkUrl in (f"{url}", f"{url}/"):
            response = requests.get(
                checkUrl,
                allow_redirects=False,
                timeout=10,
            )
            assert response.headers["Location"] == expectedLocation


# Would like to test this from the outside of the container, but this is not possible
# because most of our systems already have something listening on port 80
def test_redirects_work_with_standard_port(checkmk: CheckmkApp) -> None:
    # Use no explicit port
    _, output = checkmk.container.exec_run(
        [
            "curl",
            "-D",
            "-",
            "-s",
            "--connect-to",
            "127.0.0.1:80:127.0.0.1:5000",
            "http://127.0.0.1",
        ],
    )
    assert isinstance(output, bytes)  # stream/socket/demux not used above
    assert "Location: http://127.0.0.1/cmk/\r\n" in output.decode("utf-8")

    # Use explicit standard port
    _, output = checkmk.container.exec_run(
        [
            "curl",
            "-D",
            "-",
            "-s",
            "--connect-to",
            "127.0.0.1:80:127.0.0.1:5000",
            "http://127.0.0.1:80",
        ],
    )
    assert isinstance(output, bytes)  # stream/socket/demux not used above
    assert "Location: http://127.0.0.1/cmk/\r\n" in output.decode("utf-8")

    # Use explicit host header with standard port
    _, output = checkmk.container.exec_run(
        [
            "curl",
            "-D",
            "-",
            "-s",
            "-H",
            "Host: 127.0.0.1:80",
            "--connect-to",
            "127.0.0.1:80:127.0.0.1:5000",
            "http://127.0.0.1",
        ],
    )
    assert isinstance(output, bytes)  # stream/socket/demux not used above
    assert "Location: http://127.0.0.1/cmk/\r\n" in output.decode("utf-8")


def test_redirects_work_with_custom_port(client: docker.DockerClient) -> None:
    # Use some random address and port to be able to bind to.
    # NOTE: In case we still run into conflicts, checking for
    # available ports may be required.
    # Under a rootless daemon, a host-network container (such as the one this
    # test runs in) shares the daemon's network namespace, where published ports
    # listen on 127.0.0.1 only, whatever address they are published on.
    if "name=rootless" in client.info().get("SecurityOptions", []):
        rand_ip = "127.0.0.1"
    else:
        rand_ip = ".".join(str(_) for _ in [127, 3] + sample(range(1, 255), 2))
    rand_port = randint(1024, 65535)
    address = (rand_ip, rand_port)
    address_txt = ":".join(map(str, address))

    with CheckmkApp(
        client,
        ports={"5000/tcp": address},
    ):
        # Use explicit port
        response = requests.get("http://%s" % address_txt, allow_redirects=False, timeout=10)
        assert response.status_code == HTTPStatus.FOUND
        assert response.headers["Location"] == "http://%s/cmk/" % address_txt

        # Use explicit port and host header with port
        response = requests.get(
            "http://%s" % address_txt,
            allow_redirects=False,
            headers={
                "Host": address_txt,
            },
            timeout=10,
        )
        assert response.status_code == HTTPStatus.FOUND
        assert response.headers["Location"] == "http://%s/cmk/" % address_txt

        # Use explicit port and host header without port
        response = requests.get(
            "http://%s" % address_txt,
            allow_redirects=False,
            headers={
                "Host": address[0],
            },
            timeout=10,
        )
        assert response.status_code == HTTPStatus.FOUND
        assert response.headers["Location"] == "http://%s/cmk/" % address[0]


def test_http_access_login_screen(checkmk: CheckmkApp) -> None:
    response = requests.get(
        f"{checkmk.url}/cmk/check_mk/login.py?_origtarget=index.py",
        allow_redirects=False,
        timeout=10,
    )

    assert response.status_code == HTTPStatus.OK, "Invalid HTTP status code!"
    assert "<cmk-login-page" in response.text, "Login form not found!"


def test_container_agent(checkmk: CheckmkApp) -> None:
    # Is the agent installed and executable?
    _, output = checkmk.container.exec_run(["check_mk_agent"])
    assert isinstance(output, bytes)  # stream/socket/demux not used above
    assert output.decode("utf-8").startswith("<<<check_mk>>>\n")

    # Check whether the agent port is opened
    _, output = checkmk.container.exec_run(["netstat", "-tln"])
    assert isinstance(output, bytes)  # stream/socket/demux not used above
    assert ":::6556" in output.decode("utf-8")


def test_update(client: docker.DockerClient) -> None:
    min_version = get_min_version()
    base_package = CMKPackageInfo(min_version, CMKEdition(CMKEdition.COMMUNITY))
    update_package = CMKPackageInfo(version_from_env(), edition_from_env())
    container_name = f"checkmk-{update_package.version.branch}_{randint(10000000, 99999999)}"

    update_compatibility = base_package.version.is_update_compatible(update_package.version)
    assert update_compatibility.is_compatible, (
        f"Version '{base_package.version.version}' & '{update_package.version.version}' are incompatible,"
        f"reason: {update_compatibility}"
    )

    # 1. create container with old version and add a file to mark the pre-update state
    container_volumes = [f"{container_name}:/omd/sites"]
    with CheckmkApp(
        client, package_info=base_package, name=container_name, volumes=container_volumes
    ) as cmk_orig:
        assert (
            cmk_orig.container.exec_run(
                ["touch", "pre-update-marker"], user="cmk", workdir="/omd/sites/cmk"
            )[0]
            == 0
        )

        # 2. stop the container
        cmk_orig.container.stop()

        # 3. rename old container
        cmk_orig.container.rename("%s-old" % container_name)

        # 4. create new container
        with CheckmkApp(
            client,
            package_info=update_package,
            is_update=True,
            name=container_name,
            volumes=container_volumes,
        ) as cmk_new:
            # 5. verify result
            _, output = cmk_new.container.exec_run(["omd", "version"], user="cmk")
            assert isinstance(output, bytes)  # stream/socket/demux not used above
            assert output.decode("utf-8").endswith("%s\n" % update_package.omd_version())
            assert (
                cmk_new.container.exec_run(
                    ["test", "-f", "pre-update-marker"], user="cmk", workdir="/omd/sites/cmk"
                )[0]
                == 0
            )


if __name__ == "__main__":
    # Please keep these lines - they make TDD easy and have no effect on normal test runs.
    # Just run this file from your IDE and dive into the code.
    import doctest

    assert not doctest.testmod().failed
    pytest.main(["-vvsx", __file__])
