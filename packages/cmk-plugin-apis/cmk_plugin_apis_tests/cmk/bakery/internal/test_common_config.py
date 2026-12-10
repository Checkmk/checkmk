#!/usr/bin/env python3
# Copyright (C) 2024 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.


import os
import stat
from pathlib import Path

import pytest

from cmk.bakery.internal import (
    AgentConfig,
    DeploymentModeProvider,
    get_unix_agent_paths_keeper,
    is_agent_controller_deployed,
    LogicalPath,
    TargetPathsProvider,
    UnixSingleDirectoryKeeper,
)

# The three layout rules besides "Customize agent package": "Use classic file deployment",
# "Installation paths for agent files" and "Run agent as non-root user". Both tests of the
# precedence start from them, so that rule is the only difference between the two.
_THREE_LAYOUT_RULES: AgentConfig = {
    "agent_paths": {
        "bin": "/usr/bin",
        "config": "/etc/check_mk",
        "lib": "/usr/lib/check_mk_agent",
        "var": "/custom/var",
    },
    "agent_user": {"user": "legacyuser"},
    "classic_file_deployment": {},
}


@pytest.mark.parametrize("deployment_mode", ["auto", "systemd"])
def test_agent_controller_is_deployed_with_systemd(deployment_mode: str) -> None:
    assert is_agent_controller_deployed({"super_server": {"deployment_mode": deployment_mode}})


@pytest.mark.parametrize("deployment_mode", ["xinetd", "no_service"])
def test_agent_controller_is_not_deployed_without_systemd(deployment_mode: str) -> None:
    assert not is_agent_controller_deployed({"super_server": {"deployment_mode": deployment_mode}})


def test_agent_controller_is_not_deployed_when_disabled() -> None:
    assert not is_agent_controller_deployed(
        {
            "super_server": {"deployment_mode": "auto"},
            "agent_controller": {"agent_ctl_enabled": ("disabled", None)},
        }
    )


def test_get_unix_agent_paths_keeper_multi_directory() -> None:
    agconf = {
        "agent_paths": {
            "bin": "/bin",
            "config": "/config",
            "lib": "/lib",
            "var": "/var",
            "tmp": "/tmp",
        },
        "classic_file_deployment": {},
    }
    keeper = get_unix_agent_paths_keeper(agconf)
    # Should be UnixMultipleDirectoryKeeper
    assert keeper.get_target_path(LogicalPath.BIN) == Path("/bin")
    assert keeper.get_target_path(LogicalPath.CONFIG) == Path("/config")
    assert keeper.get_target_path(LogicalPath.LIB) == Path("/lib")
    assert keeper.get_target_path(LogicalPath.VAR) == Path("/var")


def test_get_unix_agent_paths_keeper_single_directory() -> None:
    agconf = {
        "agent_paths": {
            "bin": "/irrelevant/bin",
            "config": "/irrelevant/config",
            "lib": "/irrelevant/lib",
            "var": "/irrelevant/var",
            "tmp": "/irrelevant/tmp",
        },
        "customize_agent_package": {"directory": {"installation_directory": "/custom/agent"}},
    }
    keeper = get_unix_agent_paths_keeper(agconf)
    # Should be UnixSingleDirectoryKeeper
    bin_path = keeper.get_target_path(LogicalPath.BIN)
    assert str(bin_path).startswith("/custom/agent/default/")


def test_multi_directory_all_paths() -> None:
    """CMK-40617 AC3, AC6"""
    agconf = {
        "agent_paths": {
            "bin": "/opt/cmk/bin",
            "config": "/opt/cmk/config",
            "lib": "/opt/cmk/lib",
            "var": "/opt/cmk/var",
            "tmp": "/opt/cmk/tmp",
        },
        "classic_file_deployment": {},
    }
    provider = TargetPathsProvider(agconf)
    mapping = provider.get_target_path_mapping()
    assert mapping[LogicalPath.BIN] == Path("/opt/cmk/bin")
    assert mapping[LogicalPath.CONFIG] == Path("/opt/cmk/config")
    assert mapping[LogicalPath.LIB] == Path("/opt/cmk/lib")
    assert mapping[LogicalPath.VAR] == Path("/opt/cmk/var")
    assert provider.get_tmpdir() == "/opt/cmk/tmp"
    assert provider.get_installdir() is None


def test_single_directory_custom_install() -> None:
    """CMK-40617 AC3, AC4, AC6"""
    agconf = {
        "agent_paths": {
            "bin": "/irrelevant/bin",
            "config": "/irrelevant/config",
            "lib": "/irrelevant/lib",
            "var": "/irrelevant/var",
            "tmp": "/irrelevant/tmp",
        },
        "customize_agent_package": {"directory": {"installation_directory": "/custom/agent"}},
    }
    provider = TargetPathsProvider(agconf)
    assert provider.get_installdir() == Path("/custom/agent/default")
    mapping = provider.get_target_path_mapping()
    # Check that each LogicalPath maps to the expected path
    expected = {
        LogicalPath.BIN: Path("/custom/agent/default/package/bin"),
        LogicalPath.CONFIG: Path("/custom/agent/default/package/config"),
        LogicalPath.LIB: Path("/custom/agent/default/package"),
        LogicalPath.LOCAL: Path("/custom/agent/default/package/local"),
        LogicalPath.PLUGINS: Path("/custom/agent/default/package/plugins"),
        LogicalPath.AGENT: Path("/custom/agent/default/package/agent"),
        LogicalPath.HOME: Path("/custom/agent/default/package"),
        LogicalPath.VAR: Path("/custom/agent/default/runtime"),
        LogicalPath.ROOT: Path("/"),
        LogicalPath.ETC: Path("/etc"),
    }
    for logical_path, expected_path in expected.items():
        assert mapping[logical_path] == expected_path, (
            f"{logical_path}: {mapping[logical_path]} != {expected_path}"
        )


def test_classic_file_deployment_selects_the_agent_paths() -> None:
    """CMK-40617 AC1, AC3, AC4, AC6, TC-AU-097"""
    provider = TargetPathsProvider(
        {
            "agent_paths": {
                "bin": "/opt/cmk/bin",
                "config": "/opt/cmk/config",
                "lib": "/opt/cmk/lib",
                "var": "/opt/cmk/var",
            },
            "classic_file_deployment": {},
        }
    )

    assert provider.get_installdir() is None
    assert provider.get_target_path_mapping()[LogicalPath.BIN] == Path("/opt/cmk/bin")


def test_customize_agent_package_wins_over_classic_file_deployment() -> None:
    """CMK-40617 AC3, AC4, AC6, TC-AU-096"""
    provider = TargetPathsProvider(
        {
            "agent_paths": {
                "bin": "/irrelevant/bin",
                "config": "/irrelevant/config",
                "lib": "/irrelevant/lib",
                "var": "/irrelevant/var",
            },
            "classic_file_deployment": {},
            "customize_agent_package": {"directory": {"installation_directory": "/custom/agent"}},
        }
    )

    assert provider.get_installdir() == Path("/custom/agent/default")
    assert provider.get_target_path_mapping()[LogicalPath.BIN] == Path(
        "/custom/agent/default/package/bin"
    )


def test_without_rule_single_directory_layout_is_default() -> None:
    """CMK-40619 AC1"""
    provider = TargetPathsProvider(
        {
            # default_agent_config() sets these for every host, as the source of the migration.
            "agent_paths": {
                "bin": "/usr/bin",
                "config": "/etc/check_mk",
                "lib": "/usr/lib/check_mk_agent",
                "var": "/var/lib/check_mk_agent",
            },
        }
    )

    assert provider.get_installdir() == Path("/opt/checkmk/agent/default")
    mapping = provider.get_target_path_mapping()
    assert mapping[LogicalPath.BIN] == Path("/opt/checkmk/agent/default/package/bin")
    assert mapping[LogicalPath.CONFIG] == Path("/opt/checkmk/agent/default/package/config")
    assert mapping[LogicalPath.VAR] == Path("/opt/checkmk/agent/default/runtime")


def test_multi_directory_no_tmp() -> None:
    agconf = {
        "agent_paths": {
            "bin": "/bin",
            "config": "/config",
            "lib": "/lib",
            "var": "/var",
            # no tmp
        },
        "classic_file_deployment": {},
    }
    provider = TargetPathsProvider(agconf)
    assert provider.get_tmpdir() is None


def test_single_directory_custom_tmpdir() -> None:
    agconf = {
        "agent_paths": {
            "bin": "/bin",
            "config": "/config",
            "lib": "/lib",
            "var": "/var",
            "tmp": "/tmp",
        },
        "customize_agent_package": {
            "directory": {"installation_directory": "/foo/bar", "tmpdir": "/tmp/custom"}
        },
    }
    provider = TargetPathsProvider(agconf)
    assert provider.get_tmpdir() == "/tmp/custom"


def test_invalid_config_missing_agent_paths() -> None:
    agconf: AgentConfig = {"classic_file_deployment": {}}
    with pytest.raises(KeyError):
        TargetPathsProvider(agconf)


def test_deployment_mode_provider_legacy_agent_user() -> None:
    """CMK-40617 AC4, AC6"""
    agconf = {"agent_user": {"user": "legacyuser"}, "classic_file_deployment": {}}
    provider = DeploymentModeProvider(agconf)
    assert provider.get_agent_user() == "legacyuser"
    assert provider.get_agent_controller_user() == "cmk-agent"
    assert provider.get_agent_user_gid() is None
    assert provider.get_agent_controller_gid() is None


def test_without_rule_legacy_agent_user_no_longer_applies() -> None:
    """CMK-40619 AC1"""
    agconf = {"agent_user": {"user": "legacyuser"}}
    provider = DeploymentModeProvider(agconf)
    assert provider.get_agent_user() == "root"
    assert provider.get_agent_controller_user() == "cmk-agent"
    assert provider.get_agent_user_gid() is None
    assert provider.get_agent_controller_gid() is None


def test_single_directory_deployment_ignores_the_legacy_agent_user() -> None:
    """CMK-40617 AC4, AC6, TC-AU-096"""
    provider = DeploymentModeProvider(
        {
            "agent_user": {"user": "legacyuser"},
            "customize_agent_package": {
                "directory": {"installation_directory": "/opt/checkmk/agent"}
            },
        }
    )

    assert provider.get_agent_user() == "root"
    assert provider.get_agent_controller_user() == "cmk-agent"


def test_classic_file_deployment_applies_the_legacy_agent_user() -> None:
    """CMK-40617 AC4, AC6, TC-AU-097"""
    provider = DeploymentModeProvider(
        {"agent_user": {"user": "legacyuser"}, "classic_file_deployment": {}}
    )

    assert provider.get_agent_user() == "legacyuser"


def test_customize_agent_package_wins_over_classic_file_deployment_for_the_agent_user() -> None:
    """CMK-40617 AC4, AC6"""
    provider = DeploymentModeProvider(
        {
            "agent_user": {"user": "legacyuser"},
            "classic_file_deployment": {},
            "customize_agent_package": {
                "directory": {"installation_directory": "/opt/checkmk/agent"}
            },
        }
    )

    assert provider.get_agent_user() == "root"


def test_customize_agent_package_wins_over_all_other_layout_rules() -> None:
    """CMK-40617, CMK-35119, TC-AU-096: all four layout rules on one host"""
    agconf = {
        **_THREE_LAYOUT_RULES,
        "customize_agent_package": {"directory": {"installation_directory": "/custom/agent"}},
    }

    paths = TargetPathsProvider(agconf)
    deployment = DeploymentModeProvider(agconf)

    assert paths.get_installdir() == Path("/custom/agent/default")
    assert paths.get_target_path_mapping()[LogicalPath.VAR] == Path("/custom/agent/default/runtime")
    assert deployment.get_agent_user() == "root"
    assert deployment.get_agent_controller_user() == "cmk-agent"


def test_both_deprecated_rules_apply_to_classic_file_deployment() -> None:
    """CMK-40617, CMK-35119, TC-AU-097: the same rules without Customize agent package"""
    paths = TargetPathsProvider(_THREE_LAYOUT_RULES)
    deployment = DeploymentModeProvider(_THREE_LAYOUT_RULES)

    assert paths.get_installdir() is None
    assert paths.get_target_path_mapping()[LogicalPath.VAR] == Path("/custom/var")
    assert deployment.get_agent_user() == "legacyuser"
    assert deployment.get_agent_controller_user() == "cmk-agent"


def test_deployment_mode_provider_root_mode() -> None:
    agconf: AgentConfig = {}
    provider = DeploymentModeProvider(agconf)
    assert provider.get_agent_user() == "root"
    assert provider.get_agent_controller_user() == "cmk-agent"
    assert provider.get_agent_user_gid() is None
    assert provider.get_agent_controller_gid() is None


def test_deployment_mode_provider_root_mode_custom_gid() -> None:
    agconf = {
        "customize_agent_package": {
            "deployment_mode": {
                "mode": "root",
                "user_deployment": {"user": "cmk-agent", "gid": 5678, "creation_options": "auto"},
            },
            "directory": {"installation_directory": "dummy"},
        }
    }
    provider = DeploymentModeProvider(agconf)
    assert provider.get_agent_user() == "root"
    assert provider.get_agent_controller_user() == "cmk-agent"
    # Agent user runs as root, so the GID customization applies only to the controller user.
    assert provider.get_agent_user_gid() is None
    assert provider.get_agent_controller_gid() == 5678


def test_deployment_mode_provider_non_root_mode() -> None:
    agconf = {
        "customize_agent_package": {
            "deployment_mode": {
                "mode": "non_root",
                "user_deployment": {"user": "nonrootuser", "gid": 1234, "creation_options": "auto"},
            },
            "directory": {"installation_directory": "dummy"},
        }
    }
    provider = DeploymentModeProvider(agconf)
    assert provider.get_agent_user() == "nonrootuser"
    assert provider.get_agent_controller_user() == "nonrootuser"
    assert provider.get_agent_user_gid() == 1234
    assert provider.get_agent_controller_gid() == 1234


def test_unix_single_directory_keeper_make_package_structure(tmp_path: Path) -> None:
    # For whatever reason, the umask is set to 0o007 by default in all our unit tests.
    # We need 0o022 here to see the expected permissions in the created directories.
    # When executed in the agent bakery, the umask is explicitly set to 0o022.
    old_umask = os.umask(0o022)
    try:
        install_dir = "/foo/bar"
        package_name = "default"
        keeper = UnixSingleDirectoryKeeper(install_dir, package_name)
        keeper.make_package_structure(tmp_path)
        base = tmp_path / "foo" / "bar" / "default"

        def mode(path: Path) -> int:
            return stat.S_IMODE(path.stat().st_mode)

        # Accessible for others (0o755)
        assert mode(base / "package") == 0o755
        assert mode(base / "package" / "bin") == 0o755
        assert mode(base / "package" / "plugins") == 0o755
        # Traversable for others (0o751)
        assert mode(base / "package" / "config") == 0o751
        assert mode(base / "runtime") == 0o751
        assert mode(base / "runtime" / "job") == 0o751
        # Forbidden for others (0o750)
        assert mode(base / "package" / "agent") == 0o750
        assert mode(base / "package" / "local") == 0o750
        assert mode(base / "package" / "scripts") == 0o750
        assert mode(base / "runtime" / "log") == 0o750
        assert mode(base / "runtime" / "spool") == 0o750
        assert mode(base / "runtime" / "controller") == 0o750
        assert mode(base / "runtime" / "cache") == 0o750
        assert mode(base / "runtime" / "logwatch-batches") == 0o750
        assert mode(base / "runtime" / "persisted") == 0o750
        assert mode(base / "runtime" / "rtc_remotes") == 0o750
        assert mode(base / "runtime" / "tmp") == 0o750
    finally:
        os.umask(old_umask)
