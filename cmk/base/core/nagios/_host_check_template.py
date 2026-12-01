#!/usr/bin/env python3
# Copyright (C) 2024 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# ATTENTION. Template file from which config builds host check.
# ATTENTION. Relative imports are strictly _forbidden_.

import sys
from contextlib import suppress

import cmk.utils.log
import cmk.utils.password_store
from cmk.base import config
from cmk.base.app import make_app
from cmk.base.checking import run_checking
from cmk.base.core.active_config_layout import RELATIVE_PATH_SECRETS, RELATIVE_PATH_TRUSTED_CAS
from cmk.base.core.nagios import HostCheckConfig
from cmk.ccc.config_path import detect_latest_config_path
from cmk.ccc.hostaddress import HostAddress, HostName
from cmk.checkengine.checker_helper_config import load_packed_config
from cmk.checkengine.fetcher_utils.secrets import StoredSecrets
from cmk.checkengine.filecache import FileCacheOptions
from cmk.checkengine.parser import NO_SELECTION
from cmk.checkengine.plugin_backend import (
    load_selected_plugins,
)
from cmk.checkengine.plugins import CheckPluginName, ServiceID
from cmk.discover_plugins import PluginLocation
from cmk.server_side_calls_backend import load_secrets_file
from cmk.utils.everythingtype import EVERYTHING
from cmk.utils.paths import omd_root

# This will be replaced by the config generation, when the template is instantiated.
CONFIG = HostCheckConfig(
    delay_precompile=False,
    src="",
    dst="",
    verify_site_python=False,
    locations=[PluginLocation("dummy.callsite.of.plugin.location", "dummy_name")],
    disabled_service_ids=[ServiceID(CheckPluginName("dummy_plugin"), None)],
    ipaddresses={HostName("somehost"): HostAddress("::")},
    ipv6addresses={},
    hostname=HostName("somehost"),
)


def _self_compile(src: str, dst: str) -> None:
    """replace symlink with precompiled python-code, if we are run for the first time"""
    import os  # ruff: ignore[import-outside-top-level]

    if not os.path.islink(dst):
        return

    import py_compile  # ruff: ignore[import-outside-top-level]

    os.remove(dst)
    py_compile.compile(src, dst, dst, True)
    os.chmod(dst, 0o700)


def _simple_arg_parsing(executable: str, *opts: str) -> tuple[int, bool]:
    """Very basic argument parsing

    It seems this is all we needed in the last decade.

    >>> _simple_arg_parsing("/foo", "-vv", "-v", "-d")
    (3, True)
    """
    if not set(opts).issubset({"-v", "-vv", "-d"}):
        sys.stderr.write(f"usage: {executable} [-v | -vv] [-d]")
        raise SystemExit(3)

    j_opts = "".join(opts)
    return j_opts.count("v"), "d" in j_opts


def main() -> int:
    loglevel, debug = _simple_arg_parsing(*sys.argv)

    if CONFIG.verify_site_python and not sys.executable.startswith("/omd"):
        sys.stdout.write("ERROR: Only executable with sites python\\n")
        return 2

    if CONFIG.delay_precompile:
        _self_compile(CONFIG.src, CONFIG.dst)

    cmk.utils.log.setup_console_logging()

    cmk.utils.log.logger.setLevel(cmk.utils.log.verbosity_to_log_level(loglevel))

    try:
        # It's safe to resolve the latest link here, as the nagios core will not remove
        # serials while running checks.
        active_config_path = detect_latest_config_path(omd_root)

        plugins = load_selected_plugins(CONFIG.locations, validate=debug)

        app = make_app(omd_root)
        raw_config = {
            **load_packed_config(active_config_path),
            # The precompiled host check resolves the addresses dynamically at
            # config-generation time (potentially via DNS) and ships them in the
            # template. CONFIG.ip{,v6}addresses is populated not only with the
            # values that would be loaded here anyway, but additionally with some
            # looked up addresses.
            "ipaddresses": CONFIG.ipaddresses,
            "ipv6addresses": CONFIG.ipv6addresses,
        }
        loading_result = config.perform_post_config_loading_actions(
            raw_config,
            # Passing these files here is the result of a refactoring.
            # I think we should be passing the paths corresponding to
            # the latest _active_ config, though.
            autochecks_dir=cmk.utils.paths.autochecks_dir,
            discovered_host_labels_dir=cmk.utils.paths.discovered_host_labels_dir,
            builtin_host_labels_file=cmk.utils.paths.builtin_host_labels_file,
            excluded_service_ids=frozenset(CONFIG.disabled_service_ids),
            debug=debug,
        )

        secrets = load_secrets_file(
            cmk.utils.password_store.active_secrets_path_site(
                RELATIVE_PATH_SECRETS, active_config_path
            )
        )

        return run_checking(
            app,
            loading_result.loaded_config,
            loading_result.config_cache.ruleset_matcher,
            loading_result.config_cache.label_manager,
            plugins,
            loading_result.config_cache,
            loading_result.hosts_config,
            loading_result.host_tags,
            # NOTE: At the time of writing we do respect the "monitoring_core" setting even in
            # the raw edition (which will fail if it is set to "cmc").
            # But here we are run by the Nagios core, so we can safely hardcode it.
            "nagios",
            config.ServiceDependsOn(
                tag_list=loading_result.host_tags.tag_list,
                service_dependencies=loading_result.loaded_config.service_dependencies,
                debug=debug,
            ),
            [CONFIG.hostname],
            file_cache_options=FileCacheOptions(),
            snmp_backend=None,
            usewalk=False,
            selected_sections=NO_SELECTION,
            run_plugin_names=EVERYTHING,
            dry_run=False,
            show_perfdata=False,
            secrets_config_relay=StoredSecrets(
                path=cmk.utils.password_store.active_secrets_path_relay(), secrets=secrets
            ),
            secrets_config_site=StoredSecrets(
                path=cmk.utils.password_store.active_secrets_path_site(
                    RELATIVE_PATH_SECRETS, active_config_path
                ),
                secrets=secrets,
            ),
            trusted_ca_file=(active_config_path / RELATIVE_PATH_TRUSTED_CAS),
            fake_dns=None,
            debug=debug,
        )
    except KeyboardInterrupt:
        with suppress(IOError):
            sys.stderr.write("<Interrupted>\n")
            sys.stderr.flush()
        return 1
    except Exception as e:
        import traceback  # ruff: ignore[import-outside-top-level]

        sys.stdout.write(
            # status output message
            f"UNKNOWN - Exception in precompiled check: {e} (details in long output)\n"
            # generate traceback for long output
            f"Traceback: {traceback.format_exc()}\n"
        )
        return 3


if __name__ == "__main__":
    sys.exit(main())
