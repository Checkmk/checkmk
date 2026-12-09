#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from collections.abc import Sequence
from pathlib import Path
from typing import override

import pytest

from cmk.ccc.site import SiteId
from cmk.ccc.user import UserId
from cmk.ccc.version import __version__
from cmk.gui.config import Config
from cmk.gui.permissions import Permission, PermissionSection
from cmk.gui.role_types import BuiltInUserRole, CustomUserRole
from cmk.gui.utils.roles import UserPermissions
from cmk.gui.wato._ac_tests import (
    ACTestApacheForwardedHeaders,
    ACTestApacheHookUpToDate,
    ACTestAutomationUserSecret,
    ACTestBakeryAPI,
    ACTestBrokenGUIExtension,
    ACTestDeprecatedGUIExtensions,
    ACTestDeprecatedLegacyGUIExtensions,
    ACTestDeprecatedPNPTemplates,
    ACTestGenericCheckHelperUsage,
    ACTestHaSIAPI,
    ACTestPasswordStoreAPI,
    ACTestShadowedWebFiles,
    ACTestSpecialAgentsAPI,
    ACTestUnexpectedAllowedIPRanges,
)
from cmk.gui.watolib.analyze_configuration import (
    ABCACTestPluginAPIs,
    ACResultState,
    ACSingleResult,
    local_plugin_roots,
    MAX_SCANNED_FILE_SIZE,
)
from cmk.livestatus_client.testing import MockLiveStatusConnection
from cmk.utils.paths import local_gui_plugins_dir, local_lib_dir, local_web_dir


@pytest.mark.usefixtures("request_context")
def test_local_connection_mocked(mock_livestatus: MockLiveStatusConnection) -> None:
    live = mock_livestatus
    live.set_sites(["NO_SITE"])
    # The test only applies to the microcore, which it asks for first.
    live.expect_query(["GET status", "Columns: program_version", "ColumnHeaders: off"])
    live.expect_query(
        [
            "GET status",
            "Columns: helper_usage_generic average_latency_generic",
            "ColumnHeaders: off",
        ]
    )
    with live(expect_status_query=False):
        gen = ACTestGenericCheckHelperUsage().execute(SiteId("NO_SITE"), Config())
        list(gen)


def test_allowed_ip_ranges_test_does_not_apply_without_such_rules() -> None:
    """A test that does not apply yields nothing, so it is not shown at all."""
    assert not list(ACTestUnexpectedAllowedIPRanges().execute(SiteId("NO_SITE"), Config()))


def _userpermission_mock() -> UserPermissions:
    def _make_permission(name: str) -> Permission:
        return Permission(
            section=PermissionSection(name="unittest", title="Unit Test Permissions"),
            name=name,
            title=f"title:{name}",
            description=f"description:{name}",
            defaults=[],
        )

    roles: dict[str, BuiltInUserRole | CustomUserRole] = {
        "admin": BuiltInUserRole(
            alias="Administrator",
            permissions={
                "unittest.foo": True,
                "unittest.bar": True,
                "wato.manage_mkps": True,
            },
            builtin=True,
        ),
        "custom_role": CustomUserRole(
            alias="Custom role",
            basedon="admin",
            permissions={"wato.manage_mkps": False},
            builtin=False,
        ),
    }
    permissions = {
        x: _make_permission(x)
        for x in (
            "unittest.foo",
            "unittest.bar",
            "wato.manage_mkps",
        )
    }
    return UserPermissions(
        roles=roles,
        permissions=permissions,
        user_roles={
            UserId("user1"): ["admin"],
            UserId("automation"): ["admin"],
        },
        default_user_profile_roles=["guest"],
    )


def test_automation_user_secret_flagging() -> None:
    user_permissions = _userpermission_mock()

    assert not ACTestAutomationUserSecret.get_flagged_users(user_permissions, {})
    # I guess you did not expect wato.users here :-) Me neither...
    # It comes from the UserPermissions class, follow up: CMK-31241
    assert ACTestAutomationUserSecret().get_flagged_users(
        user_permissions,
        {
            UserId("user1"): {"roles": ["admin"]},
            UserId("automation"): {"roles": ["admin"], "store_automation_secret": True},
        },
    ) == {
        UserId("automation"): ["wato.manage_mkps", "wato.users"],
    }


def _forwarded_headers_results(
    mode: str, forwarded_proto: str | None, *, is_remote_site: bool = False
) -> Sequence[ACSingleResult]:
    return list(
        ACTestApacheForwardedHeaders(
            configured_mode=lambda: mode,
            received_forwarded_proto=lambda: forwarded_proto,
            is_remote_site=lambda _site_configs: is_remote_site,
        ).execute(SiteId("NO_SITE"), Config())
    )


@pytest.mark.parametrize("mode", ["auto", "manual"])
@pytest.mark.parametrize("forwarded_proto", ["http", "https"])
def test_apache_forwarded_headers_present_ok(mode: str, forwarded_proto: str) -> None:
    results = _forwarded_headers_results(mode, forwarded_proto)

    assert [r.state for r in results] == [ACResultState.OK]


def test_apache_forwarded_headers_auto_missing_warns() -> None:
    """The system Apache should set the header, e.g. its configuration was not updated"""
    results = _forwarded_headers_results("auto", None)

    assert [r.state for r in results] == [ACResultState.WARN]
    assert "update-apache-config" in results[0].text


def test_apache_forwarded_headers_manual_missing_warns() -> None:
    """Opted out, but nothing in front of the system Apache sets the header"""
    results = _forwarded_headers_results("manual", None)

    assert [r.state for r in results] == [ACResultState.WARN]
    assert "manual" in results[0].text


def test_apache_forwarded_headers_not_reported_on_remote_site() -> None:
    """A missing header in the central site's automation call says nothing about the clients"""
    results = _forwarded_headers_results("auto", None, is_remote_site=True)

    assert results == []


def _run_apache_hook_test(omd_output: str) -> list[ACSingleResult]:
    return list(
        ACTestApacheHookUpToDate(check_apache_config=lambda: omd_output).execute(
            SiteId("unit"), Config()
        )
    )


def test_apache_hook_matching_the_settings_is_ok() -> None:
    results = _run_apache_hook_test('{"state": "up-to-date", "changed": {}}')

    assert [r.state for r in results] == [ACResultState.OK]


def test_apache_hook_with_a_changed_setting_warns() -> None:
    results = _run_apache_hook_test('{"state": "changed", "changed": {"APACHE_TCP_PORT": "5001"}}')

    assert [(r.state, r.text) for r in results] == [
        (
            ACResultState.WARN,
            (
                "The system Apache configuration of this site does not match its settings "
                "(expected: APACHE_TCP_PORT=5001). Run 'omd update-apache-config unit' as root "
                "to update it."
            ),
        )
    ]


def test_apache_hook_without_recorded_settings_warns() -> None:
    """Unlike 'omd update', which skips the hooks of earlier releases so as not to stop every
    update"""
    results = _run_apache_hook_test('{"state": "legacy", "changed": {}}')

    assert [r.state for r in results] == [ACResultState.WARN]
    assert "generated by an older version of Checkmk" in results[0].text


@pytest.mark.parametrize("state", ["missing", "unmanaged"])
def test_apache_hook_omd_does_not_manage_is_not_checked(state: str) -> None:
    assert _run_apache_hook_test(f'{{"state": "{state}", "changed": {{}}}}') == []


def _write_plugin_file(plugin_root: Path, rel_path: str, content: str) -> Path:
    path = plugin_root / rel_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    return path


# Every API is checked by its own test, so a plug-in folder is scanned once per API.
_OUTDATED_API_TESTS: Sequence[type[ABCACTestPluginAPIs]] = (
    ACTestSpecialAgentsAPI,
    ACTestPasswordStoreAPI,
    ACTestHaSIAPI,
    ACTestBakeryAPI,
)


def _results(test: type[ABCACTestPluginAPIs], plugin_root: Path) -> Sequence[ACSingleResult]:
    return test().make_outdated_plugin_api_results(SiteId("NO_SITE"), [plugin_root])


def _reported(plugin_root: Path) -> Sequence[ACSingleResult]:
    """The findings of all outdated API tests, without the 'nothing found' results"""
    return [
        result
        for test in _OUTDATED_API_TESTS
        for result in _results(test, plugin_root)
        if result.state is not ACResultState.OK
    ]


@pytest.mark.parametrize("test", _OUTDATED_API_TESTS, ids=lambda t: t.__name__)
def test_outdated_plugin_apis_without_plugins(
    test: type[ABCACTestPluginAPIs], tmp_path: Path
) -> None:
    assert _results(test, tmp_path) == [
        ACSingleResult(
            state=ACResultState.OK,
            text="No plug-ins using an outdated API",
            site_id=SiteId("NO_SITE"),
        )
    ]


@pytest.mark.parametrize(
    "test, rel_path, content, expected_api",
    [
        pytest.param(
            ACTestSpecialAgentsAPI,
            # Special agents are executables, ie. they usually have no suffix at all.
            "foo/libexec/agent_foo",
            "#!/usr/bin/env python3\nfrom cmk.special_agents.v0_unstable import agent_common\n",
            "cmk.special_agents",
            id="special-agent-without-suffix",
        ),
        pytest.param(
            ACTestPasswordStoreAPI,
            "foo/lib/util.py",
            "import cmk.utils.password_store.hack\n",
            "cmk.utils.password_store",
            id="password-store-submodule",
        ),
        pytest.param(
            ACTestPasswordStoreAPI,
            # A module is commonly imported from its parent package.
            "foo/lib/util.py",
            "from cmk.utils import password_store\n",
            "cmk.utils.password_store",
            id="password-store-from-parent-package",
        ),
        pytest.param(
            ACTestBakeryAPI,
            "foo/bakery/bakery_foo.py",
            "from cmk.bakery.v1 import Plugin\n",
            "cmk.bakery.v1",
            id="bakery-v1",
        ),
        pytest.param(
            ACTestBakeryAPI,
            "bakery_foo.py",
            "from cmk.base.cee.plugins.bakery.bakery_api.v1 import register\n",
            "cmk.base.cee.plugins.bakery.bakery_api",
            id="legacy-bakery-api-cee",
        ),
        pytest.param(
            ACTestBakeryAPI,
            "bakery_foo.py",
            "from cmk.base.plugins.bakery.bakery_api.v1 import register\n",
            "cmk.base.plugins.bakery.bakery_api",
            id="legacy-bakery-api",
        ),
        pytest.param(
            # Bakery plug-ins in the legacy folder import the API relatively.
            ACTestBakeryAPI,
            "bakery_foo.py",
            "from .bakery_api.v1 import FileGenerator, register\n",
            ".bakery_api",
            id="legacy-bakery-api-relative",
        ),
        pytest.param(
            ACTestBakeryAPI,
            "bakery_foo.py",
            "from . import bakery_api\n",
            ".bakery_api",
            id="legacy-bakery-api-relative-package",
        ),
        pytest.param(
            ACTestBakeryAPI,
            "bakery_foo.py",
            "from cmk.base.cee.plugins.bakery import bakery_api\n",
            "cmk.base.cee.plugins.bakery.bakery_api",
            id="legacy-bakery-api-from-parent-package",
        ),
    ],
)
def test_outdated_plugin_apis_reports_outdated_import(
    test: type[ABCACTestPluginAPIs],
    tmp_path: Path,
    rel_path: str,
    content: str,
    expected_api: str,
) -> None:
    path = _write_plugin_file(tmp_path, rel_path, content)

    results = _results(test, tmp_path)

    # Only the detection is under test here, the state depends on the API's timeline.
    assert [r.path for r in results] == [path]
    assert expected_api in results[0].text


@pytest.mark.parametrize(
    "test, content, expected_api",
    [
        pytest.param(
            ACTestSpecialAgentsAPI,
            "import cmk.special_agents.v0_unstable\n",
            "cmk.special_agents",
            id="fallback-import-module",
        ),
        pytest.param(
            ACTestPasswordStoreAPI,
            "from cmk.utils.password_store import extract\n",
            "cmk.utils.password_store",
            id="fallback-from-module-import",
        ),
        pytest.param(
            ACTestPasswordStoreAPI,
            # A module is commonly imported from its parent package.
            "from cmk.utils import password_store\n",
            "cmk.utils.password_store",
            id="fallback-from-parent-package",
        ),
        pytest.param(
            ACTestPasswordStoreAPI,
            "import cmk.utils.password_store, os\n",
            "cmk.utils.password_store",
            id="fallback-import-several-modules",
        ),
    ],
)
def test_outdated_plugin_apis_falls_back_to_textual_search(
    test: type[ABCACTestPluginAPIs],
    tmp_path: Path,
    content: str,
    expected_api: str,
) -> None:
    """Plug-in folders may contain files which are no valid Python"""
    unparseable = '#!/bin/bash\nif [ -z "$1" ]; then\n    ' + content + "fi\n"
    path = _write_plugin_file(tmp_path, "foo/libexec/agent_foo", unparseable)

    results = _results(test, tmp_path)

    # Only the detection is under test here, the state depends on the API's timeline.
    assert [r.path for r in results] == [path]
    assert expected_api in results[0].text


def test_outdated_plugin_apis_reports_outdated_content(tmp_path: Path) -> None:
    """HW/SW inventory display hints are detected by their content, not by an import"""
    path = _write_plugin_file(
        tmp_path,
        "plugins/views/inv_foo.py",
        'inventory_displayhints.update({".hardware.foo:": {"title": _("Foo")}})\n',
    )

    results = _results(ACTestHaSIAPI, tmp_path)

    # Only the detection is under test here, the state depends on the API's timeline.
    assert [r.path for r in results] == [path]
    assert "inventory_displayhints.update" in results[0].text


@pytest.mark.parametrize(
    "content",
    [
        pytest.param(
            "from cmk.server_side_programs.v1 import Storage\n"
            "from cmk.password_store.v1 import Secret\n"
            "from cmk.bakery.v2 import Plugin\n",
            id="migrated-to-new-apis",
        ),
        pytest.param("# from cmk.special_agents.v0_unstable import agent_common\n", id="comment"),
        pytest.param('"""Replaces import cmk.utils.password_store."""\n', id="docstring"),
        pytest.param("import cmk.special_agents_extra\n", id="shared-prefix"),
        pytest.param("from cmk.utils import paths\n", id="other-module-of-parent-package"),
        pytest.param(
            "#!/bin/bash\n# from cmk.utils import password_store\n", id="comment-unparseable"
        ),
        pytest.param("from cmk.bakery.v11 import Plugin\n", id="shared-prefix-from-import"),
    ],
)
def test_outdated_plugin_apis_ignores(tmp_path: Path, content: str) -> None:
    _write_plugin_file(tmp_path, "foo/libexec/agent_foo", content)

    assert not _reported(tmp_path)


@pytest.mark.parametrize(
    "rel_path",
    [
        # A stale byte code file next to a migrated plug-in still carries the old
        # module name in its constant pool.
        pytest.param("foo/util.pyc", id="ignored-suffix"),
        pytest.param("foo/__pycache__/util.cpython-313.pyc", id="pycache-folder"),
        pytest.param("foo/.git/util.py", id="dot-folder"),
    ],
)
def test_outdated_plugin_apis_skips_compiled_and_hidden_files(
    tmp_path: Path, rel_path: str
) -> None:
    outdated_import = "import cmk.special_agents\n"
    # Control: the very same content is reported from a plug-in file.
    control = _write_plugin_file(tmp_path, "foo/libexec/agent_foo", outdated_import)
    assert [r.path for r in _reported(tmp_path)] == [control]

    control.unlink()
    _write_plugin_file(tmp_path, rel_path, outdated_import)

    assert not _reported(tmp_path)


@pytest.mark.parametrize("test", _OUTDATED_API_TESTS, ids=lambda t: t.__name__)
def test_outdated_plugin_apis_without_plugin_folder(
    test: type[ABCACTestPluginAPIs], tmp_path: Path
) -> None:
    """Most of the searched folders do not exist on a site without local plug-ins"""
    assert _results(test, tmp_path / "does-not-exist") == [
        ACSingleResult(
            state=ACResultState.OK,
            text="No plug-ins using an outdated API",
            site_id=SiteId("NO_SITE"),
        )
    ]


def test_outdated_plugin_apis_skips_files_which_are_not_utf_8(tmp_path: Path) -> None:
    outdated_import = b" import cmk.special_agents "
    (tmp_path / "foo").mkdir()
    readable = tmp_path / "foo" / "agent_readable"
    readable.write_bytes(outdated_import)
    # Control: the very same content is reported as long as it can be decoded.
    assert [r.path for r in _reported(tmp_path)] == [readable]

    readable.unlink()
    (tmp_path / "foo" / "agent_foo.bin").write_bytes(b"\xff\xfe" + outdated_import + b"\x00")

    assert not _reported(tmp_path)


def test_outdated_plugin_apis_skips_files_which_are_too_big(tmp_path: Path) -> None:
    """Plug-in folders may contain payload which is far too big to be a plug-in"""
    outdated_import = "import cmk.special_agents\n"
    # Control: the very same content is reported as long as the file is small enough.
    path = _write_plugin_file(tmp_path, "foo/libexec/agent_foo", outdated_import)
    assert [r.path for r in _reported(tmp_path)] == [path]

    padding = "# padding\n" * (MAX_SCANNED_FILE_SIZE // 10)
    _write_plugin_file(tmp_path, "foo/libexec/agent_foo", outdated_import + padding)

    assert not _reported(tmp_path)


def test_outdated_plugin_apis_are_reported_by_the_test_of_their_own_api(tmp_path: Path) -> None:
    """A plug-in may use more than one outdated API, each reported by its own test"""
    path = _write_plugin_file(
        tmp_path,
        "foo/libexec/agent_foo",
        "import cmk.special_agents.v0_unstable\nfrom cmk.utils import password_store\n",
    )

    special_agents = _results(ACTestSpecialAgentsAPI, tmp_path)
    password_store = _results(ACTestPasswordStoreAPI, tmp_path)
    hasi = _results(ACTestHaSIAPI, tmp_path)

    assert [r.path for r in special_agents] == [path]
    assert "cmk.special_agents" in special_agents[0].text
    assert [r.path for r in password_store] == [path]
    assert "cmk.utils.password_store" in password_store[0].text
    # The APIs this plug-in does not use are not reported by their tests.
    assert hasi == [
        ACSingleResult(
            state=ACResultState.OK,
            text="No plug-ins using an outdated API",
            site_id=SiteId("NO_SITE"),
        )
    ]


class _OutdatedAPITest(ABCACTestPluginAPIs):
    """An outdated API with a timeline the test controls"""

    def __init__(self, deprecated_version: str, removed_version: str | None) -> None:
        self._deprecated_version = deprecated_version
        self._removed_version = removed_version

    @property
    @override
    def api_name(self) -> str:
        return "Some API 'cmk.some_api'"

    @property
    @override
    def successor(self) -> str:
        return "cmk.some_api.v2"

    @property
    @override
    def deprecated_version(self) -> str:
        return self._deprecated_version

    @property
    @override
    def removed_version(self) -> str | None:
        return self._removed_version

    @property
    @override
    def import_paths(self) -> tuple[str, ...]:
        return ("cmk.some_api.v1",)

    @property
    @override
    def content_patterns(self) -> tuple[str, ...]:
        return ()


# The timeline is evaluated against the running version, so the cases which must not
# sit on a boundary use versions far in the past resp. far in the future.
_LONG_AGO = "1.0.0"
_FAR_AHEAD = "99.0.0"


@pytest.mark.parametrize(
    "deprecated_version, removed_version, expected_state, expected_text",
    [
        pytest.param(
            _FAR_AHEAD,
            "99.1.0",
            ACResultState.OK,
            f"will be deprecated in Checkmk {_FAR_AHEAD}",
            id="before",
        ),
        pytest.param(
            _LONG_AGO,
            _FAR_AHEAD,
            ACResultState.WARN,
            f"will be removed in Checkmk {_FAR_AHEAD}",
            id="deprecated",
        ),
        pytest.param(
            _LONG_AGO,
            "2.0.0",
            ACResultState.CRIT,
            "removed in Checkmk 2.0.0",
            id="removed",
        ),
        # The deprecation and the removal are reported from their version on, so the
        # running version itself must already escalate.
        pytest.param(
            __version__,
            _FAR_AHEAD,
            ACResultState.WARN,
            f"will be removed in Checkmk {_FAR_AHEAD}",
            id="deprecated-in-the-running-version",
        ),
        pytest.param(
            _LONG_AGO,
            __version__,
            ACResultState.CRIT,
            f"removed in Checkmk {__version__}",
            id="removed-in-the-running-version",
        ),
        pytest.param(
            _FAR_AHEAD,
            None,
            ACResultState.OK,
            "removed in a future version of Checkmk",
            id="before-without-removal-version",
        ),
        pytest.param(
            _LONG_AGO,
            None,
            ACResultState.WARN,
            "will be removed in a future version of Checkmk",
            id="deprecated-without-removal-version",
        ),
    ],
)
def test_outdated_plugin_apis_follow_the_timeline(
    tmp_path: Path,
    deprecated_version: str,
    removed_version: str | None,
    expected_state: ACResultState,
    expected_text: str,
) -> None:
    _write_plugin_file(tmp_path, "foo/lib/util.py", "import cmk.some_api.v1\n")

    results = _OutdatedAPITest(
        deprecated_version, removed_version
    ).make_outdated_plugin_api_results(SiteId("NO_SITE"), [tmp_path])

    assert [r.state for r in results] == [expected_state]
    assert expected_text in results[0].text
    assert "cmk.some_api.v2" in results[0].text


@pytest.mark.parametrize("test", _OUTDATED_API_TESTS, ids=lambda t: t.__name__)
def test_outdated_plugin_apis_help_renders(test: type[ABCACTestPluginAPIs]) -> None:
    instance = test()

    assert instance.api_name in instance.title()
    for expected in (
        instance.api_name,
        instance.successor,
        instance.deprecated_version,
        instance.removed_version or "a future version of Checkmk",
    ):
        assert expected in instance.help()


def test_local_plugin_roots_contain_legacy_views_folder() -> None:
    assert local_web_dir / "plugins" / "views" in list(local_plugin_roots())


def test_display_hints_are_looked_for_in_gui_plugins_views_folder() -> None:
    assert local_gui_plugins_dir / "views" in list(ACTestHaSIAPI().plugin_roots())


def test_other_plugin_apis_are_not_looked_for_in_gui_plugins_views_folder() -> None:
    assert local_gui_plugins_dir / "views" not in list(ACTestBakeryAPI().plugin_roots())


def test_local_plugin_roots_contain_legacy_bakery_folder() -> None:
    """Bakery plug-ins importing the API relatively only live in the legacy folder"""
    assert local_lib_dir / "python3/cmk/base/cee/plugins/bakery" in list(local_plugin_roots())


def test_outdated_plugin_apis_reports_one_result_per_api(tmp_path: Path) -> None:
    """A plug-in may reference the same outdated API via several import paths"""
    path = _write_plugin_file(
        tmp_path,
        "bakery_foo.py",
        "from cmk.base.plugins.bakery.bakery_api.v1 import register\n"
        "from .bakery_api.v1 import FileGenerator\n",
    )

    results = _results(ACTestBakeryAPI, tmp_path)

    # Only the detection is under test here, the state follows the timeline.
    assert [r.path for r in results] == [path]
    assert ".bakery_api, cmk.base.plugins.bakery.bakery_api" in results[0].text


def _touch(root: Path, rel_path: str) -> None:
    path = root / rel_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()


def _shadowed_web_files_results(tmp_path: Path) -> Sequence[ACSingleResult]:
    return list(
        ACTestShadowedWebFiles(tmp_path / "local", tmp_path / "shipped").execute(
            SiteId("NO_SITE"), Config()
        )
    )


def test_shadowed_web_files_reports_local_copies_of_shipped_files(tmp_path: Path) -> None:
    _touch(tmp_path / "shipped", "themes/facelift/theme.css")
    _touch(tmp_path / "local", "themes/facelift/theme.css")

    [result] = _shadowed_web_files_results(tmp_path)

    assert result.state is ACResultState.WARN
    assert "themes/facelift/theme.css" in result.text


def test_shadowed_web_files_ignores_files_that_shadow_nothing(tmp_path: Path) -> None:
    _touch(tmp_path / "shipped", "themes/facelift/theme.css")
    _touch(tmp_path / "local", "themes/my_theme/theme.css")

    [result] = _shadowed_web_files_results(tmp_path)

    assert result.state is ACResultState.OK


def test_shadowed_web_files_ignores_files_other_than_style_sheets_and_scripts(
    tmp_path: Path,
) -> None:
    _touch(tmp_path / "shipped", "images/icon_checkmk_logo.svg")
    _touch(tmp_path / "local", "images/icon_checkmk_logo.svg")

    [result] = _shadowed_web_files_results(tmp_path)

    assert result.state is ACResultState.OK


def test_shadowed_web_files_without_local_dir(tmp_path: Path) -> None:
    _touch(tmp_path / "shipped", "themes/facelift/theme.css")

    [result] = _shadowed_web_files_results(tmp_path)

    assert result.state is ACResultState.OK


def test_shadowed_web_files_lists_only_the_first_files(tmp_path: Path) -> None:
    for idx in range(12):
        _touch(tmp_path / "shipped", f"js/script_{idx:02}.js")
        _touch(tmp_path / "local", f"js/script_{idx:02}.js")

    [result] = _shadowed_web_files_results(tmp_path)

    assert "js/script_09.js" in result.text
    assert "js/script_10.js" not in result.text
    assert "and 2 more" in result.text


def _write(root: Path, rel_path: str) -> None:
    path = root / rel_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()


def _gui_plugins_finding(tmp_path: Path, rel_path: str) -> ACSingleResult:
    _write(tmp_path / "local/lib/python3/cmk/gui/plugins", rel_path)
    [result] = ACTestDeprecatedGUIExtensions(
        tmp_path / "local/lib/python3/cmk/gui/plugins"
    ).execute(SiteId("NO_SITE"), Config())
    return result


def _legacy_gui_plugins_finding(tmp_path: Path, rel_path: str) -> ACSingleResult:
    _write(tmp_path / "local/share/check_mk/web", rel_path)
    [result] = ACTestDeprecatedLegacyGUIExtensions(tmp_path / "local/share/check_mk/web").execute(
        SiteId("NO_SITE"), Config()
    )
    return result


def test_gui_plugins_without_plugins(tmp_path: Path) -> None:
    [result] = ACTestDeprecatedGUIExtensions(
        tmp_path / "local/lib/python3/cmk/gui/plugins"
    ).execute(SiteId("NO_SITE"), Config())
    assert result.state is ACResultState.OK


def test_gui_plugin_in_loaded_package_warns(tmp_path: Path) -> None:
    result = _gui_plugins_finding(tmp_path, "views/my_view.py")
    assert (result.state, result.text) == (
        ACResultState.WARN,
        (
            f"'{tmp_path / 'local/lib/python3/cmk/gui/plugins/views/my_view.py'}'"
            " may break with any update of Checkmk."
            " Checkmk loads plug-ins from this folder through internal interfaces, which are"
            " not supported for plug-ins."
        ),
    )


def test_gui_plugin_in_nested_loaded_package_warns(tmp_path: Path) -> None:
    result = _gui_plugins_finding(tmp_path, "views/icons/my_icon.py")
    assert result.state is ACResultState.WARN


def test_gui_plugin_in_metrics_package_names_the_graphing_api(tmp_path: Path) -> None:
    result = _gui_plugins_finding(tmp_path, "metrics/my_metrics.py")
    assert (result.state, result.text) == (
        ACResultState.CRIT,
        (
            f"'{tmp_path / 'local/lib/python3/cmk/gui/plugins/metrics/my_metrics.py'}'"
            " has no effect in Checkmk. Checkmk no"
            " longer reads graphs, metrics and perf-o-meters from this folder. Re-implement it"
            " with the supported API cmk.graphing.v1."
        ),
    )


def test_gui_plugin_in_package_not_loaded_has_no_effect(tmp_path: Path) -> None:
    result = _gui_plugins_finding(tmp_path, "config/my_config.py")
    assert (result.state, result.text) == (
        ACResultState.CRIT,
        (
            f"'{tmp_path / 'local/lib/python3/cmk/gui/plugins/config/my_config.py'}'"
            " has no effect in Checkmk. Checkmk does"
            " not load plug-ins from this folder."
        ),
    )


def test_gui_plugins_ignore_files_other_than_python(tmp_path: Path) -> None:
    result = _gui_plugins_finding(tmp_path, "views/README")
    assert result.state is ACResultState.OK


@pytest.mark.parametrize("folder", ["metrics", "perfometer", "metrics/sub"])
def test_legacy_gui_plugin_in_graphing_folder_names_the_graphing_api(
    tmp_path: Path, folder: str
) -> None:
    result = _legacy_gui_plugins_finding(tmp_path, f"plugins/{folder}/my_metrics.py")
    assert (result.state, result.text) == (
        ACResultState.CRIT,
        (
            f"'{tmp_path / 'local/share/check_mk/web/plugins' / folder / 'my_metrics.py'}'"
            " has no effect in Checkmk."
            " Checkmk no longer reads graphs, metrics and perf-o-meters from this folder."
            " Re-implement it with the supported API cmk.graphing.v1."
        ),
    )


def test_legacy_gui_plugin_nested_in_loaded_folder_has_no_effect(tmp_path: Path) -> None:
    result = _legacy_gui_plugins_finding(tmp_path, "plugins/views/sub/my_view.py")
    assert result.state is ACResultState.CRIT


def test_legacy_gui_plugin_outside_plugins_folder_has_no_effect(tmp_path: Path) -> None:
    result = _legacy_gui_plugins_finding(tmp_path, "htdocs/my_page.py")
    assert result.state is ACResultState.CRIT


@pytest.mark.parametrize("package", ["dashboard", "sidebar", "visuals", "wato"])
def test_gui_plugin_in_each_loaded_package_warns(tmp_path: Path, package: str) -> None:
    result = _gui_plugins_finding(tmp_path, f"{package}/my_plugin.py")
    assert result.state is ACResultState.WARN


def test_gui_plugin_finding_names_its_file(tmp_path: Path) -> None:
    result = _gui_plugins_finding(tmp_path, "views/my_view.py")
    assert result.path == tmp_path / "local/lib/python3/cmk/gui/plugins/views/my_view.py"


def test_gui_plugin_findings_are_sorted_by_their_file(tmp_path: Path) -> None:
    _write(tmp_path / "local/lib/python3/cmk/gui/plugins", "views/b_view.py")
    _write(tmp_path / "local/lib/python3/cmk/gui/plugins", "views/a_view.py")
    assert [
        result.path
        for result in ACTestDeprecatedGUIExtensions(
            tmp_path / "local/lib/python3/cmk/gui/plugins"
        ).execute(SiteId("NO_SITE"), Config())
    ] == [
        tmp_path / "local/lib/python3/cmk/gui/plugins/views/a_view.py",
        tmp_path / "local/lib/python3/cmk/gui/plugins/views/b_view.py",
    ]


def test_gui_plugin_outside_a_package_has_no_effect(tmp_path: Path) -> None:
    result = _gui_plugins_finding(tmp_path, "my_plugin.py")
    assert result.state is ACResultState.CRIT


def test_gui_plugin_nested_in_package_not_loaded_has_no_effect(tmp_path: Path) -> None:
    result = _gui_plugins_finding(tmp_path, "config/sub/my_config.py")
    assert result.state is ACResultState.CRIT


def test_legacy_gui_plugins_without_plugins(tmp_path: Path) -> None:
    [result] = ACTestDeprecatedLegacyGUIExtensions(tmp_path / "local/share/check_mk/web").execute(
        SiteId("NO_SITE"), Config()
    )
    assert result.state is ACResultState.OK


def test_legacy_gui_plugins_ignore_files_other_than_python(tmp_path: Path) -> None:
    result = _legacy_gui_plugins_finding(tmp_path, "plugins/views/README")
    assert result.state is ACResultState.OK


@pytest.mark.parametrize(
    "folder", ["config", "dashboard", "icons", "pages", "sidebar", "visuals", "wato"]
)
def test_legacy_gui_plugin_in_each_loaded_folder_warns(tmp_path: Path, folder: str) -> None:
    result = _legacy_gui_plugins_finding(tmp_path, f"plugins/{folder}/my_plugin.py")
    assert result.state is ACResultState.WARN


def test_legacy_gui_plugin_in_loaded_folder_is_reported_with_its_reason(tmp_path: Path) -> None:
    result = _legacy_gui_plugins_finding(tmp_path, "plugins/views/my_view.py")
    assert (result.text, result.path) == (
        (
            f"'{tmp_path / 'local/share/check_mk/web/plugins/views/my_view.py'}'"
            " may break with any update of Checkmk."
            " Checkmk loads plug-ins from this folder through internal interfaces, which are"
            " not supported for plug-ins."
        ),
        tmp_path / "local/share/check_mk/web/plugins/views/my_view.py",
    )


def test_legacy_gui_plugin_without_effect_is_reported_with_its_reason(tmp_path: Path) -> None:
    result = _legacy_gui_plugins_finding(tmp_path, "plugins/my_folder/my_view.py")
    assert result.text == (
        f"'{tmp_path / 'local/share/check_mk/web/plugins/my_folder/my_view.py'}'"
        " has no effect in Checkmk. Checkmk does"
        " not load plug-ins from this folder."
    )


def test_legacy_gui_plugin_directly_in_plugins_folder_has_no_effect(tmp_path: Path) -> None:
    result = _legacy_gui_plugins_finding(tmp_path, "plugins/my_view.py")
    assert result.state is ACResultState.CRIT


def test_gui_plugins_help_names_its_folder(tmp_path: Path) -> None:
    assert f"'{tmp_path / 'plugins'}'" in ACTestDeprecatedGUIExtensions(tmp_path / "plugins").help()


def test_legacy_gui_plugins_help_names_its_folder(tmp_path: Path) -> None:
    assert (
        f"'{tmp_path / 'web/plugins'}'"
        in ACTestDeprecatedLegacyGUIExtensions(tmp_path / "web").help()
    )


_LOCAL_ROOT = Path("/omd/sites/NO_SITE/local")


def _broken_gui_extension_finding(path: Path, local_root: Path = _LOCAL_ROOT) -> ACSingleResult:
    def failed_plugins() -> Sequence[tuple[Path, str, str, BaseException]]:
        return [(path, "views", "my_view", NameError("name 'x' is not defined"))]

    [result] = ACTestBrokenGUIExtension(failed_plugins, local_root).execute(
        SiteId("NO_SITE"), Config()
    )
    return result


def test_broken_legacy_gui_plugin_is_named_by_its_file() -> None:
    path = Path("/omd/sites/NO_SITE/local/share/check_mk/web/plugins/views/my_view.py")
    result = _broken_gui_extension_finding(path)
    assert (result.state, result.text, result.path) == (
        ACResultState.CRIT,
        (
            "'local/share/check_mk/web/plugins/views/my_view.py' has no effect in Checkmk."
            " Checkmk fails to load it: name 'x' is not defined. The log file"
            " 'var/log/web.log' shows the details."
        ),
        path,
    )


@pytest.mark.parametrize(
    "path",
    [
        pytest.param(
            Path("/omd/sites/NO_SITE/local/lib/python3/cmk/gui/plugins/views/my_view.py"),
            id="gui-plugin",
        ),
        pytest.param(
            Path(
                "/omd/sites/NO_SITE/local/lib/python3/cmk_addons/plugins/my_family/rulesets/my_rule.py"
            ),
            id="rule-spec-of-an-extension-package",
        ),
    ],
)
def test_broken_local_file_is_named_by_its_file(path: Path) -> None:
    assert _broken_gui_extension_finding(path).path == path


def test_broken_gui_extension_error_ending_with_a_period(tmp_path: Path) -> None:
    def failed_plugins() -> Sequence[tuple[Path, str, str, BaseException]]:
        return [(Path("a.py"), "views", "a_view", NameError("Some error."))]

    [result] = ACTestBrokenGUIExtension(failed_plugins, tmp_path).execute(
        SiteId("NO_SITE"), Config()
    )
    assert result.text == (
        "'views/a_view' has no effect in Checkmk. Checkmk fails to load it: Some error. The log"
        " file 'var/log/web.log' shows the details."
    )


@pytest.mark.parametrize(
    "path",
    [
        pytest.param(
            Path("/omd/sites/NO_SITE/lib/python3/cmk/gui/rule_specs/legacy_converter.py"),
            id="traceback-frame",
        ),
        pytest.param(
            Path("/omd/sites/NO_SITE/share/check_mk/web/plugins/views/my_view.py"),
            id="shipped-legacy-plugin",
        ),
    ],
)
def test_broken_gui_extension_without_its_file_is_named_by_the_plugin(path: Path) -> None:
    result = _broken_gui_extension_finding(path)
    assert (result.state, result.text, result.path) == (
        ACResultState.CRIT,
        (
            "'views/my_view' has no effect in Checkmk. Checkmk fails to load it: name 'x' is"
            " not defined. The log file 'var/log/web.log' shows the details."
        ),
        None,
    )


_RULE_SET_MODULE_PATH = Path("cmk_addons/plugins/my_family/rulesets/my_rule.py")


def test_broken_module_of_a_local_file_is_named_by_its_file(tmp_path: Path) -> None:
    _write(tmp_path / "lib/python3", str(_RULE_SET_MODULE_PATH))
    assert (
        _broken_gui_extension_finding(_RULE_SET_MODULE_PATH, tmp_path).path
        == tmp_path / "lib/python3" / _RULE_SET_MODULE_PATH
    )


def test_broken_module_without_a_local_file_is_named_by_the_plugin(tmp_path: Path) -> None:
    result = _broken_gui_extension_finding(_RULE_SET_MODULE_PATH, tmp_path)
    assert (result.text, result.path) == (
        (
            "'views/my_view' has no effect in Checkmk. Checkmk fails to load it: name 'x' is"
            " not defined. The log file 'var/log/web.log' shows the details."
        ),
        None,
    )


def test_without_broken_gui_extensions() -> None:
    [result] = ACTestBrokenGUIExtension(list).execute(SiteId("NO_SITE"), Config())
    assert result.state is ACResultState.OK


def test_every_broken_gui_extension_is_reported(tmp_path: Path) -> None:
    def failed_plugins() -> Sequence[tuple[Path, str, str, BaseException]]:
        return [
            (Path("a.py"), "views", "a_view", NameError("a")),
            (Path("b.py"), "sidebar", "b_snapin", NameError("b")),
        ]

    assert [
        result.text
        for result in ACTestBrokenGUIExtension(failed_plugins, tmp_path).execute(
            SiteId("NO_SITE"), Config()
        )
    ] == [
        (
            "'views/a_view' has no effect in Checkmk. Checkmk fails to load it: a. The log file"
            " 'var/log/web.log' shows the details."
        ),
        (
            "'sidebar/b_snapin' has no effect in Checkmk. Checkmk fails to load it: b. The log"
            " file 'var/log/web.log' shows the details."
        ),
    ]


_PNP_TEMPLATES_DIR = "local/share/check_mk/pnp-templates"


def test_pnp_template_has_no_effect(tmp_path: Path) -> None:
    _write(tmp_path / _PNP_TEMPLATES_DIR, "check_mk-my_check.php")
    [result] = ACTestDeprecatedPNPTemplates(tmp_path / _PNP_TEMPLATES_DIR).execute(
        SiteId("NO_SITE"), Config()
    )
    assert (result.state, result.text, result.path) == (
        ACResultState.CRIT,
        (
            f"'{tmp_path}/local/share/check_mk/pnp-templates/check_mk-my_check.php' has no"
            " effect in Checkmk. Checkmk no longer reads PNP templates. Re-implement it with"
            " the supported API cmk.graphing.v1."
        ),
        tmp_path / "local/share/check_mk/pnp-templates/check_mk-my_check.php",
    )


def test_pnp_templates_are_reported_in_order_including_subfolders(tmp_path: Path) -> None:
    for rel_path in ("check_mk-b.php", "foo/check_mk-c.php", "check_mk-a.php"):
        _write(tmp_path / _PNP_TEMPLATES_DIR, rel_path)
    results = ACTestDeprecatedPNPTemplates(tmp_path / _PNP_TEMPLATES_DIR).execute(
        SiteId("NO_SITE"), Config()
    )
    assert [result.path for result in results] == [
        tmp_path / "local/share/check_mk/pnp-templates/check_mk-a.php",
        tmp_path / "local/share/check_mk/pnp-templates/check_mk-b.php",
        tmp_path / "local/share/check_mk/pnp-templates/foo/check_mk-c.php",
    ]


def test_without_pnp_templates(tmp_path: Path) -> None:
    [result] = ACTestDeprecatedPNPTemplates(tmp_path / _PNP_TEMPLATES_DIR).execute(
        SiteId("NO_SITE"), Config()
    )
    assert result.state is ACResultState.OK
