#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from collections.abc import Iterator
from pathlib import Path

import pytest

from cmk.ccc.site import SiteId
from cmk.ccc.version import Edition
from cmk.flags import gui as feature_flags
from cmk.flags.config import flag_names
from cmk.flags.gui.descriptions import (
    DeprecatedFeature,
    ExperimentalFeature,
    FallbackToPrevious,
    Feature,
    UnfinishedFeature,
)
from cmk.flags.gui.global_config import feature_flag_config_variables, is_development_site
from cmk.gui.config import Config
from cmk.gui.global_settings.pages import global_settings
from cmk.gui.logged_in import LoggedInSuperUser
from cmk.gui.watolib.config_domain_name import (
    config_domain_registry,
    config_variable_group_registry,
    config_variable_registry,
    ConfigVariable,
    GlobalSettingsContext,
)
from cmk.livestatus_client import SiteConfigurations
from cmk.rulesets.v1 import Help, Title
from tests.testlib.unit.gui.global_settings import patch_factory_defaults, shown_variables

FLAG_NAMES = flag_names()
_UNFINISHED = UnfinishedFeature(ticket="CMK-00000", description="Half done.")
_EXPERIMENTAL = ExperimentalFeature(
    ticket="CMK-00000", title=Title("Try the new thing"), help=Help("Try it out.")
)
_FALLBACK = FallbackToPrevious(
    ticket="CMK-00000", title=Title("Use the old thing"), help=Help("The old thing.")
)
_DEPRECATED = DeprecatedFeature(
    ticket="CMK-00000", title=Title("Keep the old thing"), help=Help("The old thing.")
)


@pytest.fixture(name="only_feature_flags_have_defaults")
def fixture_only_feature_flags_have_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    patch_factory_defaults(monkeypatch, dict.fromkeys(FLAG_NAMES, False))


@pytest.fixture(name="restore_flag_variables")
def fixture_restore_flag_variables() -> Iterator[None]:
    registered = [config_variable_registry[name] for name in FLAG_NAMES]
    yield
    for config_variable in registered:
        config_variable_registry.register(config_variable)


def _register(*, dev_site: bool) -> None:
    feature_flags.register(
        config_domain_registry,
        config_variable_registry,
        config_variable_group_registry,
        dev_site=dev_site,
    )


@pytest.mark.usefixtures(
    "only_feature_flags_have_defaults", "restore_flag_variables", "with_admin_login"
)
def test_a_dev_site_shows_the_feature_flags(load_config: Config) -> None:
    _register(dev_site=True)

    assert (
        set(shown_variables(global_settings(load_config, acting_user=LoggedInSuperUser())))
        == FLAG_NAMES
    )


@pytest.mark.parametrize(
    "environ, expected",
    [
        pytest.param({"CMK_DEV": "True"}, True, id="set"),
        pytest.param({"CMK_DEV": "true"}, True, id="lowercase"),
        pytest.param({"CMK_DEV": "False"}, False, id="false"),
        pytest.param({}, False, id="unset"),
    ],
)
def test_is_development_site(environ: dict[str, str], expected: bool) -> None:
    assert is_development_site(environ) is expected


def _variable(feature: Feature, *, dev_site: bool) -> ConfigVariable:
    (variable,) = feature_flag_config_variables({"exp_x": feature}, dev_site=dev_site)
    return variable


def test_an_unfinished_flag_is_hidden_on_a_non_dev_site() -> None:
    assert not _variable(_UNFINISHED, dev_site=False).in_global_settings()


def test_an_unfinished_flag_is_shown_on_a_dev_site() -> None:
    assert _variable(_UNFINISHED, dev_site=True).in_global_settings()


def test_an_experimental_flag_is_shown_on_a_non_dev_site() -> None:
    assert _variable(_EXPERIMENTAL, dev_site=False).in_global_settings()


def test_a_fallback_flag_is_shown_on_a_non_dev_site() -> None:
    assert _variable(_FALLBACK, dev_site=False).in_global_settings()


def test_a_deprecated_flag_is_shown_on_a_non_dev_site() -> None:
    assert _variable(_DEPRECATED, dev_site=False).in_global_settings()


_CONTEXT = GlobalSettingsContext(
    target_site_id=SiteId("test"),
    edition_of_local_site=Edition.COMMUNITY,
    site_neutral_log_dir=Path("/tmp"),
    site_neutral_var_dir=Path("/tmp"),
    configured_sites=SiteConfigurations({}),
    configured_graph_timeranges=[],
    folder_choices=list,
)


def test_an_experimental_flag_is_titled_by_its_feature() -> None:
    form_spec = _variable(_EXPERIMENTAL, dev_site=False).value_model(_CONTEXT)

    assert form_spec.title == Title("Try the new thing")


def test_an_experimental_flag_shows_the_help_of_its_feature() -> None:
    form_spec = _variable(_EXPERIMENTAL, dev_site=False).value_model(_CONTEXT)

    assert form_spec.help_text is not None
    assert form_spec.help_text.localize(lambda text: text).startswith("Try it out.")


def test_a_fallback_flag_tells_that_it_brings_back_the_previous_behavior() -> None:
    form_spec = _variable(_FALLBACK, dev_site=False).value_model(_CONTEXT)

    assert form_spec.help_text is not None
    assert "go back to the previous behavior" in form_spec.help_text.localize(lambda text: text)


def test_a_deprecated_flag_says_that_the_feature_will_be_removed() -> None:
    form_spec = _variable(_DEPRECATED, dev_site=False).value_model(_CONTEXT)

    assert form_spec.help_text is not None
    assert "deprecated" in form_spec.help_text.localize(lambda text: text)
