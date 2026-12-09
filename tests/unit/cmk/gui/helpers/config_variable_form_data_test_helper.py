#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

"""Shared machinery for the per-edition config variable disk-data round-trip
tests, see tests/unit/cmk/gui/wato/pages/test_config_variable_form_data.py for
the community edition and tests/unit/cmk/gui/nonfree/*/wato/ for the others.

CASES covers the config variables of all editions in one flat table; the
config variable registry of the edition under test decides which entries
apply, see generate_config_variable_tests."""

# mypy: disable-error-code="explicit-any"

import datetime
import functools
import json
import pprint
from collections.abc import Callable, Iterator, Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, ClassVar

import pytest

import cmk.utils.paths
from cmk.ccc.exceptions import MKGeneralException
from cmk.ccc.site import SiteId
from cmk.ccc.user import UserId
from cmk.ccc.version import Edition
from cmk.config import get_legacy_default_base_config
from cmk.gui import login, valuespec
from cmk.gui.config import Config
from cmk.gui.exceptions import MKConfigError, MKUserError
from cmk.gui.form_specs import (
    DEFAULT_VALUE,
    get_visitor,
    parse_and_validate_frontend_data,
    RawDiskData,
    RawFrontendData,
    serialize_data_for_frontend,
    validate_value_from_frontend,
    VisitorOptions,
)
from cmk.gui.form_specs._utils import migrate_form_spec_disk_value
from cmk.gui.form_specs.unstable import (
    ConditionChoices,
    DatePicker,
    Labels,
    ListUniqueSelection,
    OptionalChoice,
    PasswordStorePassword,
    TimePicker,
)
from cmk.gui.form_specs.unstable.legacy_converter import Tuple as FormSpecTuple
from cmk.gui.form_specs.unstable.legacy_converter.transform import (
    TransformDataForLegacyFormatOrRecomposeFunction,
)
from cmk.gui.form_specs.unstable.legacy_valuespec import LegacyValueSpec
from cmk.gui.form_specs.unstable.list_unique_selection import UniqueSingleChoiceElement
from cmk.gui.permissions import all_permissions
from cmk.gui.utils.roles import UserPermissions
from cmk.gui.watolib.config_domain_name import (
    config_variable_registry,
    ConfigVariable,
    GlobalSettingsContext,
)
from cmk.gui.watolib.config_domains import ConfigDomainCore
from cmk.livestatus_client import SiteConfigurations
from cmk.rulesets.internal.form_specs import (
    CascadingSingleChoiceExtended,
    ListOfStrings,
    MultipleChoiceExtended,
    SimplePassword,
    SingleChoiceExtended,
    UserSelection,
)
from cmk.rulesets.v1 import form_specs
from cmk.rulesets.v1.form_specs import FormSpec
from cmk.shared_typing import vue_formspec_components as shared_type_defs
from tests.testlib.common.repo import repo_path
from tests.testlib.unit.fake_site import edition as edition_from_env
from tests.testlib.unit.gui.common_fixtures import perform_load_plugins


def make_global_settings_context(edition: Edition) -> GlobalSettingsContext:
    return GlobalSettingsContext(
        target_site_id=SiteId("test"),
        edition_of_local_site=edition,
        site_neutral_log_dir=Path("/tmp"),
        site_neutral_var_dir=Path("/tmp"),
        configured_sites=SiteConfigurations({}),
        configured_graph_timeranges=Config().graph_timeranges,
        folder_choices=lambda: [("", "Main")],
    )


def default_disk_value(config_variable: ConfigVariable, context: GlobalSettingsContext) -> object:
    visitor = get_visitor(
        config_variable.value_model(context),
        VisitorOptions(migrate_values=True, mask_values=False),
    )
    return visitor.to_disk(DEFAULT_VALUE)


def round_trip_disk_value(
    config_variable: ConfigVariable, context: GlobalSettingsContext, value: object
) -> object:
    """The load-and-save-again path of cmk-update-config, see
    _transform_global_config_value in cmk.update_config.plugins.actions.global_settings."""
    return migrate_form_spec_disk_value(config_variable.value_model(context), value)


def gui_save_round_trip_disk_value[T](form_spec: FormSpec[T], value: object) -> object:
    """The unedited GUI save path: the stored value is rendered to the frontend
    (serialize_data_for_frontend, handed to the vue component as asdict, see
    render_form_spec), reported as valid by the live validation
    (validate_value_from_frontend) and submitted back unchanged as JSON
    (parse_and_validate_frontend_data), see cmk.gui.form_specs._utils."""
    rendered = serialize_data_for_frontend(
        form_spec, field_id="test", do_validate=False, value=RawDiskData(value)
    )
    submitted = RawFrontendData(json.loads(json.dumps(asdict(rendered)))["data"])
    assert validate_value_from_frontend(form_spec, submitted) == []
    return parse_and_validate_frontend_data(form_spec, submitted)


@dataclass(frozen=True)
class NoFactoryDefault:
    """The variable has no factory default a unit test could see: its config
    domain either does not define one or derives it from the running site's
    configuration files."""


ENVIRONMENT_DERIVED_DEFAULT_DOMAINS = frozenset({"apache", "rrdcached", "omd"})


@functools.cache
def _core_default_config() -> Mapping[str, object]:
    return get_legacy_default_base_config()


def factory_default_disk_value(config_variable: ConfigVariable) -> object:
    """The value the GUI shows for a variable nobody has ever saved: the
    factory default of the variable's primary config domain. ConfigDomainCore
    asks the site via the get-configuration automation, whose result is the
    legacy default config of cmk.config (see _automation_get_configuration in
    cmk.plugins.checkmk.automations.checkmk); the unit test reads it directly."""
    domain = config_variable.primary_domain()
    if isinstance(domain, ConfigDomainCore):
        return _core_default_config().get(config_variable.ident(), NoFactoryDefault())
    if domain.ident() in ENVIRONMENT_DERIVED_DEFAULT_DOMAINS:
        return NoFactoryDefault()
    return domain.default_globals().get(config_variable.ident(), NoFactoryDefault())


_REUSE_LOWER_EDITION = sentinel("_REUSE_LOWER_EDITION")


@dataclass(frozen=True)
class EditionDependentDefault:
    """A pin or case list whose value differs between editions. Every edition
    reuses the value of the next lower edition (declaration order of Edition:
    community, pro, ultimate, ultimatemt, cloud) unless it spells out its own,
    so a pin states only the editions where the value changes. community is
    the base of the chain and therefore always required."""

    community: object
    pro: object = _REUSE_LOWER_EDITION
    ultimate: object = _REUSE_LOWER_EDITION
    ultimatemt: object = _REUSE_LOWER_EDITION
    cloud: object = _REUSE_LOWER_EDITION

    def for_edition(self, edition: Edition) -> object:
        editions = list(Edition)
        while (value := getattr(self, edition.long)) is _REUSE_LOWER_EDITION:
            edition = editions[editions.index(edition) - 1]
        return value


_DATA_BACKEND_LOGGING = {"general": 30, "schema": 30, "sql": False, "reads": False}
_DATA_BACKEND_LOGGING_OF_ALL_FEATURES = {
    **_DATA_BACKEND_LOGGING,
    "query_log": {"telemetry": False, "synthetic_monitoring_dashboard": False},
}

FACTORY_DEFAULTS_NORMALIZED_BY_LOAD: Mapping[str, object] = {
    "data_backend": EditionDependentDefault(
        community={},
        pro={"logging": _DATA_BACKEND_LOGGING},
        ultimate={
            "features": {"telemetry": "disabled", "synthetic_monitoring_dashboard": "disabled"},
            "logging": _DATA_BACKEND_LOGGING_OF_ALL_FEATURES,
        },
    ),
    "notification_spooling": "local",
    "site_opentelemetry_collector_delta_to_cumulative_processor": {
        "max_stale": 300.0,
        "max_streams": 2**53 - 1,
    },
    "reporting_table_layout": {
        "font_size": 8.0,
        "show_headings": True,
        "hrules": True,
        "vrules": False,
        "rule_width": 0.05,
        "padding": (2.0, 1.0),
        "spacing": (2.0, 0.0),
        "row_shading": {
            "enabled": True,
            "odd": (247 / 255, 247 / 255, 247 / 255),
            "even": (239 / 255, 239 / 255, 239 / 255),
            "heading": (178 / 255, 178 / 255, 178 / 255),
        },
    },
}
"""Factory defaults the GUI load path consciously rewrites: the disk world
allows values the form cannot express, and the form spec's migrate maps them
to the value with the same meaning. The reporting_table_layout row shading
colors are edited as 8-bit RGB integers, so loading snaps the hand-written
factory floats (0.97, 0.94, 0.70) onto the nearest n/255 grid value below,
exactly as the legacy Transform did on every edit. The delta-to-cumulative
max_streams default is the int64 maximum, which exceeds what a JSON number
can represent exactly, so loading clamps it to the largest JSON-safe
integer. Loading the data backend factory default deletes the routing of
the features the edition does not license."""


def validate_disk_value(
    config_variable: ConfigVariable, context: GlobalSettingsContext, value: object
) -> None:
    visitor = get_visitor(
        config_variable.value_model(context),
        VisitorOptions(migrate_values=True, mask_values=False),
    )
    if errors := visitor.validate(RawDiskData(value)):
        raise MKUserError(None, ", ".join(str(e.message) for e in errors))


@dataclass(frozen=True)
class CasePass:
    id: str
    value: object


@dataclass(frozen=True)
class CaseFail:
    id: str
    value: object
    exception: type[BaseException] = MKUserError


@dataclass(frozen=True)
class CaseMigrates:
    """Legacy stored data that the load-and-save-again path must rewrite to the
    current format."""

    id: str
    value: object
    expected: object


@dataclass(frozen=True)
class CaseDirty:
    """Valid stored data that the current value model fails to validate cleanly,
    while the round trip still keeps it unchanged. Expected to become a CasePass
    once the test environment gap named in the case id closes."""

    id: str
    value: object
    exception: type[BaseException]


Case = CasePass | CaseFail | CaseMigrates | CaseDirty


@dataclass(frozen=True)
class DefaultWithOverrides:
    """Resolved in the test body to the variable's default disk value updated
    with the overrides. The default itself cannot be spelled out in the case
    table because it differs between editions."""

    overrides: Mapping[str, object]


@dataclass(frozen=True)
class DefaultWithoutKeys:
    """Resolved in the test body to the variable's default disk value with the
    keys removed."""

    keys: frozenset[str]


def resolve_case_value(
    config_variable: ConfigVariable, context: GlobalSettingsContext, value: object
) -> object:
    if not isinstance(value, DefaultWithOverrides | DefaultWithoutKeys):
        return value
    default = default_disk_value(config_variable, context)
    assert isinstance(default, dict)
    if isinstance(value, DefaultWithoutKeys):
        return {key: v for key, v in default.items() if key not in value.keys}
    return {**default, **value.overrides}


# Self signed test CA, valid until 2126.
CA_PEM = """-----BEGIN CERTIFICATE-----
MIIBezCCASGgAwIBAgIUDIcyg85XfQmA4RzNHo/JfB+j5AowCgYIKoZIzj0EAwIw
EjEQMA4GA1UEAwwHVGVzdCBDQTAgFw0yNjA4MTkwODI0MThaGA8yMTI2MDcyNjA4
MjQxOFowEjEQMA4GA1UEAwwHVGVzdCBDQTBZMBMGByqGSM49AgEGCCqGSM49AwEH
A0IABI4UJNAiwjKWK6rW3XnWnFdGTyBbDfIaZpXLqDrvEsx+pqhL0ShCE9FB1JjN
R2FHJXvxUztuLzXEZab8JkABfB2jUzBRMB0GA1UdDgQWBBSyGh6qYtVZJjGg7GSz
QVGa3DJkpjAfBgNVHSMEGDAWgBSyGh6qYtVZJjGg7GSzQVGa3DJkpjAPBgNVHRMB
Af8EBTADAQH/MAoGCCqGSM49BAMCA0gAMEUCIFiWceF954tCCPqV2KEJ6LMNl+Zb
W6UwWFko7ZZvNwLYAiEAyTjDYETA0XhtxzcXKyzGECbeZUHbZpYz2xJpZGuAzKw=
-----END CERTIFICATE-----
"""

_STORED_API_KEY = ("cmk_postprocessed", "stored_password", ("my_key", ""))
_VALID_PROVIDER_OPTIONS = {
    "model": "claude-opus-5",
    "credential": _STORED_API_KEY,
    "prompt_cache": "five_minutes",
    "rounds_per_turn": 50,
    "output_tokens_per_reply": 32768,
    "compaction_percentage": 80.0,
}

CHECKBOX_CASES: list[Case] = [
    CasePass("enabled", True),
    CasePass("disabled", False),
    CaseFail("not-a-bool", 1),
]

MIN_ONE_INTEGER_CASES: list[Case] = [
    CasePass("configured", 10),
    CaseFail("below-minimum", 0),
    CaseFail("not-an-int", "10"),
]

MIN_ONE_AGE_CASES: list[Case] = [
    CasePass("configured", 120),
    CaseFail("below-minimum", 0),
    CaseFail("not-an-int", "2m"),
]

MIN_ONE_FLOAT_CASES: list[Case] = [
    CasePass("configured", 4.0),
    CaseFail("below-minimum", 0.5),
    CaseFail("not-a-float", "4"),
]

OPTIONAL_MIN_ONE_INTEGER_CASES: list[Case] = [
    CasePass("disabled", None),
    CasePass("configured", 60),
    CaseFail("below-minimum", 0),
]

UNBOUNDED_INTEGER_CASES: list[Case] = [
    CasePass("configured", 30),
    CaseFail("not-an-int", "30"),
]

UNBOUNDED_AGE_CASES: list[Case] = [
    CasePass("configured", 30),
    CaseFail("not-an-int", "30s"),
]

UNBOUNDED_TIME_SPAN_CASES: list[Case] = [
    CasePass("configured", 30.0),
    CaseMigrates("legacy-int-seconds", 30, 30.0),
    CaseFail("not-a-number", "30s"),
]


def choice_cases(configured: object, not_a_choice: object) -> list[Case]:
    return [
        CasePass("configured", configured),
        CaseFail("not-a-choice", not_a_choice),
    ]


def local_midnight(year: int, month: int, day: int) -> float:
    """Date form fields serialize timestamps as local dates, so only local-midnight
    timestamps survive a GUI save round trip regardless of the test environment's
    timezone."""
    return datetime.datetime(year, month, day).timestamp()


CLOUD_EXCLUSIVE_VARIABLES = frozenset({"enable_ai_explanations"})


SCALAR_VALUE_MODELS: frozenset[type] = frozenset(
    {
        form_specs.BooleanChoice,
        form_specs.DataSize,
        form_specs.Float,
        form_specs.Integer,
        form_specs.MultilineText,
        form_specs.Percentage,
        form_specs.SingleChoice,
        form_specs.String,
        form_specs.TimeSpan,
        SingleChoiceExtended,
    }
)


def is_scalar_value_model(value_model: object) -> bool:
    """Whether the value model is a leaf widget whose own default never takes
    effect because the default config always wins, unlike composite value
    models, which surface their embedded defaults when a sub-form is activated.
    A TransformDataForLegacyFormatOrRecomposeFunction only adapts the disk
    format, so it is classified by the form spec it wraps.
    """
    if isinstance(value_model, TransformDataForLegacyFormatOrRecomposeFunction):
        return is_scalar_value_model(value_model.wrapped_form_spec)
    return type(value_model) in SCALAR_VALUE_MODELS


@dataclass(frozen=True)
class NoSaveableDefault:
    """The (sub-)form has no saveable default (e.g. an InputHint field or a
    Password): the GUI forces the user to fill it in before saving. Usable as
    a reveal pin and as a whole-variable DEFAULT_DISK_VALUES pin."""


@dataclass(frozen=True)
class UnstableDefault:
    """The revealed default depends on the environment (host name, random
    secret, current time): only its presence is pinned, not its value."""


@dataclass(frozen=True)
class AbsentDefault:
    """The reveal point does not exist in this edition (used inside
    EditionDependentDefault)."""


_ABSENT_PATH = sentinel("_ABSENT_PATH")


def revealed_defaults_mismatches(
    computed: Mapping[str, object], pinned: Mapping[str, object]
) -> dict[str, tuple[object, object]]:
    """The reveal paths whose computed default their pin does not accept,
    mapped to (pin, computed value); _ABSENT_PATH means the path does not
    exist on that side."""

    def accepts(pin: object, value: object) -> bool:
        match pin:
            case AbsentDefault():
                return value is _ABSENT_PATH
            case UnstableDefault():
                return value is not _ABSENT_PATH
            case _:
                return value is not _ABSENT_PATH and value == pin

    return {
        path: (pin, value)
        for path in set(computed) | set(pinned)
        if not accepts(
            pin := pinned.get(path, AbsentDefault()), value := computed.get(path, _ABSENT_PATH)
        )
    }


def collect_revealed_defaults(value_model: FormSpec[Any]) -> dict[str, object]:
    """The defaults the GUI reveals on interaction, keyed by reveal path.

    A reveal point is a sub-form whose default is not part of the stored value
    but surfaces through a GUI interaction: clicking "Add element" on a list
    for example. The test pins the revealed defaults to detect regressions in
    the GUI. Path segments name the chain of interactions: an optional
    dictionary element by its key, ``[add]`` for the row a list's add-element
    button inserts, ``[enable]`` for an activated optional choice, a cascading
    alternative by its name, ``[choice N]`` for element N of a legacy
    Alternative (its elements have no names) and tuple elements by index."""
    revealed: dict[str, object] = {}
    _walk_form_spec(value_model, "", revealed)
    return revealed


def _join_key(path: str, key: str) -> str:
    return f"{path}.{key}" if path else key


def _resolve_lazy_form_spec(spec: FormSpec[Any] | Callable[[], FormSpec[Any]]) -> FormSpec[Any]:
    return spec if isinstance(spec, FormSpec) else spec()


def _resolve_parameter_form(element: form_specs.DictElement[Any]) -> FormSpec[Any]:
    return _resolve_lazy_form_spec(element.parameter_form)


def _form_spec_revealed_default(spec: FormSpec[Any]) -> object:
    visitor = get_visitor(spec, VisitorOptions(migrate_values=True, mask_values=False))
    try:
        return visitor.to_disk(DEFAULT_VALUE)
    except MKGeneralException:
        return _partial_revealed_default(spec)


def _partial_revealed_default(spec: FormSpec[Any]) -> object:
    """A composite whose default is not saveable as a whole (some field is an
    InputHint) still prefills its other fields: pin those individually."""
    if isinstance(spec, form_specs.Dictionary):
        return {
            key: _form_spec_revealed_default(_resolve_parameter_form(element))
            for key, element in spec.elements.items()
            if element.required
        }
    if isinstance(spec, FormSpecTuple):
        return tuple(_form_spec_revealed_default(element) for element in spec.elements)
    return NoSaveableDefault()


def _contains_no_saveable_default(value: object) -> bool:
    match value:
        case NoSaveableDefault():
            return True
        case dict():
            return any(_contains_no_saveable_default(v) for v in value.values())
        case tuple() | list():
            return any(_contains_no_saveable_default(v) for v in value)
        case _:
            return False


def _added_list_element_disk_value(spec: form_specs.List[Any]) -> object:
    """What actually lands on disk when the user clicks "Add element" and
    saves: the frontend clones the vue spec's element_default_value verbatim."""
    list_visitor = get_visitor(spec, VisitorOptions(migrate_values=True, mask_values=False))
    vue_spec, _vue_value = list_visitor.to_vue(RawDiskData([]))
    assert isinstance(vue_spec, shared_type_defs.List)
    frontend_value = json.loads(json.dumps(vue_spec.element_default_value))
    element_visitor = get_visitor(
        spec.element_template, VisitorOptions(migrate_values=True, mask_values=False)
    )
    return element_visitor.to_disk(RawFrontendData(frontend_value))


def _list_unique_selection_template(spec: ListUniqueSelection[Any]) -> FormSpec[Any]:
    assert spec.single_choice_type is form_specs.SingleChoice
    return SingleChoiceExtended(
        elements=[
            element.parameter_form
            for element in spec.elements
            if isinstance(element, UniqueSingleChoiceElement)
        ],
        prefill=spec.single_choice_prefill,
    )


_FORM_SPEC_LEAVES = (
    form_specs.BooleanChoice,
    form_specs.DataSize,
    form_specs.FileUpload,
    form_specs.FixedValue,
    form_specs.Float,
    form_specs.Integer,
    form_specs.MonitoredHost,
    form_specs.MultilineText,
    form_specs.MultipleChoice,
    form_specs.Password,
    form_specs.Percentage,
    form_specs.RegularExpression,
    form_specs.SingleChoice,
    form_specs.String,
    form_specs.TimeSpan,
    ConditionChoices,
    DatePicker,
    Labels,
    MultipleChoiceExtended,
    PasswordStorePassword,
    SimplePassword,
    SingleChoiceExtended,
    TimePicker,
    UserSelection,
)


def _walk_form_spec(spec: FormSpec[Any], path: str, revealed: dict[str, object]) -> None:
    if isinstance(spec, TransformDataForLegacyFormatOrRecomposeFunction):
        _walk_form_spec(_resolve_lazy_form_spec(spec.wrapped_form_spec), path, revealed)
    elif isinstance(spec, LegacyValueSpec):
        _walk_legacy_valuespec(spec.valuespec, path, revealed)
    elif isinstance(spec, form_specs.Dictionary):
        for key, dict_element in spec.elements.items():
            element_path = _join_key(path, key)
            parameter_form = _resolve_parameter_form(dict_element)
            if not dict_element.required:
                revealed[element_path] = _form_spec_revealed_default(parameter_form)
            _walk_form_spec(parameter_form, element_path, revealed)
    elif isinstance(spec, form_specs.List):
        template_path = f"{path}[add]"
        template_default = _form_spec_revealed_default(spec.element_template)
        revealed[template_path] = template_default
        if not _contains_no_saveable_default(template_default):
            assert _added_list_element_disk_value(spec) == template_default, template_path
        _walk_form_spec(spec.element_template, template_path, revealed)
    elif isinstance(spec, ListUniqueSelection):
        revealed[f"{path}[add]"] = _form_spec_revealed_default(
            _list_unique_selection_template(spec)
        )
    elif isinstance(spec, ListOfStrings):
        template_path = f"{path}[add]"
        revealed[template_path] = _form_spec_revealed_default(spec.string_spec)
        _walk_form_spec(spec.string_spec, template_path, revealed)
    elif isinstance(spec, form_specs.CascadingSingleChoice | CascadingSingleChoiceExtended):
        for choice_element in spec.elements() if callable(spec.elements) else spec.elements:
            element_path = _join_key(path, choice_element.name)
            revealed[element_path] = _form_spec_revealed_default(choice_element.parameter_form)
            _walk_form_spec(choice_element.parameter_form, element_path, revealed)
    elif isinstance(spec, OptionalChoice):
        parameter_path = f"{path}[enable]"
        revealed[parameter_path] = _form_spec_revealed_default(spec.parameter_form)
        _walk_form_spec(spec.parameter_form, parameter_path, revealed)
    elif isinstance(spec, FormSpecTuple):
        for index, tuple_element in enumerate(spec.elements):
            _walk_form_spec(tuple_element, _join_key(path, str(index)), revealed)
    elif isinstance(spec, _FORM_SPEC_LEAVES):
        pass
    else:
        raise NotImplementedError(f"unhandled form spec {type(spec).__name__} at path {path!r}")


def _legacy_revealed_default(vs: valuespec.ValueSpec[Any]) -> object:
    try:
        return vs.default_value()
    except Exception:
        return NoSaveableDefault()


def _walk_legacy_valuespec(vs: object, path: str, revealed: dict[str, object]) -> None:
    """Only reached through LegacyValueSpec elements inside a FormSpec (e.g. the
    IconSelector of user_icons_and_actions). Delete this walker and
    _legacy_revealed_default once the last of those is ported."""
    if isinstance(vs, valuespec.Transform | valuespec.Foldable):
        _walk_legacy_valuespec(vs._valuespec, path, revealed)  # noqa: SLF001
    elif isinstance(vs, valuespec.Dictionary):
        for key, element_vs in vs._get_elements():  # noqa: SLF001
            element_path = _join_key(path, key)
            if vs._optional_keys and key not in vs._required_keys:  # noqa: SLF001
                revealed[element_path] = _legacy_revealed_default(element_vs)
            _walk_legacy_valuespec(element_vs, element_path, revealed)
    elif isinstance(vs, valuespec.ListOf | valuespec.ListOfStrings):
        template_path = f"{path}[add]"
        revealed[template_path] = _legacy_revealed_default(vs._valuespec)  # noqa: SLF001
        _walk_legacy_valuespec(vs._valuespec, template_path, revealed)  # noqa: SLF001
    elif isinstance(vs, valuespec.CascadingDropdown):
        for ident, _title, sub_vs in vs.choices():
            if sub_vs is None:
                continue
            element_path = _join_key(path, str(ident))
            revealed[element_path] = _legacy_revealed_default(sub_vs)
            _walk_legacy_valuespec(sub_vs, element_path, revealed)
    elif isinstance(vs, valuespec.Optional):
        parameter_path = f"{path}[enable]"
        revealed[parameter_path] = _legacy_revealed_default(vs._valuespec)  # noqa: SLF001
        _walk_legacy_valuespec(vs._valuespec, parameter_path, revealed)  # noqa: SLF001
    elif isinstance(vs, valuespec.Alternative):
        # An Alternative renders the alternative its own default value matches
        # with that value, and every other one with the alternative's own
        # default (see render_input in cmk.gui.valuespec), so the pins have to
        # follow suit to state what the user sees.
        alternative_default = _legacy_revealed_default(vs)
        matching_vs = (
            None
            if isinstance(alternative_default, NoSaveableDefault)
            else vs._matching_alternative(alternative_default)  # noqa: SLF001
        )
        for index, element_vs in enumerate(vs._elements):  # noqa: SLF001
            element_path = _join_key(path, f"[choice {index}]")
            revealed[element_path] = (
                alternative_default
                if element_vs is matching_vs
                else _legacy_revealed_default(element_vs)
            )
            _walk_legacy_valuespec(element_vs, element_path, revealed)
    elif isinstance(vs, valuespec.Tuple):
        for index, element_vs in enumerate(vs._elements):  # noqa: SLF001
            _walk_legacy_valuespec(element_vs, _join_key(path, str(index)), revealed)


REVEALED_DEFAULTS: Mapping[str, Mapping[str, object]] = {
    "actions": {
        "[add]": {
            "action": NoSaveableDefault(),
            "disabled": False,
            "hidden": False,
            "id": NoSaveableDefault(),
            "title": NoSaveableDefault(),
        },
        "[add].action.email": {
            "body": "",
            "subject": NoSaveableDefault(),
            "to": NoSaveableDefault(),
        },
        "[add].action.script": {"script": ""},
    },
    "adhoc_downtime": {
        "[enable]": {"comment": NoSaveableDefault(), "duration": 60},
    },
    "agent_bakery_logging": {
        "[enable]": 30,
    },
    "agent_deployment_central": {
        "automation_user": NoSaveableDefault(),
        "central_url": NoSaveableDefault(),
    },
    "agent_deployment_host_selection": {
        "match_exclude_hosts": [],
        "match_exclude_hosts[add]": NoSaveableDefault(),
        "match_folders": [],
        "match_folders[add]": "",
        "match_hostgroups": [],
        "match_hostlabels": NoSaveableDefault(),
        "match_hosts": [],
        "match_hosts[add]": NoSaveableDefault(),
        "match_hosttags": NoSaveableDefault(),
        "match_site": [],
    },
    "agent_deployment_remote": {
        "certificates": [],
        # An added row starts out empty, which is not a valid certificate.
        "certificates[add]": NoSaveableDefault(),
        "remote_url": NoSaveableDefault(),
    },
    "ai_control_plane_provider": {
        "none": None,
        "anthropic": {
            "model": NoSaveableDefault(),
            "credential": NoSaveableDefault(),
            "prompt_cache": "five_minutes",
            "rounds_per_turn": 10,
            "output_tokens_per_reply": 32768,
            "compaction_percentage": 80.0,
        },
        "anthropic.base_url": NoSaveableDefault(),
        "anthropic.context_window_tokens": NoSaveableDefault(),
        "openai": {
            "model": NoSaveableDefault(),
            "credential": NoSaveableDefault(),
            "prompt_cache": "five_minutes",
            "rounds_per_turn": 10,
            "output_tokens_per_reply": 32768,
            "compaction_percentage": 80.0,
        },
        "openai.base_url": NoSaveableDefault(),
        "openai.context_window_tokens": NoSaveableDefault(),
        "checkmk_ai_router": None,
    },
    "auth_by_http_header": {
        "[enable]": "X-Remote-User",
    },
    "automatic_crash_report_upload": {
        # The prefill is the logged-in user's address. The suite's admin is
        # synthetic and has no userdb record, so there is no address.
        "[enable]": "",
    },
    "builtin_icon_visibility": {
        "[add]": (NoSaveableDefault(), {}),
        "[add].1.sort_index": 0,
        "[add].1.toplevel": True,
    },
    "bulk_discovery_default_settings": {
        "mode.custom": {
            "add_new_services": False,
            "remove_vanished_services": False,
            "update_changed_service_labels": False,
            "update_changed_service_parameters": False,
            "update_host_labels": False,
        },
        "mode.update_everything": True,
    },
    "cmc_config_multiprocessing": {
        "limit_workers": 1,
    },
    "cmc_graphite": {
        "[add]": {"host": "127.0.0.1", "mangling": False, "port": 2003, "prefix": ""},
    },
    "cmc_real_time_checks": {
        "[enable]": {"port": 6559},
    },
    "cmc_smartping_tuning": {
        "throttling": (10, 1000),
    },
    "cmc_statehist_cache": {
        "[enable]": {"horizon": 63072000, "max_core_downtime": 30},
        "[enable].tarpit": 0,
    },
    "custom_service_attributes": {
        "[add]": {
            "ident": NoSaveableDefault(),
            "title": NoSaveableDefault(),
            "type": "TextAscii",
        },
    },
    "default_user_profile": {},
    "diskspace_cleanup": {
        "cleanup_abandoned_host_files": 2592000,
        "max_file_age": 31536000,
        "min_free_bytes": (NoSaveableDefault(), 2592000),
    },
    "graph_timeranges": {
        "[add]": {"duration": NoSaveableDefault(), "title": NoSaveableDefault()},
    },
    "hostname_translation": {
        "case": None,
        "drop_domain": True,
        "mapping": [],
        "mapping[add]": (NoSaveableDefault(), NoSaveableDefault()),
        "regex": [],
        "regex[add]": (NoSaveableDefault(), NoSaveableDefault()),
    },
    "http_proxies": {
        "[add]": {
            "ident": NoSaveableDefault(),
            "proxy_config": {
                "port": NoSaveableDefault(),
                "proxy_server_name": NoSaveableDefault(),
                "scheme": "http",
            },
            "title": NoSaveableDefault(),
        },
        "[add].proxy_config.auth": UnstableDefault(),
    },
    "inventory_check_interval": {
        "[enable]": 720,
    },
    "inventory_cleanup": {
        "default.alternative_defaults": {
            "file_age": 34560000,
            "number_of_history_entries": 100,
            "strategy": "and",
        },
        "default.alternative_no_defaults": None,
        "for_hosts[add]": {"parameters": ("file_age", 34560000), "regex_or_explicit": []},
        "for_hosts[add].parameters.combined": {
            "file_age": 34560000,
            "number_of_history_entries": 100,
            "strategy": "and",
        },
        "for_hosts[add].parameters.file_age": 34560000,
        "for_hosts[add].parameters.number_of_history_entries": 100,
        "for_hosts[add].regex_or_explicit[add]": NoSaveableDefault(),
        "for_hosts[add].regex_or_explicit[add].alternative_explicit": NoSaveableDefault(),
        "for_hosts[add].regex_or_explicit[add].alternative_regex": NoSaveableDefault(),
    },
    "ldap_quarantine_period": {
        "[enable]": 2592000,
    },
    "lock_on_logon_failures": {
        "[enable]": 1,
    },
    "login_screen": {
        "footer_links": [],
        "footer_links[add]": (NoSaveableDefault(), NoSaveableDefault(), "_blank"),
        "hide_version": True,
        "login_message": NoSaveableDefault(),
    },
    "maps_connections": {
        # The revealed socket path is prefilled from $OMD_ROOT, so every value
        # carrying it is environment-dependent.
        "[add]": UnstableDefault(),
        "[add].type.livestatus": UnstableDefault(),
        "[add].type.livestatus.target.local": None,
        "[add].type.livestatus.target.socket": UnstableDefault(),
        "[add].type.livestatus.checkmk_url": NoSaveableDefault(),
        "[add].type.livestatus.metric_history.livestatus": None,
        # The automation secret is a freshly generated explicit-password id.
        "[add].type.livestatus.metric_history.rest_api": UnstableDefault(),
        "[add].type.livestatus.target.tcp": {
            "host": NoSaveableDefault(),
            "port": 6557,
            "tls": True,
            "tls_verify": True,
        },
    },
    "maps_map_defaults": {
        "default_map_type.flow": None,
        "default_map_type.foldertree": None,
        "default_map_type.presentation": None,
        "default_map_type.radar": None,
        "default_map_type.static": None,
        "default_map_type.geo": {},
        "default_map_type.geo.tile_url": NoSaveableDefault(),
    },
    "maps_object_defaults": {
        "context_template": NoSaveableDefault(),
        "hover_template": NoSaveableDefault(),
        "label_template": NoSaveableDefault(),
        "label_visibility": "always",
        "labels.hidden": None,
        "labels.shown": {"size": 11},
        "labels.shown.background": ("transparent", None),
        "labels.shown.background.color": "#000000",
        "labels.shown.background.transparent": None,
        "labels.shown.color": "#ffffff",
    },
    "data_backend": {
        "local_instance": {
            "https_port": 27909,
            "relative_memory_limit_percentage": 50.0,
            "tls_port": 25720,
        },
        "local_instance.http_port": 25962,
        "local_instance.central_access": {
            "address": NoSaveableDefault(),
            "address_reachable_by_central": NoSaveableDefault(),
        },
    },
    "mkeventd_notify_remotehost": {
        "[enable]": "",
    },
    "mkeventd_service_levels": {
        "[add]": (0, ""),
    },
    "notification_fallback_email": {
        "[enable]": NoSaveableDefault(),
    },
    "notification_fallback_format": {
        "asciimail": {},
        "asciimail.bulk_sort_order": "newest_first",
        "asciimail.common_body": "Host:     $HOSTNAME$\nAlias:    $HOSTALIAS$\nAddress:  $HOSTADDRESS$\n",
        "asciimail.disable_multiplexing": True,
        "asciimail.from": {},
        "asciimail.from.address": NoSaveableDefault(),
        "asciimail.from.display_name": NoSaveableDefault(),
        "asciimail.host_body": "Event:    $EVENT_TXT$\nOutput:   $HOSTOUTPUT$\nPerfdata: $HOSTPERFDATA$\n$LONGHOSTOUTPUT$\n",
        "asciimail.host_subject": "Checkmk: $HOSTNAME$ - $EVENT_TXT$",
        "asciimail.reply_to": {},
        "asciimail.reply_to.address": NoSaveableDefault(),
        "asciimail.reply_to.display_name": NoSaveableDefault(),
        "asciimail.service_body": "Service:  $SERVICEDESC$\nEvent:    $EVENT_TXT$\nOutput:   $SERVICEOUTPUT$\nPerfdata: $SERVICEPERFDATA$\n$LONGSERVICEOUTPUT$\n",
        "asciimail.service_subject": "Checkmk: $HOSTNAME$/$SERVICEDESC$ $EVENT_TXT$",
        "mail": {},
        "mail.bulk_sort_order": "newest_first",
        "mail.contact_groups": True,
        "mail.disable_multiplexing": True,
        "mail.elements": ["abstime", "graph", "longoutput"],
        "mail.from": {},
        "mail.from.address": NoSaveableDefault(),
        "mail.from.display_name": NoSaveableDefault(),
        "mail.graphs_per_notification": 5,
        "mail.host_labels": True,
        "mail.host_subject": "Checkmk: $HOSTNAME$ - $EVENT_TXT$",
        "mail.host_tags": True,
        "mail.insert_html_section": "<HTMLTAG>CONTENT</HTMLTAG>",
        "mail.notification_rule": True,
        "mail.notifications_with_graphs": 5,
        "mail.reply_to": {},
        "mail.reply_to.address": NoSaveableDefault(),
        "mail.reply_to.display_name": NoSaveableDefault(),
        "mail.service_subject": "Checkmk: $HOSTNAME$/$SERVICEDESC$ $EVENT_TXT$",
        "mail.smtp": EditionDependentDefault(
            community=AbsentDefault(), pro={"port": 25, "smarthosts": []}
        ),
        "mail.smtp.auth": EditionDependentDefault(
            community=AbsentDefault(),
            pro={
                "method": "plaintext",
                "password": NoSaveableDefault(),
                "user": NoSaveableDefault(),
            },
        ),
        "mail.smtp.encryption": EditionDependentDefault(community=AbsentDefault(), pro="ssl_tls"),
        "mail.smtp.smarthosts[add]": EditionDependentDefault(
            community=AbsentDefault(), pro=NoSaveableDefault()
        ),
        "mail.svc_labels": True,
        "mail.url_prefix": ("automatic_http", None),
        "mail.url_prefix.automatic_http": None,
        "mail.url_prefix.automatic_https": None,
        "mail.url_prefix.manual": UnstableDefault(),
    },
    "notification_spooler_config": {
        "concurrency[add]": ("mail", {"process_count": 1, "retries": 3}),
        "concurrency[add].1.timeout": 60,
        "forwarding_process_count": 1,
        "incoming": {
            "authentication": "tls_authenticated",
            "encryption": "encrypted",
            "heartbeat_interval": 10,
            "listen_port": 6555,
        },
        "outgoing[add]": {
            "address": NoSaveableDefault(),
            "cooldown": 20,
            "encryption": "encrypted",
            "heartbeat_interval": 10,
            "heartbeat_timeout": 3,
            "port": 6555,
        },
    },
    "password_policy": {
        "max_age": 31536000,
        "min_length": 12,
        "num_groups": 1,
        "wordlist_check": True,
    },
    "product_usage_analytics": {
        "proxy_setting.environment": "environment",
        "proxy_setting.global": NoSaveableDefault(),
        "proxy_setting.no_proxy": None,
        "proxy_setting.url": {
            "port": NoSaveableDefault(),
            "proxy_server_name": NoSaveableDefault(),
            "scheme": "http",
        },
        "proxy_setting.url.auth": UnstableDefault(),
    },
    "profiling_options": {
        "max_age_days": 1,
    },
    "quicksearch_search_order": {
        "[add]": ("menu", "continue"),
    },
    "remote_status": {
        "[enable]": (6558, False, None),
        "[enable].2[enable]": [],
        "[enable].2[enable][add]": NoSaveableDefault(),
    },
    "replication": {
        "[enable]": {
            "connect_timeout": 10,
            "interval": 10,
            "master": (NoSaveableDefault(), 6558),
        },
        "[enable].disabled": True,
        "[enable].fallback": 60,
        "[enable].logging": True,
        "[enable].takeover": 30,
    },
    "reporting_email_options": {
        "body": "Scheduled Checkmk Report $TITLE$.\n",
        "filename": "report-$DATE$.pdf",
        "from": "",
        "reply_to": "",
        "subject": "Checkmk $PERIODNAME$ '$TITLE$'",
    },
    "reporting_graph_layout": {
        "vertical_axis_width.explicit": 40.0,
        "vertical_axis_width.fixed": True,
    },
    "reporting_pagesize": {
        "a3": True,
        "a4": True,
        "a5": True,
        "custom": (210.0, 297.0),
        "executive": True,
        "folio": True,
        "legal": True,
        "letter": True,
        "size_10x14": True,
        "statement": True,
        "tabloid": True,
    },
    "reporting_rangespec": {
        "age": 0,
        "date": UnstableDefault(),
        "time": UnstableDefault(),
        "d0": True,
        "d1": True,
        "d7": True,
        "d8": True,
        "fwd0": True,
        "fwd1": True,
        "lwd0": True,
        "lwd1": True,
        "last_3600": True,
        "last_14400": True,
        "last_90000": True,
        "last_691200": True,
        "last_3024000": True,
        "last_34560000": True,
        "m0": True,
        "m1": True,
        "w0": True,
        "w1": True,
        "w2": True,
        "y0": True,
        "y1": True,
    },
    "service_view_grouping": {
        "[add]": {
            "min_items": 2,
            "pattern": NoSaveableDefault(),
            "title": NoSaveableDefault(),
        },
    },
    "session_mgmt": {
        "max_duration": {"enforce_reauth": 86400},
        "max_duration.enforce_reauth_warning_threshold": 900,
        "user_idle_timeout": 5400,
    },
    "sidebar_notify_interval": {
        "[enable]": 10.0,
    },
    "single_user_session": {
        "[enable]": 60,
    },
    "site_livestatus_tcp": {
        "[enable]": {
            "instances": 500,
            "only_from": ["0.0.0.0", "::/0"],
            "per_source": 250,
            "port": 6557,
        },
        "[enable].only_from[add]": NoSaveableDefault(),
        "[enable].tls": True,
    },
    "site_mkeventd": {
        "[enable]": [],
    },
    "site_opentelemetry_collector_memory_limit": {
        "limit.absolute": {"limit": NoSaveableDefault(), "spike_limit": NoSaveableDefault()},
        "limit.relative": {"limit": 80, "spike_limit": 20},
    },
    "site_subject_alternative_names": {
        "[add]": NoSaveableDefault(),
    },
    "site_trace_receive": {
        "[enable]": {"address": "[::1]", "port": 4317},
    },
    "site_trace_send": {
        "local_site": True,
        "no_tracing": True,
        "other_collector": {"url": NoSaveableDefault()},
    },
    "snmp_credentials": {
        "[add]": {"credentials": NoSaveableDefault(), "description": ""},
        "[add].credentials.community": NoSaveableDefault(),
        "[add].credentials.snmpv3_noAuthNoPriv": ("noAuthNoPriv", NoSaveableDefault()),
        "[add].credentials.snmpv3_authNoPriv": (
            "authNoPriv",
            "md5",
            NoSaveableDefault(),
            NoSaveableDefault(),
        ),
        "[add].credentials.snmpv3_authPriv": (
            "authPriv",
            "md5",
            NoSaveableDefault(),
            NoSaveableDefault(),
            "DES",
            NoSaveableDefault(),
        ),
        "[add].engine_ids": [],
        "[add].engine_ids[add]": NoSaveableDefault(),
    },
    "translate_snmptraps": {
        "no_translation": True,
        "translate": {},
        "translate.add_description": True,
    },
    "trusted_certificate_authorities": {
        # An added row starts out empty, which is not a valid certificate.
        "trusted_cas[add]": NoSaveableDefault(),
    },
    "user_downtime_timeranges": {
        "[add]": {"end": 86400, "title": NoSaveableDefault()},
        "[add].end.duration": 86400,
        "[add].end.until": "next_day",
    },
    "user_icons_and_actions": {
        "[add]": {"id": NoSaveableDefault(), "icon": None},
        "[add].sort_index": 15,
        "[add].title": NoSaveableDefault(),
        "[add].toplevel": True,
        "[add].url": (NoSaveableDefault(), "_blank"),
    },
    "user_localizations": {
        "[add]": {"original": NoSaveableDefault(), "translation": {}},
        "[add].translation.de": NoSaveableDefault(),
        "[add].translation.en": NoSaveableDefault(),
        "[add].translation.es": NoSaveableDefault(),
        "[add].translation.fr": NoSaveableDefault(),
        "[add].translation.it": NoSaveableDefault(),
        "[add].translation.ja": NoSaveableDefault(),
        "[add].translation.nl": NoSaveableDefault(),
        "[add].translation.pt_PT": NoSaveableDefault(),
        "[add].translation.ro": NoSaveableDefault(),
    },
    "virtual_host_trees": {
        "[add]": {
            "exclude_empty_tag_choices": False,
            "id": NoSaveableDefault(),
            "title": NoSaveableDefault(),
            "tree_spec": [],
        },
        "[add].tree_spec[add]": NoSaveableDefault(),
    },
    "wato_icon_categories": {
        "[add]": (NoSaveableDefault(), NoSaveableDefault()),
    },
}


DEFAULT_DISK_VALUES: Mapping[str, object] = {
    "acknowledge_problems": {
        "ack_sticky": False,
        "ack_persistent": False,
        "ack_notify": True,
        "ack_expire": 3600,
    },
    "actions": [],
    "adhoc_downtime": None,
    "agent_bakery_logging": None,
    "agent_controller_certificates": {"lifetime_in_months": 3},
    "agent_deployment_central": {},
    "agent_deployment_host_selection": {},
    "agent_deployment_remote": {},
    "ai_control_plane_provider": ("none", None),
    "alert_handler_event_types": [],
    "apache_process_tuning": {"number_of_processes": 5},
    "auth_by_http_header": None,
    "automatic_crash_report_upload": None,
    "builtin_icon_visibility": {},
    "bulk_discovery_default_settings": {
        "mode": (
            "update_everything",
            {
                "add_new_services": True,
                "remove_vanished_services": True,
                "update_host_labels": True,
                "update_changed_service_labels": True,
                "update_changed_service_parameters": True,
            },
        ),
        "selection": (True, False, False, False),
        "performance": (True, 10),
        "error_handling": True,
    },
    "cmc_authorization": {"host": 0, "group": 0},
    "cmc_config_multiprocessing": {"use_multiprocessing": False},
    "cmc_flap_settings": (3.0, 5.0, 0.1),
    "cmc_graphite": [],
    "cmc_initial_scheduling": {"burst": 10, "spread_cmk": 1200, "spread_generic": 150},
    "cmc_log_cmk_helpers": {"debug": False},
    "cmc_log_levels": {
        "cmk.alert": 5,
        "cmk.carbon": 5,
        "cmk.core": 5,
        "cmk.downtime": 5,
        "cmk.helper": 5,
        "cmk.livestatus": 5,
        "cmk.notification": 5,
        "cmk.rrd": 5,
        "cmk.influxdb": 5,
        "cmk.smartping": 5,
    },
    "cmc_real_time_checks": None,
    "cmc_smartping_tuning": {"omit_payload": False, "num_sockets": 8, "ignore_rst": False},
    "cmc_statehist_cache": None,
    "custom_service_attributes": {},
    "dcd_log_levels": {"cmk.dcd": 20, "cmk.dcd.web_api": 20},
    "default_bi_layout": {"node_style": "builtin_force", "line_style": "round"},
    "default_user_profile": {"roles": ["user"], "contactgroups": [], "force_authuser": False},
    "diskspace_cleanup": {"cleanup_abandoned_host_files": 2592000},
    "event_limit": {
        "by_host": {"limit": 1000, "action": "stop_overflow_notify"},
        "by_rule": {"limit": 1000, "action": "stop_overflow_notify"},
        "overall": {"limit": 10000, "action": "stop_overflow_notify"},
    },
    "graph_timeranges": [
        {"title": "Last 1 h", "duration": 3600},
        {"title": "Last 4 h", "duration": 14400},
        {"title": "Last 25 h", "duration": 90000},
        {"title": "Last 8 d", "duration": 691200},
        {"title": "Last 35 d", "duration": 3024000},
        {"title": "Last 400 d", "duration": 34560000},
    ],
    "hostname_translation": {},
    "http_proxies": {},
    "inventory_check_interval": None,
    "inventory_cleanup": {
        "for_hosts": [],
        "default": {"strategy": "and", "file_age": 34560000, "number_of_history_entries": 100},
        "abandoned_file_age": 2592000,
    },
    "ldap_quarantine_period": None,
    "liveproxyd_default_connection_params": {
        "channels": 5,
        "heartbeat": (5, 2.0),
        "channel_timeout": 3.0,
        "query_timeout": 120.0,
        "connect_retry": 4.0,
        "cache": True,
    },
    "liveproxyd_log_levels": {"cmk.liveproxyd": 20},
    "lock_on_logon_failures": None,
    "log_level": {
        "cmk.mkeventd": 20,
        "cmk.mkeventd.EventServer": 20,
        "cmk.mkeventd.EventStatus": 20,
        "cmk.mkeventd.StatusServer": 20,
        "cmk.mkeventd.lock": 20,
        "cmk.mkeventd.EventServer.snmp": 20,
    },
    "log_levels": EditionDependentDefault(
        community={
            "cmk.web": 30,
            "cmk.web.auth": 30,
            "cmk.web.ldap": 30,
            "cmk.web.bi.compilation": 30,
            "cmk.automations": 30,
            "cmk.web.ui-job-scheduler": 30,
            "cmk.web.background-job": 30,
            "cmk.web.slow-views": 30,
            "cmk.web.automatic_host_removal": 30,
            "cmk.web.host_relations": 30,
        },
        pro={
            "cmk.web": 30,
            "cmk.web.auth": 30,
            "cmk.web.ldap": 30,
            "cmk.web.bi.compilation": 30,
            "cmk.automations": 30,
            "cmk.web.ui-job-scheduler": 30,
            "cmk.web.background-job": 30,
            "cmk.web.slow-views": 30,
            "cmk.web.automatic_host_removal": 30,
            "cmk.web.host_relations": 30,
            "cmk.web.agent_registration": 30,
            "cmk.web.saml2": 30,
        },
    ),
    "login_screen": {},
    "maps_connections": [],
    "maps_map_defaults": {
        # The site's own connection is the factory default and thereby the only
        # choice, see cmk.maps.shared.defaults.default_connections.
        "default_backend_id": "cmk_NO_SITE",
        "default_map_type": ("static", None),
        "default_render_mode": "default",
    },
    "maps_object_defaults": {
        "view_type": "icon",
        "icon_size": 30,
        "line_style": "plain",
        "url_target": "_blank",
        "labels": ("shown", {"size": 11}),
    },
    "data_backend": EditionDependentDefault(
        community={},
        pro={"logging": _DATA_BACKEND_LOGGING},
        ultimate={
            "features": {"telemetry": "disabled", "synthetic_monitoring_dashboard": "disabled"},
            "logging": _DATA_BACKEND_LOGGING_OF_ALL_FEATURES,
        },
    ),
    "mkeventd_notify_remotehost": None,
    "mkeventd_service_levels": [],
    "notification_fallback_email": "",
    "notification_fallback_format": ("asciimail", {}),
    "notification_spooler_config": {
        "log_level": 20,
        "deferred_cooldown": 1,
        "deferred_force_retransmit": 1,
        "outgoing": [],
        "concurrency": [],
    },
    "ntop_connection": NoSaveableDefault(),
    "password_policy": {},
    "product_usage_analytics": {
        "enabled": "enabled",
        "proxy_setting": ("environment", "environment"),
    },
    "profiling_options": {"enabled": False, "max_count": 100},
    "quicksearch_search_order": [],
    "remote_status": None,
    "replication": None,
    "reporting_email_options": {},
    "reporting_graph_layout": {
        "font_size": 8.0,
        "show_title": True,
        "title_format": ["plain"],
        "show_graph_time": True,
        "show_margin": True,
        "show_legend": True,
        "show_vertical_axis": True,
        "vertical_axis_width": "fixed",
        "show_time_axis": True,
        "fixed_timerange": False,
        "border_width": 0.05,
    },
    "reporting_margins": (10.0, 10.0, 10.0, 10.0),
    "reporting_pagesize": (210.0, 297.0),
    "reporting_rangespec": "fwd0",
    "reporting_table_layout": {
        "font_size": 8.0,
        "show_headings": True,
        "hrules": True,
        "vrules": False,
        "rule_width": 0.05,
        "padding": (2, 0.5),
        "spacing": (4, 1),
        "row_shading": {
            "enabled": False,
            "odd": (0.9686274509803922, 0.9686274509803922, 0.9686274509803922),
            "even": (0.9411764705882353, 0.9411764705882353, 0.9411764705882353),
            "heading": (0.7019607843137254, 0.7019607843137254, 0.7019607843137254),
        },
    },
    "rrdcached_tuning": {"TIMEOUT": 0, "RANDOM_DELAY": 0, "FLUSH_TIMEOUT": 0, "WRITE_THREADS": 1},
    "service_view_grouping": [],
    "oauth_sessions": {
        "grant_lifetime": 31536000,
        "refresh_token_lifetime": 2592000,
        "access_token_lifetime": 172800,
    },
    "session_mgmt": {},
    "sidebar_notify_interval": None,
    "single_user_session": None,
    "site_livestatus_tcp": None,
    "site_mkeventd": None,
    "site_opentelemetry_collector_delta_to_cumulative_processor": {
        "max_stale": 300.0,
        "max_streams": 2**53 - 1,
    },
    "site_opentelemetry_collector_memory_limit": {
        "check_interval": 1.0,
        "limit": ("relative", {"limit": 80, "spike_limit": 20}),
    },
    "site_subject_alternative_names": [],
    "site_trace_receive": None,
    "site_trace_send": "no_tracing",
    "snmp_credentials": [],
    "translate_snmptraps": False,
    "trusted_certificate_authorities": {"use_system_wide_cas": False, "trusted_cas": []},
    "use_new_descriptions_for": {
        "aix_memory": False,
        "barracuda_mailqueues": False,
        "brocade_sys_mem": False,
        "casa_cpu_temp": False,
        "cisco_mem": False,
        "cisco_mem_asa": False,
        "cisco_mem_asa64": False,
        "cmciii_psm_current": False,
        "cmciii_temp": False,
        "cmciii_lcp_airin": False,
        "cmciii_lcp_airout": False,
        "cmciii_lcp_water": False,
        "cmk_inventory": False,
        "db2_mem": False,
        "df": False,
        "df_netapp": False,
        "df_netapp32": False,
        "docker_container_mem": False,
        "enterasys_temp": False,
        "esx_vsphere_datastores": False,
        "esx_vsphere_hostsystem_mem_usage": False,
        "esx_vsphere_hostsystem_mem_usage_cluster": False,
        "etherbox_temp": False,
        "fortigate_memory": False,
        "fortigate_memory_base": False,
        "fortigate_node_memory": False,
        "hr_fs": False,
        "hr_mem": False,
        "http": False,
        "huawei_switch_mem": False,
        "hyperv_vms": False,
        "ibm_svc_mdiskgrp": False,
        "ibm_svc_system": False,
        "ibm_svc_systemstats_cache": False,
        "ibm_svc_systemstats_disk_latency": False,
        "ibm_svc_systemstats_diskio": False,
        "ibm_svc_systemstats_iops": False,
        "innovaphone_mem": False,
        "innovaphone_temp": False,
        "juniper_mem": False,
        "juniper_screenos_mem": False,
        "juniper_trpz_mem": False,
        "liebert_bat_temp": False,
        "logwatch": False,
        "logwatch_groups": False,
        "megaraid_pdisks": False,
        "megaraid_ldisks": False,
        "megaraid_bbu": False,
        "mem_used": False,
        "mem_win": False,
        "mknotifyd": False,
        "mknotifyd_connection": False,
        "mssql_backup": False,
        "mssql_blocked_sessions": False,
        "mssql_counters_cache_hits": False,
        "mssql_counters_file_sizes": False,
        "mssql_counters_locks": False,
        "mssql_counters_locks_per_batch": False,
        "mssql_counters_pageactivity": False,
        "mssql_counters_sqlstats": False,
        "mssql_counters_transactions": False,
        "mssql_databases": False,
        "mssql_datafiles": False,
        "mssql_tablespaces": False,
        "mssql_transactionlogs": False,
        "mssql_versions": False,
        "netapp_ontap_volumes": False,
        "netapp_ontap_snapshots": False,
        "netscaler_mem": False,
        "nullmailer_mailq": False,
        "prism_alerts": False,
        "prism_containers": False,
        "prism_info": False,
        "prism_storage_pools": False,
        "nvidia_temp": False,
        "postfix_mailq": False,
        "ps": False,
        "qmail_stats": False,
        "raritan_emx": False,
        "raritan_pdu_inlet": False,
        "services": False,
        "solaris_mem": False,
        "sophos_memory": False,
        "statgrab_mem": False,
        "tplink_mem": False,
        "ups_bat_temp": False,
        "ups_eaton_environment": False,
        "vms_diskstat_df": False,
        "wmic_process": False,
        "zfsget": False,
    },
    "user_downtime_timeranges": [],
    "user_icons_and_actions": {},
    "user_localizations": {},
    "user_security_notification_duration": {
        "max_duration": 604800,
        "update_existing_duration": False,
    },
    "virtual_host_trees": [],
    "vue_experimental_features": {"rule_render_mode": "frontend"},
    "wato_icon_categories": [],
}


CASES: Mapping[str, list[Case] | EditionDependentDefault] = {
    "acknowledge_problems": [
        CasePass(
            "configured",
            {
                "ack_sticky": True,
                "ack_persistent": False,
                "ack_notify": True,
                "ack_expire": 7200,
            },
        ),
        CaseFail("missing-required-keys", {"ack_sticky": True}),
        CaseFail(
            "expire-below-minimum",
            {
                "ack_sticky": True,
                "ack_persistent": False,
                "ack_notify": True,
                "ack_expire": 30,
            },
        ),
    ],
    "actions": [
        CasePass(
            "email-and-script",
            [
                {
                    "id": "notify_ops",
                    "title": "Notify ops",
                    "disabled": False,
                    "hidden": False,
                    "action": (
                        "email",
                        {"to": "ops@example.com", "subject": "EC event", "body": "$DETAILS$"},
                    ),
                },
                {
                    "id": "restart_svc",
                    "title": "Restart service",
                    "disabled": True,
                    "hidden": True,
                    "action": ("script", {"script": "systemctl restart foo"}),
                },
            ],
        ),
        CaseFail(
            "invalid-action-id",
            [
                {
                    "id": "bad id!",
                    "title": "Bad",
                    "disabled": False,
                    "hidden": False,
                    "action": ("script", {"script": "true"}),
                }
            ],
        ),
        CaseFail("not-a-list", "notify_ops"),
    ],
    "adhoc_downtime": [
        CasePass("disabled", None),
        CasePass("configured", {"duration": 120, "comment": "Deployment"}),
        CaseFail("missing-comment", {"duration": 120}),
        CaseFail("not-a-dict", "2h"),
    ],
    "agent_bakery_logging": [
        CasePass("disabled", None),
        CasePass("configured", 10),
        CaseFail("not-a-log-level", 25),
    ],
    "agent_controller_certificates": [
        CasePass("configured", {"lifetime_in_months": 60}),
        CaseFail("lifetime-not-a-choice", {"lifetime_in_months": 7}),
        CaseFail("missing-required-keys", {}),
    ],
    "agent_deployment_central": [
        CasePass("configured", {"central_url": "https://cmk.example.com/prod/check_mk/"}),
        CaseFail("unknown-key", {"bogus": 1}),
    ],
    "agent_deployment_enabled": CHECKBOX_CASES,
    "agent_deployment_host_selection": [
        CasePass("configured", {"match_hosts": ["web01"], "match_exclude_hosts": ["web02"]}),
        CasePass(
            "tags-and-labels",
            {"match_hosttags": {"agent": "cmk-agent"}, "match_hostlabels": {"env": "prod"}},
        ),
        CaseFail("label-value-not-a-string", {"match_hostlabels": {"env": 1}}),
        CaseFail("not-a-dict", "web01"),
    ],
    "agent_deployment_remote": [
        CasePass("configured", {"remote_url": "https://remote.example.com/site/check_mk/"}),
        CasePass("with-ca", {"certificates": [CA_PEM]}),
        CaseFail("unknown-key", {"bogus": 1}),
        CaseFail("not-a-pem", {"certificates": ["not a pem"]}),
    ],
    "ai_control_plane_instructions": [CasePass("custom", "Dummy instructions.")],
    "ai_control_plane_provider": [
        CasePass("none", ("none", None)),
        CasePass("checkmk_ai_router", ("checkmk_ai_router", None)),
        CasePass(
            "anthropic",
            (
                "anthropic",
                {
                    **_VALID_PROVIDER_OPTIONS,
                    "prompt_cache": "off",
                    "rounds_per_turn": 7,
                    "output_tokens_per_reply": 20000,
                    "context_window_tokens": 200000,
                    "compaction_percentage": 50.0,
                },
            ),
        ),
        CasePass(
            "openai-with-base-url",
            (
                "openai",
                {
                    "model": "gpt-5",
                    "base_url": "https://llm.corp.example/v1",
                    "credential": _STORED_API_KEY,
                    "prompt_cache": "one_hour",
                    "rounds_per_turn": 50,
                    "output_tokens_per_reply": 32768,
                    "compaction_percentage": 80.0,
                },
            ),
        ),
        CaseFail(
            "missing-credential",
            ("anthropic", {k: v for k, v in _VALID_PROVIDER_OPTIONS.items() if k != "credential"}),
        ),
        CaseFail("empty-model", ("anthropic", {**_VALID_PROVIDER_OPTIONS, "model": ""})),
        CaseFail(
            "non-http-base-url",
            ("openai", {**_VALID_PROVIDER_OPTIONS, "base_url": "ftp://x"}),
        ),
        CaseFail(
            "missing-rounds-per-turn",
            (
                "anthropic",
                {k: v for k, v in _VALID_PROVIDER_OPTIONS.items() if k != "rounds_per_turn"},
            ),
        ),
        CaseFail(
            "missing-output-tokens-per-reply",
            (
                "anthropic",
                {
                    k: v
                    for k, v in _VALID_PROVIDER_OPTIONS.items()
                    if k != "output_tokens_per_reply"
                },
            ),
        ),
        CaseFail(
            "rounds-below-minimum", ("anthropic", {**_VALID_PROVIDER_OPTIONS, "rounds_per_turn": 1})
        ),
        CaseFail(
            "tokens-below-minimum",
            ("anthropic", {**_VALID_PROVIDER_OPTIONS, "output_tokens_per_reply": 16383}),
        ),
        CaseFail(
            "explicit-password",
            (
                "anthropic",
                {
                    **_VALID_PROVIDER_OPTIONS,
                    "credential": ("cmk_postprocessed", "explicit_password", ("id", "s3cret")),
                },
            ),
            exception=MKGeneralException,
        ),
        CaseFail(
            "missing-compaction-percentage",
            (
                "anthropic",
                {k: v for k, v in _VALID_PROVIDER_OPTIONS.items() if k != "compaction_percentage"},
            ),
        ),
        CaseFail(
            "compaction-percentage-below-minimum",
            ("anthropic", {**_VALID_PROVIDER_OPTIONS, "compaction_percentage": 0.5}),
        ),
        CaseFail(
            "compaction-percentage-above-maximum",
            ("anthropic", {**_VALID_PROVIDER_OPTIONS, "compaction_percentage": 100.5}),
        ),
        CaseFail(
            "context-window-below-minimum",
            ("anthropic", {**_VALID_PROVIDER_OPTIONS, "context_window_tokens": 0}),
        ),
        CaseFail(
            "missing-prompt-cache",
            (
                "anthropic",
                {k: v for k, v in _VALID_PROVIDER_OPTIONS.items() if k != "prompt_cache"},
            ),
        ),
    ],
    "ai_control_plane_send_usage_data": CHECKBOX_CASES,
    "alert_handler_event_types": [
        CasePass("configured", ["checkresult", "statechange"]),
        CaseMigrates(
            "order-normalized", ["statechange", "checkresult"], ["checkresult", "statechange"]
        ),
        CaseFail("empty-list", []),
        CaseFail("unknown-event-type", ["bogus"]),
    ],
    "alert_handler_timeout": MIN_ONE_AGE_CASES,
    "alert_logging": choice_cases(10, 30),
    "apache_process_tuning": [
        CasePass("configured", {"number_of_processes": 10}),
        CaseFail("below-minimum", {"number_of_processes": 1}),
        CaseFail("not-an-int", {"number_of_processes": "10"}),
    ],
    "apply_bake_revision": CHECKBOX_CASES,
    "archive_orphans": CHECKBOX_CASES,
    "auth_by_http_header": [
        CasePass("disabled", None),
        CasePass("configured", "X-Remote-User"),
        CaseFail("not-a-string", 123),
    ],
    "automatic_crash_report_upload": [
        CasePass("disabled", None),
        CasePass("configured", "admin@example.com"),
        # The address is the toggle, so "enabled without one" must not be storable.
        CaseFail("empty-address", ""),
        CaseFail("not-an-email-address", "not-an-email"),
    ],
    "bake_agents_on_restart": CHECKBOX_CASES,
    "builtin_icon_visibility": [
        CasePass("configured", {"reschedule": {"toplevel": True, "sort_index": 10}}),
        CaseFail("unknown-icon", {"no_such_icon": {"toplevel": True}}),
        CaseFail("not-a-dict", "reschedule"),
    ],
    "bulk_discovery_default_settings": [
        CasePass(
            "configured",
            {
                "mode": (
                    "custom",
                    {
                        "add_new_services": True,
                        "remove_vanished_services": False,
                        "update_host_labels": True,
                        "update_changed_service_labels": False,
                        "update_changed_service_parameters": False,
                    },
                ),
                "selection": (True, False, False, False),
                "performance": (True, 10),
                "error_handling": True,
            },
        ),
        CaseFail("missing-required-keys", {}),
    ],
    "check_mk_perfdata_with_times": CHECKBOX_CASES,
    "cluster_max_cachefile_age": UNBOUNDED_INTEGER_CASES,
    "cmc_authorization": [
        CasePass("configured", {"host": 1, "group": 1}),
        CaseFail("not-a-choice", {"host": 2, "group": 0}),
        CaseFail("missing-required-keys", {}),
    ],
    "cmc_check_helpers": MIN_ONE_INTEGER_CASES,
    "cmc_check_timeout": MIN_ONE_AGE_CASES,
    "cmc_checker_helpers": MIN_ONE_INTEGER_CASES,
    "cmc_config_multiprocessing": [
        CasePass("configured", {"use_multiprocessing": True, "limit_workers": 4}),
        CaseFail("workers-below-minimum", {"use_multiprocessing": True, "limit_workers": 0}),
        CaseFail("missing-required-keys", {}),
    ],
    "cmc_debug_notifications": CHECKBOX_CASES,
    "cmc_dump_core": CHECKBOX_CASES,
    "cmc_fetcher_helpers": MIN_ONE_INTEGER_CASES,
    "cmc_flap_settings": [
        CasePass("configured", (2.0, 6.0, 0.5)),
        CaseFail("wrong-length", (2.0, 6.0)),
        CaseFail("not-a-tuple", 3.0),
    ],
    "cmc_graphite": [
        CasePass(
            "configured",
            [{"host": "graphite.example.com", "port": 2003, "prefix": "cmk", "mangling": True}],
        ),
        CaseFail("missing-required-keys", [{"host": "graphite.example.com"}]),
        CaseFail("not-a-list", "graphite.example.com"),
    ],
    "cmc_import_nagios_state": CHECKBOX_CASES,
    "cmc_initial_scheduling": [
        CasePass("configured", {"burst": 20, "spread_cmk": 600, "spread_generic": 300}),
        CaseFail("missing-required-keys", {}),
    ],
    "cmc_livestatus_lines_per_file": [
        CasePass("configured", 100000),
        CaseFail("below-minimum", 5),
        CaseFail("not-an-int", "many"),
    ],
    "cmc_livestatus_logcache_size": [
        CasePass("configured", 500000),
        CaseFail("below-minimum", -1),
        CaseFail("not-an-int", "500MB"),
    ],
    "cmc_livestatus_threads": MIN_ONE_INTEGER_CASES,
    "cmc_log_cmk_helpers": [
        CasePass("configured", {"debug": True}),
        CaseFail("missing-required-keys", {}),
    ],
    "cmc_log_levels": [
        CasePass("configured", DefaultWithOverrides({"cmk.core": 7})),
        CaseFail("not-a-log-level", DefaultWithOverrides({"cmk.core": 8})),
    ],
    "cmc_log_limit": [
        CasePass("configured", 204800),
        CaseFail("below-minimum", 1024),
        CaseFail("not-an-int", "100KB"),
    ],
    "cmc_log_microtime": CHECKBOX_CASES,
    "cmc_log_rotation_method": choice_cases(3, 9),
    "cmc_log_rrdcreation": choice_cases("terse", "verbose"),
    "cmc_max_response_size": [
        CasePass("configured", 200),
        CaseFail("below-minimum", 5),
        CaseFail("not-an-int", "200MB"),
    ],
    "cmc_pnp_update_delay": UNBOUNDED_AGE_CASES,
    "cmc_pnp_update_on_restart": CHECKBOX_CASES,
    "cmc_real_time_checks": [
        CasePass("disabled", None),
        CasePass("configured", {"port": 6559}),
        CaseMigrates(
            "secret-dropped-on-update",
            {"port": 6559, "secret": "hunter2"},
            {"port": 6559},
        ),
        CaseFail("well-known-port", {"port": 80}),
    ],
    "cmc_real_time_helpers": MIN_ONE_INTEGER_CASES,
    "cmc_smartping_tuning": [
        CasePass("configured", {"omit_payload": True, "num_sockets": 16, "ignore_rst": True}),
        CaseFail(
            "sockets-below-minimum",
            {"omit_payload": False, "num_sockets": 0, "ignore_rst": False},
        ),
        CaseFail("missing-required-keys", {}),
    ],
    "cmc_state_retention_interval": UNBOUNDED_AGE_CASES,
    "cmc_statehist_cache": [
        CasePass("disabled", None),
        CasePass("configured", {"horizon": 86400, "max_core_downtime": 60}),
        CaseFail("horizon-below-minimum", {"horizon": 0, "max_core_downtime": 60}),
    ],
    "cmc_timeperiod_horizon": [
        CasePass("configured", 30),
        CaseFail("below-minimum", 5),
        CaseFail("not-an-int", "30d"),
    ],
    "crash_report_target": [
        CasePass("configured", "support@example.com"),
        CaseFail("not-a-string", 123),
    ],
    "crash_report_url": [
        CasePass("configured", "https://crash.checkmk.com"),
        CasePass("empty", ""),
        CaseFail("unsupported-scheme", "ftp://crash.checkmk.com"),
        CaseFail("scheme-without-host", "http://"),
        CaseFail("not-a-string", 123),
    ],
    "custom_service_attributes": [
        CasePass(
            "configured",
            {"ENV": {"ident": "ENV", "title": "Environment", "type": "TextAscii"}},
        ),
        CaseFail(
            "lowercase-ident",
            {"env": {"ident": "env", "title": "Environment", "type": "TextAscii"}},
        ),
        CaseFail(
            "reserved-internal-ident",
            {"EC_SL": {"ident": "EC_SL", "title": "Service level", "type": "TextAscii"}},
        ),
        CaseFail(
            "duplicate-title",
            {
                "ENV": {"ident": "ENV", "title": "Environment", "type": "TextAscii"},
                "ENV2": {"ident": "ENV2", "title": "Environment", "type": "TextAscii"},
            },
        ),
        CaseFail("not-a-dict", "ENV"),
    ],
    "dcd_activate_changes_timeout": [
        CasePass("configured", 300),
        CaseFail("below-minimum", 1),
        CaseFail("not-an-int", "5m"),
    ],
    "dcd_bulk_discovery_timeout": [
        CasePass("configured", 300),
        CaseFail("below-minimum", 1),
        CaseFail("not-an-int", "5m"),
    ],
    "dcd_log_levels": [
        CasePass("configured", DefaultWithOverrides({"cmk.dcd": 10})),
        CaseFail("not-a-log-level", DefaultWithOverrides({"cmk.dcd": 25})),
    ],
    "dcd_max_activation_delay": UNBOUNDED_AGE_CASES,
    "dcd_max_hosts_per_bulk_discovery": [
        CasePass("configured", 100),
        CaseFail("below-minimum", 1),
        CaseFail("not-an-int", "100"),
    ],
    "dcd_prevent_unwanted_notification": CHECKBOX_CASES,
    "dcd_site_update_interval": MIN_ONE_AGE_CASES,
    "debug": CHECKBOX_CASES,
    "debug_livestatus_queries": CHECKBOX_CASES,
    "debug_rules": CHECKBOX_CASES,
    "default_bi_layout": [
        CasePass("configured", {"node_style": "builtin_hierarchy", "line_style": "straight"}),
        CaseFail("unknown-node-style", {"node_style": "bogus", "line_style": "round"}),
    ],
    "default_dynamic_visual_permission": choice_cases("no", "maybe"),
    "default_language": choice_cases("en", "klingon"),
    "default_monitoring_views": choice_cases("classic", "bogus"),
    "default_temperature_unit": choice_cases("fahrenheit", "kelvin"),
    "default_user_profile": [
        CasePass("configured", {"roles": ["admin"], "contactgroups": [], "force_authuser": False}),
        CaseMigrates(
            "order-normalized",
            {"roles": ["user", "admin"], "contactgroups": [], "force_authuser": False},
            {"roles": ["admin", "user"], "contactgroups": [], "force_authuser": False},
        ),
        CaseMigrates(
            "unknown-role-dropped-silently",
            {"roles": ["no_such_role"], "contactgroups": [], "force_authuser": False},
            {"roles": [], "contactgroups": [], "force_authuser": False},
        ),
        CaseFail("missing-required-keys", {}),
    ],
    "delay_precompile": CHECKBOX_CASES,
    "diskspace_cleanup": [
        CasePass("configured", {"max_file_age": 86400, "cleanup_abandoned_host_files": 7200}),
        CasePass("min-free-bytes", {"min_free_bytes": (1073741824, 3600)}),
        CaseFail("max-file-age-below-minimum", {"max_file_age": 0}),
        CaseFail("unknown-key", {"bogus": 1}),
    ],
    "enable_ai_explanations": choice_cases(False, "yes"),
    "enable_login_via_get": CHECKBOX_CASES,
    "enable_sounds": CHECKBOX_CASES,
    "escape_plugin_output": CHECKBOX_CASES,
    "event_limit": [
        CasePass(
            "configured",
            {
                "by_host": {"limit": 500, "action": "stop"},
                "by_rule": {"limit": 200, "action": "delete_oldest"},
                "overall": {"limit": 5000, "action": "stop_overflow"},
            },
        ),
        CaseFail(
            "unknown-action",
            {
                "by_host": {"limit": 500, "action": "explode"},
                "by_rule": {"limit": 200, "action": "delete_oldest"},
                "overall": {"limit": 5000, "action": "stop_overflow"},
            },
        ),
        CaseFail("missing-required-keys", {"by_host": {"limit": 500, "action": "stop"}}),
    ],
    "eventsocket_queue_len": MIN_ONE_INTEGER_CASES,
    "exp_ai_assistant": CHECKBOX_CASES,
    "exp_prism_phase2": CHECKBOX_CASES,
    "failed_notification_horizon": [
        CasePass("configured", 172800),
        CaseFail("below-minimum", 3600),
        CaseFail("not-an-int", "1d"),
    ],
    "graph_timeranges": [
        CasePass("configured", [{"title": "The last 4 fortnights", "duration": 4838400}]),
        CaseFail("missing-duration", [{"title": "The last 4 fortnights"}]),
        CaseFail("empty", []),
        CaseFail("not-a-list", "4h"),
    ],
    "hard_query_limit": MIN_ONE_INTEGER_CASES,
    "history_lifetime": MIN_ONE_INTEGER_CASES,
    "history_rotation": choice_cases("weekly", "monthly"),
    "hostname_translation": [
        CasePass(
            "configured",
            {
                "drop_domain": True,
                "case": "lower",
                "regex": [("vm_(.*)_prod", "\\1")],
                "mapping": [("host666", "host667")],
            },
        ),
        CaseFail("unknown-case-conversion", {"case": "mixed"}),
        CaseFail("invalid-regex", {"regex": [("(unbalanced", "x")]}),
    ],
    "housekeeping_interval": UNBOUNDED_TIME_SPAN_CASES,
    "http_proxies": [
        CasePass(
            "configured",
            {
                "corp": {
                    "ident": "corp",
                    "title": "Corp proxy",
                    "proxy_config": {
                        "scheme": "http",
                        "proxy_server_name": "proxy.corp.example",
                        "port": 3128,
                    },
                }
            },
        ),
        CasePass(
            "configured-with-stored-password-auth",
            {
                "corp": {
                    "ident": "corp",
                    "title": "Corp proxy",
                    "proxy_config": {
                        "scheme": "http",
                        "proxy_server_name": "proxy.corp.example",
                        "port": 3128,
                        "auth": {
                            "user": "proxyuser",
                            "password": (
                                "cmk_postprocessed",
                                "stored_password",
                                ("proxy_secret", ""),
                            ),
                        },
                    },
                }
            },
        ),
        CasePass(
            "configured-with-explicit-password-auth",
            {
                "corp": {
                    "ident": "corp",
                    "title": "Corp proxy",
                    "proxy_config": {
                        "scheme": "http",
                        "proxy_server_name": "proxy.corp.example",
                        "port": 3128,
                        "auth": {
                            "user": "proxyuser",
                            "password": (
                                "cmk_postprocessed",
                                "explicit_password",
                                ("uuidcc353e13-dda8-43de-9ca9-b8aca1d0def3", "hunter2"),
                            ),
                        },
                    },
                }
            },
        ),
        CaseFail(
            "unknown-scheme",
            {
                "corp": {
                    "ident": "corp",
                    "title": "Corp proxy",
                    "proxy_config": {
                        "scheme": "gopher",
                        "proxy_server_name": "proxy.corp.example",
                        "port": 3128,
                    },
                }
            },
        ),
        CaseFail(
            "duplicate-ident",
            {
                "corp": {
                    "ident": "corp",
                    "title": "Corp proxy",
                    "proxy_config": {
                        "scheme": "http",
                        "proxy_server_name": "proxy.corp.example",
                        "port": 3128,
                    },
                },
                "corp2": {
                    "ident": "corp",
                    "title": "Corp proxy 2",
                    "proxy_config": {
                        "scheme": "http",
                        "proxy_server_name": "proxy2.corp.example",
                        "port": 3128,
                    },
                },
            },
        ),
        CaseFail(
            "duplicate-title",
            {
                "corp": {
                    "ident": "corp",
                    "title": "Corp proxy",
                    "proxy_config": {
                        "scheme": "http",
                        "proxy_server_name": "proxy.corp.example",
                        "port": 3128,
                    },
                },
                "corp2": {
                    "ident": "corp2",
                    "title": "Corp proxy",
                    "proxy_config": {
                        "scheme": "http",
                        "proxy_server_name": "proxy2.corp.example",
                        "port": 3128,
                    },
                },
            },
        ),
        CaseFail("not-a-dict-crashes-transform", ["corp"], AssertionError),
    ],
    "inject_js_profiling_code": CHECKBOX_CASES,
    "inventory_check_autotrigger": CHECKBOX_CASES,
    "inventory_check_interval": OPTIONAL_MIN_ONE_INTEGER_CASES,
    "inventory_check_severity": choice_cases(2, 5),
    "inventory_cleanup": [
        CasePass(
            "configured",
            {
                "for_hosts": [
                    {
                        "regex_or_explicit": ["legacy-.*"],
                        "parameters": ("file_age", 86400),
                    }
                ],
                "default": {
                    "strategy": "and",
                    "file_age": 86400,
                    "number_of_history_entries": 50,
                },
                "abandoned_file_age": 3600,
            },
        ),
        CaseFail("missing-required-keys", {}),
    ],
    "ldap_quarantine_period": [
        CasePass("disabled", None),
        CasePass("configured", 86400),
        CaseFail("below-minimum", 60),
    ],
    "liveproxyd_default_connection_params": [
        CasePass("configured", DefaultWithOverrides({"channels": 10})),
        CaseFail("channels-below-minimum", DefaultWithOverrides({"channels": 1})),
        CaseFail("missing-required-keys", {}),
    ],
    "liveproxyd_log_levels": [
        CasePass("configured", DefaultWithOverrides({"cmk.liveproxyd": 10})),
        CaseFail("not-a-log-level", DefaultWithOverrides({"cmk.liveproxyd": 25})),
    ],
    "load_frontend_vue": choice_cases("inject", "bogus"),
    "lock_on_logon_failures": OPTIONAL_MIN_ONE_INTEGER_CASES,
    "log_level": [
        CasePass("configured", DefaultWithOverrides({"cmk.mkeventd": 10})),
        CaseFail("not-a-log-level", DefaultWithOverrides({"cmk.mkeventd": 25})),
    ],
    "log_levels": [
        CasePass("configured", DefaultWithOverrides({"cmk.web.auth": 10})),
        CaseFail("not-a-log-level", DefaultWithOverrides({"cmk.web": 25})),
    ],
    "log_logon_failures": CHECKBOX_CASES,
    "log_messages": CHECKBOX_CASES,
    "log_rulehits": CHECKBOX_CASES,
    "login_screen": [
        CasePass(
            "configured",
            {
                "hide_version": True,
                "login_message": "Welcome to ops",
                "footer_links": [("Docs", "https://docs.checkmk.com", "_blank")],
            },
        ),
        CaseFail("unknown-link-target", {"footer_links": [("Docs", "https://docs", "_new")]}),
        CaseFail("hide-version-not-fixed-value", {"hide_version": False}),
    ],
    "maps_connections": [
        CasePass("no-connections", []),
        CasePass(
            "configured",
            [
                {
                    "id": "cmk_local",
                    "label": "Local site",
                    "type": (
                        "livestatus",
                        {
                            "target": ("socket", {"socket_path": "/omd/sites/test/tmp/run/live"}),
                            "timeout": 10,
                            "metric_history": ("livestatus", None),
                        },
                    ),
                }
            ],
        ),
        CaseFail(
            "id-with-spaces",
            [
                {
                    "id": "not a valid id",
                    "label": "Local site",
                    "type": (
                        "livestatus",
                        {
                            "target": ("socket", {"socket_path": "/omd/sites/test/tmp/run/live"}),
                            "timeout": 10,
                            "metric_history": ("livestatus", None),
                        },
                    ),
                }
            ],
        ),
        CaseFail("not-a-list", {}),
    ],
    "maps_log_level": choice_cases("DEBUG", "TRACE"),
    "maps_map_defaults": [
        CasePass("default", DefaultWithOverrides({})),
        CasePass(
            "geo-map-with-tile-url",
            DefaultWithOverrides(
                {
                    "default_map_type": (
                        "geo",
                        {"tile_url": "https://tiles.example.com/{z}/{x}/{y}.png"},
                    )
                }
            ),
        ),
        CaseFail("unknown-map-type", DefaultWithOverrides({"default_map_type": ("bogus", None)})),
        CaseFail("unknown-render-mode", DefaultWithOverrides({"default_render_mode": "bogus"})),
    ],
    "maps_object_defaults": [
        CasePass("default", DefaultWithOverrides({})),
        CasePass("labels-hidden", DefaultWithOverrides({"labels": ("hidden", None)})),
        CaseFail("icon-size-below-minimum", DefaultWithOverrides({"icon_size": 4})),
        CaseFail("unknown-view-type", DefaultWithOverrides({"view_type": "bogus"})),
    ],
    "maps_state_refresh_interval": [
        CasePass("configured", 10),
        CaseFail("below-minimum", 0),
        CaseFail("above-maximum", 301),
        CaseFail("not-an-int", "10"),
    ],
    "max_long_output_size": [
        CasePass("configured", 5000),
        CaseFail("below-minimum", 100),
        CaseFail("not-an-int", "5000"),
    ],
    "data_backend": EditionDependentDefault(
        community=[],
        pro=[
            CaseMigrates(
                "legacy-enabled",
                (
                    "enabled",
                    {
                        "tls_port": 9000,
                        "https_port": 8443,
                        "relative_memory_limit_percentage": 50.0,
                    },
                ),
                {
                    "local_instance": {
                        "tls_port": 9000,
                        "https_port": 8443,
                        "relative_memory_limit_percentage": 50.0,
                    },
                    "logging": _DATA_BACKEND_LOGGING,
                },
            ),
            CaseMigrates(
                "unlicensed-routing-deleted",
                {"features": {"telemetry": "central"}, "address_seen_by_central": "10.0.0.2"},
                {"logging": _DATA_BACKEND_LOGGING},
            ),
        ],
        ultimate=[
            CaseMigrates(
                "legacy-disabled",
                ("disabled", None),
                {
                    "features": {
                        "telemetry": "disabled",
                        "synthetic_monitoring_dashboard": "disabled",
                    },
                    "logging": _DATA_BACKEND_LOGGING_OF_ALL_FEATURES,
                },
            ),
            CaseMigrates(
                "legacy-enabled",
                (
                    "enabled",
                    {
                        "tls_port": 9000,
                        "https_port": 8443,
                        "relative_memory_limit_percentage": 50.0,
                    },
                ),
                {
                    "features": {
                        "telemetry": "local",
                        "synthetic_monitoring_dashboard": "disabled",
                    },
                    "local_instance": {
                        "tls_port": 9000,
                        "https_port": 8443,
                        "relative_memory_limit_percentage": 50.0,
                    },
                    "logging": _DATA_BACKEND_LOGGING_OF_ALL_FEATURES,
                },
            ),
            CaseFail(
                "central-feature-without-address",
                {
                    "features": {
                        "telemetry": "central",
                        "synthetic_monitoring_dashboard": "disabled",
                    }
                },
            ),
            CasePass(
                "address-kept-without-central-feature",
                {
                    "features": {
                        "telemetry": "disabled",
                        "synthetic_monitoring_dashboard": "disabled",
                    },
                    "address_seen_by_central": "10.0.0.2",
                    "logging": _DATA_BACKEND_LOGGING_OF_ALL_FEATURES,
                },
            ),
            CasePass(
                "local-instance",
                {
                    "features": {
                        "telemetry": "local",
                        "synthetic_monitoring_dashboard": "disabled",
                    },
                    "local_instance": {
                        "tls_port": 9000,
                        "https_port": 8443,
                        "relative_memory_limit_percentage": 50.0,
                    },
                    "logging": _DATA_BACKEND_LOGGING_OF_ALL_FEATURES,
                },
            ),
            CaseFail(
                "local-feature-without-local-instance",
                {"features": {"telemetry": "local", "synthetic_monitoring_dashboard": "disabled"}},
            ),
            CaseFail(
                "duplicate-ports",
                {
                    "features": {
                        "telemetry": "local",
                        "synthetic_monitoring_dashboard": "disabled",
                    },
                    "local_instance": {
                        "tls_port": 9000,
                        "https_port": 9000,
                        "relative_memory_limit_percentage": 50.0,
                    },
                },
            ),
        ],
    ),
    "mkeventd_connect_timeout": MIN_ONE_INTEGER_CASES,
    "mkeventd_notify_contactgroup": [
        CaseDirty("no-groups-defined-in-test-config", "oncall", MKUserError),
        CaseFail("not-a-string", 123),
    ],
    "mkeventd_notify_facility": choice_cases(5, 99),
    "mkeventd_notify_remotehost": [
        CasePass("disabled", None),
        CasePass("configured", "10.1.2.3"),
        CaseFail("host-name", "ec.example.com"),
        CaseFail("ipv6-address", "2001:db8::1"),
        CaseFail("not-a-string", 123),
    ],
    "mkeventd_pprint_rules": CHECKBOX_CASES,
    "mkeventd_service_levels": [
        CasePass("configured", [(10, "Silver"), (20, "Gold")]),
        CaseFail("level-out-of-range", [(200, "Out of range")]),
        CaseFail("empty-list", []),
        CaseFail("empty-name", [(10, "")]),
        CaseFail("not-a-list", "10"),
    ],
    "multisite_draw_ruleicon": CHECKBOX_CASES,
    "notification_backlog": UNBOUNDED_INTEGER_CASES,
    "notification_bulk_interval": MIN_ONE_AGE_CASES,
    "notification_fallback_email": [
        CasePass("configured", "ops@example.com"),
        CasePass("unconfigured", ""),
        CaseFail("not-an-email", "not-an-email"),
        CaseFail("not-a-string", 123),
    ],
    "notification_fallback_format": [
        CasePass("ascii-email", ("asciimail", {})),
        CasePass("html-email", ("mail", {})),
        CaseFail("unknown-format", ("carrier-pigeon", {})),
        CaseFail("bare-ident-missing-parameters", "asciimail"),
    ],
    "notification_logging": choice_cases(15, 30),
    "notification_plugin_timeout": MIN_ONE_AGE_CASES,
    "notification_spooler_config": [
        CasePass("configured", DefaultWithOverrides({"log_level": 10})),
        CasePass(
            "configured-with-concurrency",
            DefaultWithOverrides(
                {"concurrency": [("mail", {"process_count": 2, "retries": 3, "timeout": 60})]}
            ),
        ),
        CaseFail(
            "tls-authentication-without-tls",
            DefaultWithOverrides(
                {
                    "incoming": {
                        "listen_port": 6555,
                        "encryption": "unencrypted",
                        "authentication": "tls_authenticated",
                        "heartbeat_interval": 10,
                    }
                }
            ),
        ),
        CaseFail(
            "outgoing-port-zero",
            DefaultWithOverrides(
                {
                    "outgoing": [
                        {
                            "address": "spooler.example.com",
                            "port": 0,
                            "encryption": "encrypted",
                            "cooldown": 20,
                            "heartbeat_interval": 10,
                            "heartbeat_timeout": 3,
                        }
                    ]
                }
            ),
        ),
        CaseFail("missing-required-keys", {}),
    ],
    "notification_spooling": choice_cases("both", "everywhere"),
    "ntop_connection": [
        CaseMigrates(
            "disabled-legacy-none",
            None,
            {
                "is_activated": False,
                "is_host_filter_activated": True,
                "hostaddress": "",
                "port": 3000,
                "protocol": "https",
                "no-cert-check": True,
                "admin_username": "",
                "admin_password": ("password", ""),
                "use_custom_attribute_as_ntop_username": False,
            },
        ),
        CasePass(
            "configured",
            {
                "is_activated": True,
                "is_host_filter_activated": False,
                "hostaddress": "ntop.example.com",
                "port": 3000,
                "protocol": "https",
                "no-cert-check": False,
                "admin_username": "admin",
                "admin_password": ("password", "hunter2"),
                "use_custom_attribute_as_ntop_username": "ntop_alias",
            },
        ),
        CasePass(
            "configured-with-stored-password",
            {
                "is_activated": True,
                "is_host_filter_activated": True,
                "hostaddress": "ntop.example.com",
                "port": 3000,
                "protocol": "http",
                "no-cert-check": True,
                "admin_username": "admin",
                "admin_password": ("store", "ntop_secret"),
                "use_custom_attribute_as_ntop_username": False,
            },
        ),
        CaseFail(
            "active-without-connection-parameters",
            {
                "is_activated": True,
                "is_host_filter_activated": True,
                "hostaddress": "",
                "port": 3000,
                "protocol": "https",
                "no-cert-check": True,
                "admin_username": "admin",
                "admin_password": ("password", "hunter2"),
                "use_custom_attribute_as_ntop_username": False,
            },
        ),
        CaseFail("missing-required-keys", {}),
        CaseFail("not-a-dict", "ntop.example.com"),
    ],
    "page_heading": [
        CasePass("configured", "Checkmk %s monitoring"),
        CaseFail("not-a-string", 123),
    ],
    "pagetitle_date_format": [
        CasePass("disabled", None),
        CasePass("configured", "yyyy-mm-dd"),
        CaseFail("not-a-choice", "mm/dd/yyyy"),
    ],
    "password_policy": [
        CasePass(
            "configured",
            {"min_length": 12, "num_groups": 3, "max_age": 7776000, "wordlist_check": True},
        ),
        CaseFail("num-groups-above-maximum", {"num_groups": 5}),
        CaseFail("min-length-below-minimum", {"min_length": 0}),
    ],
    "piggyback_max_cachefile_age": UNBOUNDED_AGE_CASES,
    "product_usage_analytics": [
        CasePass(
            "configured",
            {"enabled": "enabled", "proxy_setting": ("environment", "environment")},
        ),
        CasePass(
            "no-proxy",
            {"enabled": "disabled", "proxy_setting": ("no_proxy", None)},
        ),
        CaseDirty(
            "global-proxy-missing-in-test-environment",
            {"enabled": "enabled", "proxy_setting": ("global", "corp_proxy")},
            MKUserError,
        ),
        CasePass(
            "manual-proxy",
            {
                "enabled": "enabled",
                "proxy_setting": (
                    "url",
                    {"scheme": "http", "proxy_server_name": "proxy.corp.example", "port": 3128},
                ),
            },
        ),
        CaseFail(
            "manual-proxy-missing-port",
            {
                "enabled": "enabled",
                "proxy_setting": (
                    "url",
                    {"scheme": "http", "proxy_server_name": "proxy.corp.example"},
                ),
            },
        ),
        CaseFail(
            "unknown-enabled-choice",
            {"enabled": "definitely", "proxy_setting": ("environment", "environment")},
        ),
        CaseFail("missing-required-keys", {}),
    ],
    "profile": [
        CasePass("configured", "enable_by_var"),
        CasePass("enabled", True),
        CaseFail("not-a-choice", "yes"),
    ],
    "profiling_options": [
        CasePass("configured", {"enabled": True, "max_count": 200, "max_age_days": 7}),
        CaseFail("missing-max-count", {"enabled": True}),
        CaseFail("max-count-below-minimum", {"enabled": True, "max_count": 0}),
    ],
    "quicksearch_dropdown_limit": MIN_ONE_INTEGER_CASES,
    "quicksearch_search_order": [
        CasePass("configured", [("h", "continue"), ("s", "finished")]),
        CaseFail("unknown-filter", [("bogus", "continue")]),
        CaseFail("not-a-list", "h"),
    ],
    "remote_status": [
        CasePass("disabled", None),
        CasePass("configured", (6558, True, ["10.0.0.1"])),
        CasePass("no-commands", (6558, False, None)),
        CaseFail("port-below-minimum", (0, True, None)),
        CaseFail("only-from-not-an-ip", (6558, True, ["999.0.0.1"])),
        CaseFail("only-from-empty", (6558, True, [])),
        CaseFail("not-a-tuple", "6558"),
    ],
    "replication": [
        CasePass("disabled", None),
        CasePass(
            "configured",
            {
                "master": ("ec.example.com", 6558),
                "interval": 30,
                "connect_timeout": 10,
                "takeover": 120,
                "fallback": 60,
                "disabled": True,
                "logging": True,
            },
        ),
        CaseFail(
            "port-below-minimum",
            {"master": ("ec.example.com", 0), "interval": 30, "connect_timeout": 10},
        ),
    ],
    "reporting_date_format": choice_cases("%d.%m.%Y", "%q"),
    "reporting_email_options": [
        CasePass("configured", {"from": "reports@example.com", "subject": "Monthly report"}),
        CaseFail("not-an-email", {"from": "not-an-email"}),
        CaseFail("unknown-key", {"bogus": 1}),
    ],
    "reporting_filename": [
        CasePass("configured", "monthly.pdf"),
        CaseFail("not-a-string", 123),
    ],
    "reporting_font_family": choice_cases("Times", "ComicSans"),
    "reporting_font_size": [
        CasePass("configured", 12.0),
        CaseFail("not-a-float", "12"),
    ],
    "reporting_graph_layout": [
        CasePass("configured", DefaultWithOverrides({"font_size": 10.0})),
        CaseMigrates(
            "color-gradient-dropped",
            DefaultWithOverrides({"color_gradient": 20.0}),
            DefaultWithOverrides({}),
        ),
        CaseFail("unknown-key", DefaultWithOverrides({"bogus": 1})),
    ],
    "reporting_lineheight": [
        CasePass("configured", 1.5),
        CaseFail("not-a-float", "1.5"),
    ],
    "reporting_margins": [
        CasePass("configured", (5.0, 5.0, 5.0, 5.0)),
        CaseFail("wrong-length", (5.0, 5.0)),
        CaseFail("not-a-tuple", 5.0),
    ],
    "reporting_mirror_margins": CHECKBOX_CASES,
    "reporting_pagesize": [
        CasePass("choice", (148.0, 210.0)),
        CasePass("custom", (100.0, 100.0)),
        CaseFail("not-a-size", "A4"),
    ],
    "reporting_rangespec": [
        CasePass("today", "d0"),
        CasePass(
            "date-range", ("date", (local_midnight(2025, 7, 22), local_midnight(2025, 7, 23)))
        ),
        CaseFail("bools-are-not-timestamps", ("date", (True, False))),
        CaseFail("not-a-choice", "bogus-range"),
    ],
    "reporting_table_layout": [
        CasePass(
            "configured",
            DefaultWithOverrides({"font_size": 10.0, "padding": (2.0, 0.5), "spacing": (4.0, 1.0)}),
        ),
        CasePass("int-defaults-accepted-since-form-spec-port", DefaultWithOverrides({})),
        CaseFail("unknown-key", DefaultWithOverrides({"bogus": 1})),
        CaseFail(
            "int-color-components-are-ambiguous",
            DefaultWithOverrides(
                {
                    "row_shading": {
                        "enabled": True,
                        "odd": (247, 247, 247),
                        "even": (240 / 255, 240 / 255, 240 / 255),
                        "heading": (179 / 255, 179 / 255, 179 / 255),
                    }
                }
            ),
        ),
    ],
    "reporting_time_format": choice_cases("%H:%M", "%q"),
    "reporting_use": [
        CasePass("default-report", "default"),
        CaseFail("not-a-string", 123),
    ],
    "reporting_view_limit": UNBOUNDED_INTEGER_CASES,
    "require_two_factor_all_users": CHECKBOX_CASES,
    "reschedule_timeout": MIN_ONE_FLOAT_CASES,
    "rest_api_etag_locking": CHECKBOX_CASES,
    "restart_locking": [
        CasePass("configured", "wait"),
        CasePass("disabled", None),
        CaseFail("not-a-choice", "block"),
    ],
    "retention_interval": UNBOUNDED_TIME_SPAN_CASES,
    "rrdcached_tuning": [
        CasePass(
            "configured",
            {"TIMEOUT": 3600, "RANDOM_DELAY": 1800, "FLUSH_TIMEOUT": 7200, "WRITE_THREADS": 4},
        ),
        CaseFail(
            "write-threads-below-minimum",
            {"TIMEOUT": 3600, "RANDOM_DELAY": 1800, "FLUSH_TIMEOUT": 7200, "WRITE_THREADS": 0},
        ),
        CaseFail("missing-required-keys", {}),
    ],
    "rule_optimizer": CHECKBOX_CASES,
    "selection_livetime": MIN_ONE_INTEGER_CASES,
    "service_view_grouping": [
        CasePass("configured", [{"title": "Filesystems", "pattern": "fs_", "min_items": 2}]),
        CaseFail("invalid-regex", [{"title": "Broken", "pattern": "(", "min_items": 2}]),
        CaseFail("not-a-list", "fs_"),
    ],
    "oauth_sessions": [
        CasePass(
            "configured",
            {
                "grant_lifetime": 86400,
                "refresh_token_lifetime": 3600,
                "access_token_lifetime": 3600,
            },
        ),
        CaseFail(
            "refresh-token-exceeds-session-lifetime",
            {
                "grant_lifetime": 3600,
                "refresh_token_lifetime": 86400,
                "access_token_lifetime": 3600,
            },
        ),
        CaseFail(
            "access-token-exceeds-refresh-token",
            {
                "grant_lifetime": 86400,
                "refresh_token_lifetime": 3600,
                "access_token_lifetime": 7200,
            },
        ),
        CaseFail("missing-required-keys", {}),
    ],
    "session_mgmt": [
        CasePass(
            "configured",
            {"max_duration": {"enforce_reauth": 86400}, "user_idle_timeout": 5400},
        ),
        CasePass(
            "configured-with-warning-threshold",
            {
                "max_duration": {
                    "enforce_reauth": 86400,
                    "enforce_reauth_warning_threshold": 3600,
                }
            },
        ),
        CaseFail("idle-timeout-below-minimum", {"user_idle_timeout": 30}),
        CaseFail(
            "warning-threshold-not-below-max-duration",
            {
                "max_duration": {
                    "enforce_reauth": 86400,
                    "enforce_reauth_warning_threshold": 86400,
                }
            },
        ),
        CaseFail("unknown-key", {"bogus": 1}),
    ],
    "show_livestatus_errors": CHECKBOX_CASES,
    "show_mode": choice_cases("enforce_show_more", "bogus"),
    "sidebar_notify_interval": [
        CasePass("disabled", None),
        CasePass("configured", 60.0),
        CaseFail("below-minimum", 5.0),
    ],
    "sidebar_update_interval": [
        CasePass("configured", 30.0),
        CaseFail("below-minimum", 5.0),
    ],
    "simulation_mode": CHECKBOX_CASES,
    "single_user_session": [
        CasePass("disabled", None),
        CasePass("configured", 300),
        CaseFail("below-minimum", 10),
    ],
    "site_autostart": CHECKBOX_CASES,
    "site_core": choice_cases("none", "icinga"),
    "site_liveproxyd": CHECKBOX_CASES,
    "site_livestatus_tcp": [
        CasePass("disabled", None),
        CasePass(
            "configured",
            {
                "port": 6557,
                "only_from": ["10.0.0.0/8"],
                "instances": 1,
                "per_source": 1,
                "tls": True,
            },
        ),
        CaseFail("missing-required-keys", {"port": 6557}),
        CaseFail(
            "only-from-not-a-network",
            {
                "port": 6557,
                "only_from": ["not-an-ip"],
                "instances": 1,
                "per_source": 1,
                "tls": True,
            },
        ),
    ],
    "site_ai_control_plane": CHECKBOX_CASES,
    "site_mcp_server": CHECKBOX_CASES,
    "site_mcp_trace_forward": CHECKBOX_CASES,
    "site_mkeventd": [
        CasePass("disabled", None),
        CasePass("configured", ["SNMPTRAP", "SYSLOG"]),
        CaseMigrates("unsorted-is-sorted", ["SYSLOG", "SNMPTRAP"], ["SNMPTRAP", "SYSLOG"]),
        CaseMigrates("unknown-listener-dropped", ["BOGUS"], []),
    ],
    "site_opentelemetry_collector": CHECKBOX_CASES,
    "site_opentelemetry_collector_delta_to_cumulative_processor": [
        CasePass("configured", {"max_stale": 600.0, "max_streams": 1000}),
        CaseMigrates(
            "legacy-int-seconds",
            {"max_stale": 600, "max_streams": 1000},
            {"max_stale": 600.0, "max_streams": 1000},
        ),
        CaseMigrates(
            "int64-max-streams-clamped-to-json-safe",
            {"max_stale": 300, "max_streams": 9223372036854775807},
            {"max_stale": 300.0, "max_streams": 2**53 - 1},
        ),
        CaseFail("stale-below-minimum", {"max_stale": 0, "max_streams": 1000}),
        CaseFail("missing-required-keys", {}),
    ],
    "site_opentelemetry_collector_memory_limit": [
        CasePass(
            "absolute",
            {
                "check_interval": 5.0,
                "limit": ("absolute", {"limit": 2147483648, "spike_limit": 536870912}),
            },
        ),
        CasePass(
            "relative",
            {"check_interval": 1.0, "limit": ("relative", {"limit": 75.0, "spike_limit": 25.0})},
        ),
        CaseFail(
            "spike-not-below-limit",
            {"check_interval": 1.0, "limit": ("relative", {"limit": 20.0, "spike_limit": 20.0})},
        ),
    ],
    "site_piggyback_hub": CHECKBOX_CASES,
    "site_subject_alternative_names": [
        CasePass("configured", ["monitoring.example.com", "10.0.0.1"]),
        CaseFail("invalid-host-address", ["host name with spaces"]),
        CaseFail("not-a-list", "monitoring.example.com"),
    ],
    "site_trace_receive": [
        CasePass("disabled", None),
        CasePass("configured", {"address": "0.0.0.0", "port": 4317}),
        CaseFail("port-below-minimum", {"address": "0.0.0.0", "port": 80}),
    ],
    "site_trace_send": [
        CasePass("no-tracing", "no_tracing"),
        CasePass("local-site", "local_site"),
        CasePass("configured", ("other_collector", {"url": "https://collector.example.com:4317"})),
        CaseFail("invalid-url", ("other_collector", {"url": "not a url"})),
        CaseFail("unknown-choice", ("bogus_choice", None)),
    ],
    "slow_views_duration_threshold": UNBOUNDED_INTEGER_CASES,
    "snmp_backend_default": [
        CasePass("configured", "classic"),
        CaseFail("not-a-choice-crashes-transform", "netsnmp", MKConfigError),
    ],
    "snmp_credentials": [
        CasePass("community", [{"description": "core switches", "credentials": "public"}]),
        CasePass(
            "v3-auth-priv",
            [
                {
                    "description": "secure devices",
                    "credentials": (
                        "authPriv",
                        "SHA-256",
                        "monitor",
                        "authpass123",
                        "AES-256",
                        "privpass123",
                    ),
                    "engine_ids": ["8000000001020304"],
                }
            ],
        ),
        CaseFail("missing-description", [{"credentials": "public"}]),
        CaseFail(
            "invalid-credential-tuple-length",
            [{"description": "broken", "credentials": ("authPriv", "SHA-256")}],
        ),
        CaseFail(
            "unknown-credential-tuple-length-crashes-in-shared-snmp-credentials-generator",
            [{"description": "broken", "credentials": ("authPriv", "SHA-256", "monitor")}],
            MKGeneralException,
        ),
    ],
    "snmp_walk_download_timeout": MIN_ONE_AGE_CASES,
    "socket_queue_len": MIN_ONE_INTEGER_CASES,
    "soft_query_limit": MIN_ONE_INTEGER_CASES,
    "sqlite_freelist_size": [
        CasePass("configured", 10485760),
        CaseFail("below-minimum", 1024),
        CaseFail("not-an-int", "10MB"),
    ],
    "sqlite_housekeeping_interval": UNBOUNDED_TIME_SPAN_CASES,
    "staleness_threshold": MIN_ONE_FLOAT_CASES,
    "start_url": [
        CasePass("configured", "dashboard.py"),
        CaseFail("absolute-url", "http://evil.example.com/"),
        CaseFail("not-a-string", 123),
    ],
    "statistics_interval": UNBOUNDED_TIME_SPAN_CASES,
    "table_row_limit": MIN_ONE_INTEGER_CASES,
    "tcp_connect_timeout": MIN_ONE_FLOAT_CASES,
    "time_based_lock_out_enabled": CHECKBOX_CASES,
    "translate_snmptraps": [
        CasePass("disabled", False),
        CasePass("configured", (True, {"add_description": True})),
        CaseFail("description-not-fixed-value", (True, {"add_description": False})),
        CaseFail("not-a-choice", "yes"),
    ],
    "trusted_certificate_authorities": [
        CasePass("configured", {"use_system_wide_cas": True, "trusted_cas": []}),
        CasePass("with-ca", {"use_system_wide_cas": False, "trusted_cas": [CA_PEM]}),
        CaseFail("missing-required-keys", {"use_system_wide_cas": True}),
        CaseFail("not-a-pem", {"use_system_wide_cas": False, "trusted_cas": ["not a pem"]}),
    ],
    "ui_theme": [
        CasePass("configured", "modern-dark"),
        CaseFail("unknown-theme", "no-such-theme"),
    ],
    "use_dns_cache": CHECKBOX_CASES,
    "use_new_descriptions_for": [
        CasePass("configured", DefaultWithOverrides({"df": True, "ps": True})),
        CaseFail("missing-required-keys", {"df": True}),
        CaseFail("unknown-key", DefaultWithOverrides({"no_such_check": True})),
    ],
    "user_downtime_timeranges": [
        CasePass(
            "configured",
            [
                {"title": "2 hours", "end": 7200},
                {"title": "Until next day", "end": "next_day"},
            ],
        ),
        CaseFail("unknown-end-keyword", [{"title": "Broken", "end": "next_century"}]),
        CaseFail("missing-title", [{"end": 7200}]),
    ],
    "user_icons_and_actions": [
        CaseDirty(
            "icon-existence-check-fails-in-test-environment",
            {
                "wiki": {"icon": "help"},
                "jira": {
                    "icon": "link",
                    "title": "Open Jira",
                    "url": ("https://jira.example.com/?host=$HOSTNAME$", "_blank"),
                    "toplevel": True,
                    "sort_index": 10,
                },
            },
            MKUserError,
        ),
        CaseFail("missing-icon", {"jira": {"title": "No icon"}}),
        CaseFail("not-a-dict", ["jira"]),
        CaseFail("action-not-a-dict", {"jira": "link"}),
        CaseFail("action-with-id-key", {"jira": {"icon": "link", "id": "wiki"}}),
    ],
    "user_localizations": [
        CasePass("configured", {"Business critical": {"en": "Important"}}),
        CaseMigrates(
            "translation-of-an-unavailable-language",
            {"Business critical": {"en": "Important", "tlh": "potlh"}},
            {"Business critical": {"en": "Important"}},
        ),
        CaseFail("not-a-dict", "Business critical"),
    ],
    "user_security_notification_duration": [
        CasePass("configured", {"max_duration": 172800, "update_existing_duration": True}),
        CaseFail("duration-not-an-int", {"max_duration": "2d", "update_existing_duration": True}),
        CaseFail(
            "duration-below-minimum",
            {"max_duration": 600, "update_existing_duration": True},
        ),
        CaseFail("missing-required-keys", {}),
    ],
    "virtual_host_trees": [
        CasePass(
            "configured",
            [
                {
                    "id": "by_folder",
                    "title": "By folder",
                    "exclude_empty_tag_choices": True,
                    "tree_spec": ["foldertree:", "folder:1"],
                }
            ],
        ),
        CaseFail("missing-required-keys", [{"id": "by_site"}]),
        CaseFail(
            "duplicate-tree-id",
            [
                {
                    "id": "by_folder",
                    "title": "By folder",
                    "exclude_empty_tag_choices": True,
                    "tree_spec": ["foldertree:"],
                },
                {
                    "id": "by_folder",
                    "title": "By folder again",
                    "exclude_empty_tag_choices": True,
                    "tree_spec": ["foldertree:"],
                },
            ],
        ),
        CaseFail(
            "duplicate-tree-spec-element",
            [
                {
                    "id": "by_folder",
                    "title": "By folder",
                    "exclude_empty_tag_choices": True,
                    "tree_spec": ["foldertree:", "foldertree:"],
                }
            ],
        ),
        CaseFail("not-a-list", "by_site"),
    ],
    "vue_experimental_features": [
        CasePass("configured", {"rule_render_mode": "backend"}),
        CaseFail("unknown-render-mode", {"rule_render_mode": "gpu"}),
        CaseFail("missing-required-keys", {}),
    ],
    "wato_activate_changes_comment_mode": choice_cases("optional", "mandatory"),
    "wato_activation_method": choice_cases("reload", "hup"),
    "wato_hide_filenames": CHECKBOX_CASES,
    "wato_hide_folders_without_read_permissions": CHECKBOX_CASES,
    "wato_hide_hosttags": CHECKBOX_CASES,
    "wato_hide_varnames": CHECKBOX_CASES,
    "wato_icon_categories": [
        CasePass("configured", [("network", "Network")]),
        CaseFail("not-a-list", "network"),
    ],
    "wato_max_snapshots": MIN_ONE_INTEGER_CASES,
    "wato_pprint_config": CHECKBOX_CASES,
    "wato_use_git": CHECKBOX_CASES,
}


@pytest.mark.usefixtures("load_config", "patch_theme")
class ConfigVariableSuite:
    """The per-edition test suite. The edition is a property of the Bazel
    target under test, propagated via its EDITION environment variable (see
    e.g. tests/unit/cmk/gui/nonfree/pro/BUILD), so it is derived from there
    instead of being restated per edition. Each edition's test module just
    subclasses this and assigns generate_config_variable_tests to the module
    attribute pytest_generate_tests."""

    EDITION: ClassVar[Edition] = edition_from_env()

    @pytest.fixture(autouse=True)  # ruff: ignore[pytest-fixture-autouse]
    def fixture_shipped_locales(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # standard test environment only knows about en, we make all available:
        monkeypatch.setattr(cmk.utils.paths, "locale_dir", repo_path() / "locale")

    @pytest.fixture(name="global_settings_context")
    def fixture_global_settings_context(self) -> GlobalSettingsContext:
        return make_global_settings_context(self.EDITION)

    @pytest.fixture(autouse=True)  # ruff: ignore[pytest-fixture-autouse]
    def fixture_logged_in_admin(self, load_config: Config) -> Iterator[None]:
        """Rendering PasswordStorePassword lists the password store entries the user
        may read, which needs a request context and a user holding wato.passwords."""
        user_id = UserId("admin")
        with login.TransactionIdContext(
            user_id,
            UserPermissions(
                load_config.roles,
                all_permissions(),
                {user_id: ["admin"]},
                [],
            ),
        ):
            yield

    def test_all_config_variable_defaults_round_trip_unchanged(
        self, global_settings_context: GlobalSettingsContext
    ) -> None:
        """A FormSpec variable ported with an InputHint prefill has no spec
        default at all - the effective default comes from the default config
        anyway - so there is nothing to round trip for it."""
        crashed = {}
        mutated = set()

        for config_variable in config_variable_registry.values():
            ident = config_variable.ident()
            try:
                value = default_disk_value(config_variable, global_settings_context)
                if round_trip_disk_value(config_variable, global_settings_context, value) != value:
                    mutated.add(ident)
            except MKGeneralException as e:
                if "input hint" not in str(e) and "No password provided" not in str(e):
                    crashed[ident] = repr(e)
            except Exception as e:
                crashed[ident] = repr(e)

        assert crashed == {}
        assert mutated == set()

    def test_form_spec_defaults_survive_unedited_gui_save(
        self, global_settings_context: GlobalSettingsContext
    ) -> None:
        """Opening a FormSpec-backed setting in the GUI and saving without edits
        must not rewrite the stored value. Grows automatically with the FormSpec
        port. Variables ported with an InputHint prefill have no default to
        save and are skipped, and so are defaults the GUI refuses to save in
        the first place (e.g. an empty list below the minimum length)."""
        for config_variable in config_variable_registry.values():
            value_model = config_variable.value_model(global_settings_context)
            try:
                value = default_disk_value(config_variable, global_settings_context)
            except MKGeneralException as e:
                if "input hint" in str(e) or "No password provided" in str(e):
                    continue
                raise
            visitor = get_visitor(
                value_model, VisitorOptions(migrate_values=True, mask_values=False)
            )
            if visitor.validate(RawDiskData(value)):
                continue
            assert gui_save_round_trip_disk_value(value_model, value) == value, (
                config_variable.ident()
            )

    def test_factory_defaults_load_in_the_gui(
        self, global_settings_context: GlobalSettingsContext
    ) -> None:
        """On a pristine site no global setting was ever saved, so the GUI
        renders every variable with the factory default of its config domain -
        a value no disk migration can ever fix, because it never lies on disk.
        A legacy Dictionary silently ignored factory-default keys the form
        does not model; a FormSpec rejects the whole value and falls back to
        the spec default, so the GUI would show - and an unedited save would
        write - a wrong value. cmc_log_cmk_helpers fell into this trap: its
        factory default carries a log_level key without a form element, which
        the port must preserve via ignored_elements. Every factory default
        must therefore survive the disk load path unchanged, except for the
        conscious rewrites pinned in FACTORY_DEFAULTS_NORMALIZED_BY_LOAD."""
        problems: dict[str, object] = {}
        for ident, config_variable in config_variable_registry.items():
            factory = factory_default_disk_value(config_variable)
            if isinstance(factory, NoFactoryDefault):
                continue
            expected = FACTORY_DEFAULTS_NORMALIZED_BY_LOAD.get(ident, factory)
            if isinstance(expected, EditionDependentDefault):
                expected = expected.for_edition(self.EDITION)
            try:
                loaded = round_trip_disk_value(config_variable, global_settings_context, factory)
                if loaded != expected:
                    problems[ident] = {"factory": factory, "loaded": loaded}
            except Exception as e:
                problems[ident] = repr(e)
        assert problems == {}, pprint.pformat(problems, width=96)

    def test_default_disk_value_unchanged(
        self, ident: str, global_settings_context: GlobalSettingsContext
    ) -> None:
        """Changing a default must be a conscious decision, made in this table
        as well: the FormSpec port of a config variable must not change it, and
        the DefaultWithOverrides cases silently shift their meaning when the
        default underneath them moves. Scalar variables need no pin, see
        is_scalar_value_model."""
        pinned = DEFAULT_DISK_VALUES[ident]
        if isinstance(pinned, EditionDependentDefault):
            pinned = pinned.for_edition(self.EDITION)
        if isinstance(pinned, NoSaveableDefault):
            with pytest.raises(MKGeneralException):
                default_disk_value(config_variable_registry[ident], global_settings_context)
            return
        assert (
            default_disk_value(config_variable_registry[ident], global_settings_context) == pinned
        )

    def test_every_config_variable_has_cases(self) -> None:
        """Every config variable the edition registers must have cases. The
        reverse check runs only under ULTIMATEMT, the edition that registers
        every variable except the cloud-exclusive ones: an entry it cannot
        match to a registered variable is registered in no edition at all,
        i.e. a typo or a leftover of a removed variable."""
        registered = set(config_variable_registry)
        assert registered <= set(CASES), f"missing cases for: {sorted(registered - set(CASES))}"
        if self.EDITION is Edition.ULTIMATEMT:
            assert set(CASES) - registered == CLOUD_EXCLUSIVE_VARIABLES

    def test_default_pins_cover_exactly_the_non_scalar_variables(
        self, global_settings_context: GlobalSettingsContext
    ) -> None:
        """A scalar variable's default needs no pin, see is_scalar_value_model:
        the default config always wins, so a pin would only produce noise when
        that effective default moves. Every other variable must stay pinned."""
        required = set()
        forbidden = set()
        for ident, config_variable in config_variable_registry.items():
            if is_scalar_value_model(config_variable.value_model(global_settings_context)):
                forbidden.add(ident)
            else:
                required.add(ident)
        assert required <= set(DEFAULT_DISK_VALUES), (
            f"missing default pins for: {sorted(required - set(DEFAULT_DISK_VALUES))}"
        )
        assert forbidden & set(DEFAULT_DISK_VALUES) == set(), (
            f"dead pins for: {sorted(forbidden & set(DEFAULT_DISK_VALUES))}"
        )
        if self.EDITION is Edition.ULTIMATEMT:
            assert set(DEFAULT_DISK_VALUES) - set(config_variable_registry) <= (
                CLOUD_EXCLUSIVE_VARIABLES
            )

    def test_revealed_defaults_unchanged(
        self, global_settings_context: GlobalSettingsContext
    ) -> None:
        """The defaults the GUI reveals on interaction - the row inserted by a
        list's "Add element" button, the sub-form of an activated optional
        element or choice, a selected cascading alternative - are not part of
        any stored value, so the round-trip tests never exercise them.
        Changing one must be a conscious decision, made in REVEALED_DEFAULTS
        as well: in particular a FormSpec port that changes what the GUI
        inserts must update the pins in the same commit, so the change is
        part of the port's diff."""
        mismatches = {}
        for ident, config_variable in config_variable_registry.items():
            computed = collect_revealed_defaults(
                config_variable.value_model(global_settings_context)
            )
            pinned = {
                path: value.for_edition(self.EDITION)
                if isinstance(value, EditionDependentDefault)
                else value
                for path, value in REVEALED_DEFAULTS.get(ident, {}).items()
            }
            if bad_paths := revealed_defaults_mismatches(computed, pinned):
                mismatches[ident] = bad_paths
        assert mismatches == {}, pprint.pformat(mismatches, width=96)
        if self.EDITION is Edition.ULTIMATEMT:
            assert set(REVEALED_DEFAULTS) - set(config_variable_registry) <= (
                CLOUD_EXCLUSIVE_VARIABLES
            )

    def test_configured_disk_value_behavior(
        self, ident: str, case: Case, global_settings_context: GlobalSettingsContext
    ) -> None:
        config_variable = config_variable_registry[ident]
        context = global_settings_context
        value = resolve_case_value(config_variable, context, case.value)

        match case:
            case CasePass():
                validate_disk_value(config_variable, context, value)
                assert round_trip_disk_value(config_variable, context, value) == value
                assert (
                    gui_save_round_trip_disk_value(config_variable.value_model(context), value)
                    == value
                )
            case CaseMigrates():
                expected = resolve_case_value(config_variable, context, case.expected)
                assert round_trip_disk_value(config_variable, context, value) == expected
                validate_disk_value(config_variable, context, expected)
            case CaseFail():
                with pytest.raises(case.exception):
                    validate_disk_value(config_variable, context, value)
            case CaseDirty():
                with pytest.raises(case.exception):
                    validate_disk_value(config_variable, context, value)
                assert round_trip_disk_value(config_variable, context, value) == value


def _cases_for_edition(
    case_list: list[Case] | EditionDependentDefault, edition: Edition
) -> list[Case]:
    if isinstance(case_list, EditionDependentDefault):
        resolved = case_list.for_edition(edition)
        assert isinstance(resolved, list)
        return resolved
    return case_list


def generate_config_variable_tests(metafunc: pytest.Metafunc) -> None:
    """Parametrize the suite with the case table entries the edition under test
    actually registers. The config variable registry is the single source of
    truth for edition membership, so the case tables need no per-edition
    bookkeeping. Loading the plugins at collection time is safe because
    main_modules.register is idempotent; the session-scoped load_plugins
    fixture then finds them already loaded."""
    if metafunc.cls is None or not issubclass(metafunc.cls, ConfigVariableSuite):
        return
    perform_load_plugins(metafunc.cls.EDITION)
    registered = set(config_variable_registry)
    if "case" in metafunc.fixturenames:
        metafunc.parametrize(
            "ident, case",
            [
                pytest.param(ident, case, id=f"{ident}-{case.id}")
                for ident, case_list in CASES.items()
                if ident in registered
                for case in _cases_for_edition(case_list, metafunc.cls.EDITION)
            ],
        )
    elif "ident" in metafunc.fixturenames:
        metafunc.parametrize("ident", sorted(set(DEFAULT_DISK_VALUES) & registered))
