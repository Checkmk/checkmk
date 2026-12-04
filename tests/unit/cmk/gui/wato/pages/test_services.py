#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import os
import shutil
from collections.abc import Generator, Mapping, Sequence
from functools import partial

import pytest

from cmk.ccc.hostaddress import HostName
from cmk.checkengine.discovery import CheckPreviewEntry
from cmk.gui.background_job import JobStatusStates
from cmk.gui.form_specs.unstable.legacy_converter import (
    TransformDataForLegacyFormatOrRecomposeFunction,
)
from cmk.gui.http import request
from cmk.gui.utils.rule_specs.legacy_converter import convert_to_legacy_valuespec
from cmk.gui.wato.pages.services import DiscoveryPageRenderer, ModeAjaxServiceDiscovery
from cmk.gui.watolib.hosts_and_folders import Folder, folder_tree, Host
from cmk.gui.watolib.rulespec_groups import RulespecGroupCheckParametersApplications
from cmk.gui.watolib.rulespecs import (
    CheckParameterRulespecWithoutItem,
    FormSpecDefinition,
    Rulespec,
)
from cmk.gui.watolib.services import (
    DiscoveryAction,
    DiscoveryOptions,
    DiscoveryResult,
    DiscoveryState,
)
from cmk.rulesets.v1 import Title
from cmk.rulesets.v1.form_specs import DictElement, Dictionary, Integer
from cmk.utils.rulesets.definition import RuleGroup


def _changed_entry() -> CheckPreviewEntry:
    return CheckPreviewEntry(
        check_source=DiscoveryState.CHANGED,
        check_plugin_name="cpu_loads",
        ruleset_name="cpu_load",
        discovery_ruleset_name=None,
        item=None,
        old_discovered_parameters={},
        new_discovered_parameters={},
        effective_parameters={},
        description="CPU load",
        state=0,
        output="",
        metrics=[],
        old_labels={},
        new_labels={},
        found_on_nodes=[],
    )


def _discovery_options() -> DiscoveryOptions:
    return DiscoveryOptions(
        action=DiscoveryAction.NONE,
        show_checkboxes=False,
        show_parameters=False,
        show_discovered_labels=False,
        show_plugin_names=False,
        ignore_errors=True,
    )


@pytest.mark.usefixtures("request_context", "with_admin_login")
class TestDiscoveryPageRendererFolder:
    """The service discovery action menu must preserve the host's folder (CMK-35216).

    Hosts living in a subfolder used to trigger "The given host does not exist." when
    clicking any action menu entry, because the AJAX popup did not carry the folder.
    """

    @pytest.fixture
    def sub_host(self) -> Generator[Host]:
        root_folder = folder_tree().root_folder()
        sub = root_folder.create_subfolder(
            name="sub",
            title="",
            attributes={},
            pprint_value=False,
            use_git=False,
        )
        sub.create_hosts(
            [(HostName("sub_host"), {}, None)],
            pprint_value=False,
            use_git=False,
        )
        yield sub.load_host(HostName("sub_host"))
        self._cleanup_fs(root_folder)

    def _cleanup_fs(self, root_folder: Folder) -> None:
        shutil.rmtree(root_folder.filesystem_path(), ignore_errors=True)
        os.makedirs(root_folder.filesystem_path())

    def test_action_menu_url_vars_carry_the_hosts_folder(self, sub_host: Host) -> None:
        renderer = DiscoveryPageRenderer(host=sub_host, options=_discovery_options(), rulespecs={})

        url_vars = renderer._action_menu_url_vars("checkbox_name", _changed_entry())

        assert ("folder", "sub") in url_vars
        assert ("hostname", "sub_host") in url_vars

    def test_link_builders_point_to_the_hosts_folder(self, sub_host: Host) -> None:
        request.set_var("folder", "sub")
        request.set_var("host", "sub_host")

        rulesets_link = DiscoveryPageRenderer.rulesets_button_link("CPU load", "sub_host")
        assert "folder=sub" in rulesets_link
        assert "mode=object_parameters" in rulesets_link

        check_params_link = DiscoveryPageRenderer.check_parameters_button_link(
            _changed_entry(), "sub_host"
        )
        assert check_params_link is not None
        assert "folder=sub" in check_params_link


_RULESET_NAME = "some_check_group"


def _rulespec_without_valuespec() -> Rulespec:
    form_spec = TransformDataForLegacyFormatOrRecomposeFunction(
        wrapped_form_spec=Dictionary(
            elements={"levels": DictElement(parameter_form=Integer(title=Title("Levels")))}
        ),
        from_disk=lambda value: value,
        to_disk=lambda value: value,
    )
    return CheckParameterRulespecWithoutItem(
        check_group_name=_RULESET_NAME,
        group=RulespecGroupCheckParametersApplications,
        parameter_valuespec=partial(convert_to_legacy_valuespec, form_spec, lambda s: s),
        create_manual_check=False,
        form_spec_definition=FormSpecDefinition(lambda: form_spec, None),
    )


def _entry(effective_parameters: Mapping[str, object]) -> CheckPreviewEntry:
    return CheckPreviewEntry(
        check_source=DiscoveryState.UNDECIDED,
        check_plugin_name="some_plugin",
        ruleset_name=_RULESET_NAME,
        discovery_ruleset_name=None,
        item=None,
        old_discovered_parameters={},
        new_discovered_parameters={},
        effective_parameters=effective_parameters,
        description="Some service",
        state=0,
        output="",
        metrics=[],
        old_labels={},
        new_labels={},
        found_on_nodes=[],
    )


def _discovery_result(entry: CheckPreviewEntry) -> DiscoveryResult:
    return DiscoveryResult(
        job_status={"is_active": False},
        check_table_created=0,
        check_table=[entry],
        nodes_check_table={},
        host_labels={},
        new_labels={},
        vanished_labels={},
        changed_labels={},
        labels_by_host={},
        sources={},
        config_warnings=[],
    )


@pytest.mark.usefixtures("request_context", "with_admin_login", "patch_theme")
class TestDiscoveryPageRendererCheckParameters:
    @pytest.fixture
    def host(self) -> Generator[Host]:
        root_folder = folder_tree().root_folder()
        root_folder.create_hosts(
            [(HostName("host"), {}, None)],
            pprint_value=False,
            use_git=False,
        )
        yield root_folder.load_host(HostName("host"))
        shutil.rmtree(root_folder.filesystem_path(), ignore_errors=True)
        os.makedirs(root_folder.filesystem_path())

    def _render(self, host: Host, effective_parameters: Mapping[str, object]) -> str:
        renderer = DiscoveryPageRenderer(
            host=host,
            options=_discovery_options()._replace(show_parameters=True),
            rulespecs={
                RuleGroup.CheckgroupParameters(_RULESET_NAME): _rulespec_without_valuespec()
            },
        )
        return renderer.render(
            _discovery_result(_entry(effective_parameters)),
            update_services=[],
            changed_entry=None,
            debug=False,
            escape_plugin_output=True,
        )

    def test_parameters_of_a_ruleset_without_valuespec_are_rendered(self, host: Host) -> None:
        page = self._render(host, {"levels": 42})

        assert "Invalid check parameter" not in page
        assert "cmk-form-spec" in page

    def test_invalid_parameters_of_a_ruleset_without_valuespec_name_the_key(
        self, host: Host
    ) -> None:
        page = self._render(host, {"levels": "42"})

        assert "Invalid check parameter</b>: levels:" in page


_MARKUP = "<img src=x onerror=alert(1)>"


def _discovery_result_of_job(
    state: str,
    *,
    progress_update: Sequence[str] = (),
    exception: Sequence[str] = (),
    config_warnings: Sequence[str] = (),
) -> DiscoveryResult:
    return DiscoveryResult(
        job_status={
            "state": state,
            "is_active": False,
            "started": 0.0,
            "duration": 1.0,
            "loginfo": {
                "JobProgressUpdate": list(progress_update),
                "JobException": list(exception),
                "JobResult": [],
            },
        },
        check_table_created=0,
        check_table=[],
        nodes_check_table={},
        host_labels={},
        new_labels={},
        vanished_labels={},
        changed_labels={},
        labels_by_host={},
        sources={"agent": (0, "Success")},
        config_warnings=list(config_warnings),
    )


def _status_message(discovery_result: DiscoveryResult) -> str:
    message, _message_type = ModeAjaxServiceDiscovery()._get_status_message(
        previous_discovery_result=None,
        discovery_result=discovery_result,
        performed_action=DiscoveryAction.NONE,
        initial_action=None,
        host_name=HostName("my_host"),
    )
    return message


class TestStatusMessage:
    """Text from the monitored host must not become markup in the status message (CMK-43495)."""

    def test_configuration_warning_is_shown_as_text(self) -> None:
        result = _discovery_result_of_job(JobStatusStates.FINISHED, config_warnings=[_MARKUP])

        message = _status_message(result)

        assert message == "&lt;img src=x onerror=alert(1)&gt;"

    @pytest.mark.usefixtures("request_context", "with_admin_login", "patch_theme")
    def test_warning_from_the_job_log_is_shown_as_text(self) -> None:
        result = _discovery_result_of_job(
            JobStatusStates.FINISHED, progress_update=[f"WARNING: {_MARKUP}"]
        )

        message = _status_message(result)

        assert "<br>WARNING: &lt;img src=x onerror=alert(1)&gt;" in message
        assert _MARKUP not in message

    @pytest.mark.usefixtures("request_context", "with_admin_login", "patch_theme")
    def test_job_log_is_shown_as_text(self) -> None:
        link = '<a href="https://example.com">x</a>'
        result = _discovery_result_of_job(
            JobStatusStates.FINISHED, progress_update=[f"WARNING: {link}"]
        )

        message = _status_message(result)

        assert link not in message

    def test_job_exception_is_shown_as_text(self) -> None:
        result = _discovery_result_of_job(JobStatusStates.EXCEPTION, exception=[_MARKUP])

        message = _status_message(result)

        assert ": &lt;img src=x onerror=alert(1)&gt; (see <tt>var/log/web.log</tt>" in message
        assert _MARKUP not in message
