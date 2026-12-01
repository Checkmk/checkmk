#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""Enumerate the values a form spec or legacy valuespec can store on disk.

enumerate_values walks a value model and produces one value per structural
alternative: every cascading choice, every alternative, every optional
dictionary key present and absent, empty and non-empty lists, and so on. The
time-specific wrapper of check parameters is handled generically and not
enumerated. A leaf gets one representative value, or, with leaf_variants, every
value of a fixed list of shapes users store that its own validator accepts:
macros, empty and non-ASCII strings, IPv6, paths, regex syntax, zero and out of
range numbers. Every candidate is migrated and validated by the model itself,
so the result is exactly what the release writes.

Two consumers: the rule value dataset tool
(tests/integration/update_rule_values/dataset/make_dataset.py) runs this on
a checkout of the base release, with that checkout's copy of this module, so
the enumeration sees exactly the forms of the release; the bakery rule value
test (tests/integration/plugin_invariants/nonfree/bakery_rule_values/) feeds
every agent_config value of this checkout to its bakelet.
enumerate_registry does it for every registered ruleset; the dataset tool's test
(test_generation.py there, in the test targets of every edition) runs it on
this checkout, so what the tool cannot enumerate on this release is found
before the release.
"""

# mypy: disable-error-code="explicit-any"

import ast
import enum
import traceback
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Final

from cmk.gui import valuespec
from cmk.gui.form_specs import DEFAULT_VALUE, get_visitor, RawDiskData, VisitorOptions
from cmk.gui.watolib.rulespecs import rulespec_registry, TimeperiodValuespec
from cmk.rulesets.v1.form_specs import DefaultValue, FormSpec

type Values = list[object]
type ValueModel = FormSpec[Any] | valuespec.ValueSpec[Any]

PASSWORD_ID: Final = "uuid00000000-0000-0000-0000-000000000000"
"""Stands in for the id an explicitly entered password gets on every save."""

STORED_PASSWORD_ID: Final = "mydummypass"
"""The password store entry the enumeration's site holds, for the stored variant."""

_DEFAULT_ONLY_FORM_SPECS: Final = frozenset(
    {
        "BinaryConditionChoices",
        "CACertificate",
        "ConditionChoices",
        "DcdMetricBackendFilter",
        "FileUpload",
        "MetricBackendCustomQuery",
        "FolderChoiceEditable",
        "Labels",
        "OAuth2ConnectionSetup",
        "SingleChoiceEditable",
        "StaticText",
        "TelemetryMetricsCustomQuery",
    }
)
"""Form specs whose only enumerated value is their default: the alternatives
need site data (passwords, folders, certificates) or have no structure."""

_DEFAULT_ONLY_VALUESPECS: Final = frozenset({"SSHKeyPair"})
"""Valuespecs whose only enumerated value is their default: SSHKeyPair stores
None until the form generates a key pair on save."""

_SAMPLE_STRINGS: Final[Mapping[str, Sequence[str]]] = {
    "CommentTextArea": ("a comment",),
    "DatePicker": ("2025-01-31",),
    "MetricExtended": ("cpu_util",),
    "MultilineText": ("line 1\nline 2",),
    "TimePicker": ("12:30",),
}
_GENERIC_STRINGS: Final = (
    "example",
    "example.com",
    "127.0.0.1",
    "1",
    "https://example.com/path",
    "user@example.com",
    "0123456789abcdef0123456789abcdef",
)

MACRO: Final = "$HOSTNAME$"
MACRO_IN_URL: Final = "https://$HOSTNAME$:8080/path"
"""The macro every string variant run tries, bare and inside a URL; a field
promising macros must take one of them."""

_STRING_VARIANTS: Final = (
    MACRO,
    MACRO_IN_URL,
    "",
    "  padded  ",
    "Übergröße ✓ 日本",
    'say "hi" \\ done',
    "line 1\nline 2",
    "host_name.example.com.",
    "fe80::1",
    "[fe80::1]:8080",
    "https://user:pw@example.com:8443/a%20b?q=1#f",
    "C:\\Program Files\\Check MK\\agent.exe",
    "^(a|b)[0-9]{2}$",
    "(?i)foo.*",
    "Linux-Admins",
    "x" * 1000,
)
_INTEGER_VARIANTS: Final = (-1, 2**31, 2**63 - 1)
_FLOAT_VARIANTS: Final = (-1.5, 100.5, 1e12)
_TIMESPAN_VARIANTS: Final = (0.5, 366 * 86400.0)
_LABELS_VARIANTS: Final = ({"my-label_1": "v-2"},)
_DATE_VARIANTS: Final = (0.0, 4102444800.0)
"""The shapes a leaf is tried with besides its representative: what users
store and a stricter form might refuse. Each still has to pass the leaf's
own validator, so an illegal one drops out instead of becoming a finding.
No wrong types (an int for a float): a leaf's validator may take one, but
the composite around it refuses what the form never wrote."""

_LEAF_VARIANTS: ContextVar[bool] = ContextVar("leaf_variants", default=False)


class Report:
    """What the enumeration could not cover.

    `failures`, `unhandled_form_specs` and `unhandled_valuespecs` are defects
    of the enumeration: the dataset tool refuses to produce a dataset with
    them (see make_dataset.py), test_generation.py finds them on this
    checkout. The rest goes into the dataset's report: `dropped` is what the
    release's own definition rejected (the update test judges it against
    REJECTED_BY_THE_BASE_RELEASE), `hits` says which cases of the enumeration
    the release's forms used, the others say what no value covers.
    """

    def __init__(self) -> None:
        self.scope_name = ""
        self.failures: dict[str, list[str]] = {}
        self.hits: dict[str, int] = {}
        self.dropped: dict[str, list[tuple[str, str]]] = {}
        self.uncovered: dict[str, list[str]] = {}
        self.unhandled_form_specs: dict[str, int] = {}
        self.unhandled_valuespecs: dict[str, int] = {}
        self.macro_fields_without_macro: dict[str, list[str]] = {}

    @contextmanager
    def scope(self, name: str) -> Iterator[None]:
        """Attribute what follows to `name`, e.g. the ruleset being enumerated"""
        previous, self.scope_name = self.scope_name, name
        try:
            yield
        finally:
            self.scope_name = previous

    def drop(self, value: object, reason: str) -> None:
        self.dropped.setdefault(self.scope_name, []).append((repr(value), reason))

    def failure(self, what: str, exc: BaseException) -> None:
        """The enumeration itself failed: a defect of this module, not of the release"""
        frames = traceback.extract_tb(exc.__traceback__)
        where = f" at {frames[-1].filename}:{frames[-1].lineno}" if frames else ""
        self.failures.setdefault(self.scope_name, []).append(f"{what}: {exc!r}{where}")

    def hit(self, case: str) -> None:
        """A form spec or valuespec class the enumeration was asked for"""
        self.hits[case] = self.hits.get(case, 0) + 1

    def defects(self) -> Sequence[str]:
        """What keeps this report from becoming a dataset, one line each"""
        return [
            *(
                f"{name}: {failure}"
                for name, failures in self.failures.items()
                for failure in failures
            ),
            *(
                f"form spec class {name} ({count} occurrence(s)): the enumeration knows only"
                " its default value; teach _form_spec_values_by_name the class"
                for name, count in self.unhandled_form_specs.items()
            ),
            *(
                f"valuespec class {name} ({count} occurrence(s)): the enumeration knows only"
                " its default value; teach _valuespec_candidates the class, or list it in"
                " _DEFAULT_ONLY_VALUESPECS with the reason"
                for name, count in self.unhandled_valuespecs.items()
            ),
        ]

    def uncover(self, what: str) -> None:
        """A branch no value covers, e.g. a required element without a valid value"""
        self.uncovered.setdefault(self.scope_name, []).append(what)

    def macro_refused(self, field: str) -> None:
        """A field whose title or help promises macros, but whose validator refuses one"""
        self.macro_fields_without_macro.setdefault(self.scope_name, []).append(field)

    def as_literal(self) -> dict[str, object]:
        return {
            "failures": self.failures,
            "hits": self.hits,
            "dropped": self.dropped,
            "uncovered": self.uncovered,
            "unhandled_form_specs": self.unhandled_form_specs,
            "unhandled_valuespecs": self.unhandled_valuespecs,
            "macro_fields_without_macro": self.macro_fields_without_macro,
        }


def enumerate_registry(report: Report, *, leaf_variants: bool) -> dict[str, Values]:
    """The values of every ruleset in the registry, by name

    Needs the edition's plug-ins registered and a request context: the
    stand-in site (site_stand_in.py) or the test's fixtures. A ruleset
    whose model cannot be built or enumerated gets no values and a failure
    in the report.
    """
    rulesets: dict[str, Values] = {}
    for name, rulespec in sorted(rulespec_registry.items()):
        with report.scope(name):
            try:
                model = rulespec.value_model
            except Exception as exc:
                report.failure("value model unavailable", exc)
                rulesets[name] = []
                continue
            try:
                rulesets[name] = enumerate_values(model, report, leaf_variants=leaf_variants)
            except Exception as exc:
                report.failure("enumeration failed", exc)
                rulesets[name] = []
    return rulesets


def enumerate_values(
    model: ValueModel, report: Report | None = None, *, leaf_variants: bool = False
) -> Values:
    """One value per structural alternative, as the release writes it to disk

    Each is migrated and validated by the model, made deterministic, a python
    literal, and the list is sorted by repr. With leaf_variants, every leaf
    also takes each shape of the variant tables its validator accepts, one
    at a time against the representative values of the other leaves. Needs
    the edition's plug-ins registered and a request context.
    """
    if report is None:
        report = Report()
    token = _LEAF_VARIANTS.set(leaf_variants)
    try:
        return _normalized(model, enumerate_candidates(model, report), report)
    finally:
        _LEAF_VARIANTS.reset(token)


def enumerate_candidates(model: ValueModel, report: Report) -> Values:
    """The raw walk before normalisation: what the model's structure suggests"""
    if isinstance(model, FormSpec):
        return _form_spec_values(model, report)
    assert isinstance(model, valuespec.ValueSpec)
    return _valuespec_values(model, report)


def _normalized(model: ValueModel, candidates: Values, report: Report) -> Values:
    """The candidates as the release writes them, validated by its own definition."""
    kept: dict[str, object] = {}
    for candidate in candidates:
        try:
            value = deterministic(migrate_and_validate(model, candidate))
        except Exception as exc:
            report.drop(candidate, repr(exc))
            continue
        try:
            round_trip = ast.literal_eval(repr(value))
        except Exception:
            report.drop(value, "not a python literal")
            continue
        if round_trip != value:
            report.drop(value, "does not survive a repr round trip")
            continue
        kept.setdefault(repr(value), value)
    return [kept[key] for key in sorted(kept)]


def deterministic(value: object) -> object:
    """The value with everything that differs between two identical saves made constant

    An explicitly entered password gets a fresh id on every save, and an enum
    member is what its value is on disk.
    """
    match value:
        case ("cmk_postprocessed", "explicit_password", (str(), str() as password)):
            return ("cmk_postprocessed", "explicit_password", (PASSWORD_ID, password))
        case enum.Enum():
            return value.value
        case tuple():
            return tuple(deterministic(v) for v in value)
        case list():
            return [deterministic(v) for v in value]
        case dict():
            return {deterministic(k): deterministic(v) for k, v in value.items()}
        case _:
            return value


def migrate_and_validate(model: ValueModel, value: object) -> object:
    """A value through the model's own migration and validation, raising on rejection"""
    if isinstance(model, FormSpec):
        migrated = get_visitor(
            model, VisitorOptions(migrate_values=True, mask_values=False)
        ).to_disk(RawDiskData(value))
        errors = get_visitor(
            model, VisitorOptions(migrate_values=False, mask_values=False)
        ).validate(RawDiskData(migrated))
        if errors:
            raise ValueError(f"validation errors: {errors}")
        return migrated
    assert isinstance(model, valuespec.ValueSpec)
    migrated = model.transform_value(value)
    model.validate_datatype(migrated, "")
    model.validate_value(migrated, "")
    return migrated


# Form specs


def _form_spec_values(spec: FormSpec[Any], report: Report) -> Values:
    return _validated_form_spec_values(spec, _form_spec_candidates(spec, report))


def _validated_form_spec_values(spec: FormSpec[Any], candidates: Iterable[object]) -> Values:
    return _valid(candidates, _form_spec_validator(spec), first_only=False)


def _leaf(
    spec: FormSpec[Any], candidates: Iterable[object], variants: Sequence[object] = ()
) -> Values:
    """The first valid candidate, and with leaf variants the valid variants after it

    A leaf's alternatives are not structural: the representative is the
    first candidate the validator takes, so the variants never change it.
    """
    return _leaf_values(candidates, variants, _form_spec_validator(spec))


def _leaf_values(
    candidates: Iterable[object], variants: Sequence[object], is_valid: Callable[[object], bool]
) -> Values:
    representative = _valid(candidates, is_valid, first_only=True)
    if not _LEAF_VARIANTS.get() or not representative:
        return representative
    return _valid([*representative, *variants], is_valid, first_only=False)


def _check_macro_field(report: Report, title: object, help_text: object, values: Values) -> None:
    """Note a field promising macros whose variants lack both macro ones, i.e. refused them

    A field without any value is not noted: that is the form's business.
    """
    if not _LEAF_VARIANTS.get() or not values or MACRO in values or MACRO_IN_URL in values:
        return
    texts = [_localized(title), _localized(help_text)]
    if any("macro" in text.lower() or "$" in text for text in texts):
        report.macro_refused(texts[0] or repr(title))


def _localized(text: object) -> str:
    if text is None:
        return ""
    if isinstance(text, str):
        return text
    try:
        return str(text.localize(lambda s: s))  # type: ignore[attr-defined]
    except Exception:
        return ""


def _form_spec_validator(spec: FormSpec[Any]) -> Callable[[object], bool]:
    visitor = get_visitor(spec, VisitorOptions(migrate_values=False, mask_values=False))
    return lambda candidate: not visitor.validate(RawDiskData(candidate))


def _valid(
    candidates: Iterable[object], is_valid: Callable[[object], bool], *, first_only: bool
) -> Values:
    """The candidates the validator accepts, the first one first, or just that one

    The first accepted candidate is a node's representative: the base the
    composite above varies one element at a time, a default or the plainest
    shape by construction. The others follow in repr order, so that the
    result does not depend on the order a form happens to build its elements.
    """
    valid: dict[str, object] = {}
    for candidate in candidates:
        try:
            if not is_valid(candidate):
                continue
        except Exception:
            continue
        if first_only:
            return [candidate]
        valid.setdefault(repr(candidate), candidate)
    if not valid:
        return []
    first, *rest = valid
    return [valid[first], *(valid[key] for key in sorted(rest))]


def _form_spec_candidates(spec: Any, report: Report) -> Values:
    name = type(spec).__name__
    report.hit(name)
    values = _form_spec_values_by_name(name, spec, report)
    if values is not None:
        return values

    # Everything else is composed of the above by the visitor's recomposer: resolve it.
    recomposed = get_visitor(
        spec, VisitorOptions(migrate_values=False, mask_values=False)
    ).form_spec
    if type(recomposed).__name__ != name:
        return _form_spec_candidates(recomposed, report)

    if name not in _DEFAULT_ONLY_FORM_SPECS:
        report.unhandled_form_specs[name] = report.unhandled_form_specs.get(name, 0) + 1
    return _default_only(spec)


def _form_spec_values_by_name(name: str, spec: Any, report: Report) -> Values | None:
    match name:
        case "TransformDataForLegacyFormatOrRecomposeFunction":
            inner = _resolved(spec.wrapped_form_spec)
            return _transformed(spec.to_disk, _form_spec_values(inner, report), report)
        case "LegacyValueSpec":
            return _valuespec_values(spec.valuespec, report)
        case "TimeSpecific":
            return _form_spec_values(spec.parameter_form, report)
        case "Dictionary" | "DictionaryExtended" | "TwoColumnDictionary":
            return _dictionary_values(_dictionary_elements(spec.elements, report))
        case "Catalog":
            return _catalog_values(spec, report)
        case "CascadingSingleChoice" | "CascadingSingleChoiceExtended":
            return _cascading_values(
                [
                    (element.name, _form_spec_values(element.parameter_form, report))
                    for element in _resolved(spec.elements)
                ]
            )
        case "OptionalChoice":
            return [None, *_form_spec_values(spec.parameter_form, report)]
        case "Tuple":
            return _tuple_values([_form_spec_values(e, report) for e in spec.elements])
        case "List" | "ListExtended":
            return _list_values(_form_spec_values(spec.element_template, report))
        case "ListOfStrings":
            # One entry per string, no pair: the form drops blank and duplicate entries.
            return [[], *([v] for v in _form_spec_values(spec.string_spec, report))]
        case "ListUniqueSelection":
            return _list_unique_selection_values(spec, report)
        case "SingleChoice" | "SingleChoiceExtended":
            return _choice_names(spec)
        case "MultipleChoice" | "MultipleChoiceExtended":
            names = _choice_names(spec)
            return [[], *([[names[0]], names] if names else [])]
        case "BooleanChoice":
            return [True, False]
        case "FixedValue":
            return [spec.value]
        case "Integer" | "DataSize":
            return _leaf(spec, [*_prefill(spec), 1, 0, 10, 100], _INTEGER_VARIANTS)
        case "Float" | "Percentage":
            return _leaf(spec, [*_float_prefill(spec), 1.5, 0.0, 10.0, 100.0], _FLOAT_VARIANTS)
        case "TimeSpan":
            return _leaf(spec, [*_float_prefill(spec), 60.0, 0.0, 3600.0], _TIMESPAN_VARIANTS)
        case "SimplePassword":
            return ["secret"]
        case "Password":
            explicit = ("cmk_postprocessed", "explicit_password", (PASSWORD_ID, "secret"))
            stored = ("cmk_postprocessed", "stored_password", (STORED_PASSWORD_ID, ""))
            return _leaf(spec, [explicit], [stored])
        case _ if name in _SAMPLE_STRINGS:
            return _string_leaf(spec, report, [*_prefill(spec), *_SAMPLE_STRINGS[name]])
        case "String" | "StringAutocompleter" | "RegularExpression":
            return _string_leaf(spec, report, [*_prefill(spec), *_GENERIC_STRINGS])
        case _:
            return None


def _string_leaf(spec: Any, report: Report, candidates: Iterable[object]) -> Values:
    values = _leaf(spec, candidates, _STRING_VARIANTS)
    _check_macro_field(report, spec.title, spec.help_text, values)
    return values


def _dictionary_elements(
    elements: Mapping[str, Any], report: Report
) -> dict[str, tuple[Values, bool]]:
    """The values of every element of a dictionary form, with whether it is required"""
    values = {
        key: (_form_spec_values(_resolved(element.parameter_form), report), element.required)
        for key, element in elements.items()
    }
    for key, (element_values, required) in values.items():
        if not element_values:
            report.uncover(
                f"{'required' if required else 'optional'} element {key!r}"
                f" ({type(_resolved(elements[key].parameter_form)).__name__}) has no valid value"
            )
    return values


def _default_only(spec: FormSpec[Any]) -> Values:
    try:
        return [
            get_visitor(spec, VisitorOptions(migrate_values=False, mask_values=False)).to_disk(
                DEFAULT_VALUE
            )
        ]
    except Exception:
        return []


def _resolved(spec_or_factory: Any) -> Any:
    return spec_or_factory() if callable(spec_or_factory) else spec_or_factory


def _prefill(spec: Any) -> Values:
    prefill = getattr(spec, "prefill", None)
    return [prefill.value] if isinstance(prefill, DefaultValue) else []


def _float_prefill(spec: Any) -> Values:
    """A float form's prefill, which plug-ins like to write as an int"""
    return [float(v) if isinstance(v, int) else v for v in _prefill(spec)]


def _transformed(to_disk: Any, values: Values, report: Report) -> Values:
    transformed: Values = []
    for value in values:
        try:
            transformed.append(to_disk(value))
        except Exception as exc:
            report.drop(value, f"transforming to disk raises {exc!r}")
    return transformed


def _choice_names(spec: Any) -> list[object]:
    try:
        elements = _resolved(spec.elements)
        names = [element.name for element in elements]
    except Exception:
        return _prefill(spec)
    return sorted(names, key=repr)


def _catalog_values(spec: Any, report: Report) -> Values:
    def topic_elements(topic: Any) -> dict[str, Any]:
        if isinstance(topic.elements, dict):
            return topic.elements
        return {**group.elements for group in topic.elements}

    topics = {
        topic_name: _dictionary_values(_dictionary_elements(topic_elements(topic), report))
        for topic_name, topic in spec.elements.items()
    }
    if not all(topics.values()):
        return []
    base = {topic_name: values[0] for topic_name, values in topics.items()}
    return [
        base,
        *({**base, topic_name: v} for topic_name, values in topics.items() for v in values[1:]),
    ]


def _list_unique_selection_values(spec: Any, report: Report) -> Values:
    entries: Values = []
    for element in spec.elements:
        choice = element.parameter_form
        if hasattr(choice, "parameter_form"):  # a cascading choice element
            entries.extend(
                (choice.name, v) for v in _form_spec_values(choice.parameter_form, report)
            )
        else:
            entries.append(choice.name)
    return [[], *([entry] for entry in entries)]


# Valuespecs


def _valuespec_values(vs: valuespec.ValueSpec[Any], report: Report) -> Values:
    return _validated_valuespec_values(vs, _valuespec_candidates(vs, report))


def _validated_valuespec_values(
    vs: valuespec.ValueSpec[Any], candidates: Iterable[object]
) -> Values:
    return _valid(candidates, _valuespec_validator(vs), first_only=False)


def _one_valuespec(
    vs: valuespec.ValueSpec[Any], candidates: Iterable[object], variants: Sequence[object] = ()
) -> Values:
    """The first valid candidate, and with leaf variants the valid variants (see _leaf)"""
    return _leaf_values(candidates, variants, _valuespec_validator(vs))


def _valuespec_validator(vs: valuespec.ValueSpec[Any]) -> Callable[[object], bool]:
    def is_valid(candidate: object) -> bool:
        vs.validate_datatype(candidate, "")
        vs.validate_value(candidate, "")
        return True

    return is_valid


def _valuespec_candidates(vs: valuespec.ValueSpec[Any], report: Report) -> Values:
    # The private attributes are the only way to see a valuespec's structure
    # (compare _walk_legacy_valuespec in the config variable test helper).
    # The order matters: a subclass comes before its base, e.g. Transform (Migrate wraps
    # a Dictionary) before Dictionary, Password before TextInput, Age before Float.
    report.hit(type(vs).__name__)
    if isinstance(vs, TimeperiodValuespec):
        return _valuespec_values(vs._enclosed_valuespec, report)  # noqa: SLF001
    if isinstance(vs, valuespec.Transform):
        return [vs.from_valuespec(v) for v in _valuespec_values(vs._valuespec, report)]  # noqa: SLF001
    if isinstance(vs, valuespec.Foldable):
        return _valuespec_values(vs._valuespec, report)  # noqa: SLF001
    if isinstance(vs, valuespec.Dictionary):
        all_optional = bool(vs._optional_keys)  # noqa: SLF001
        required = set(vs._required_keys)  # noqa: SLF001
        elements = {
            key: (_valuespec_values(element, report), not all_optional or key in required)
            for key, element in vs._get_elements()  # noqa: SLF001
        }
        for key, (element_values, key_required) in elements.items():
            if not element_values:
                report.uncover(
                    f"{'required' if key_required else 'optional'} element {key!r}"
                    " has no valid value"
                )
        return [*_dictionary_values(elements), *_defaults(vs)]
    if isinstance(vs, valuespec.Tuple):
        return _tuple_values([_valuespec_values(e, report) for e in vs._elements])  # noqa: SLF001
    if isinstance(vs, valuespec.Alternative):
        return [*_valuespec_values(e, report) for e in vs._elements]  # noqa: SLF001
    if isinstance(vs, valuespec.CascadingDropdown):
        return _cascading_values(
            [
                (ident, None if sub_vs is None else _valuespec_values(sub_vs, report))
                for ident, _title, sub_vs in _choices(vs)
            ]
        )
    if isinstance(vs, valuespec.Optional):
        return [None, *_valuespec_values(vs._valuespec, report)]  # noqa: SLF001
    if isinstance(vs, valuespec.ListOf):
        return _list_values(_valuespec_values(vs._valuespec, report))  # noqa: SLF001
    if isinstance(vs, valuespec.ListOfStrings):
        # The form drops blank entries before saving (from_html_vars), so an
        # entry is the first non-blank string the element accepts.
        element = vs._valuespec  # noqa: SLF001
        candidates = [c for c in [*_defaults(element), *_GENERIC_STRINGS] if str(c).strip()]
        variants = [v for v in _STRING_VARIANTS if str(v).strip()]
        return [[], *([v] for v in _one_valuespec(element, candidates, variants))]
    if isinstance(vs, valuespec.ListOfMultiple):
        return [
            {},
            *(
                {ident: values[0]}
                for ident, sub_vs in vs._choice_dict.items()  # noqa: SLF001
                if (values := _valuespec_values(sub_vs, report))
            ),
        ]
    if isinstance(vs, valuespec.DropdownChoice):
        return [*_defaults(vs), *(ident for ident, _title in _choices(vs))]
    if isinstance(vs, valuespec.ElementSelection):
        # Its default is the first element in load order, which varies between runs:
        # every element, sorted, so e.g. each check plug-in of an enforced service's group.
        try:
            selectable = sorted(vs.get_elements())
        except Exception:
            selectable = []
        return [*_defaults(vs), *selectable]
    if isinstance(vs, valuespec.ListChoice):
        try:
            vs.load_elements()
            idents = [ident for ident, _title in vs._elements]  # noqa: SLF001
        except Exception:
            idents = []
        return [[], *([[idents[0]], idents] if idents else [])]
    if isinstance(vs, valuespec.Checkbox):
        return [True, False]
    if isinstance(vs, valuespec.FixedValue):
        return _defaults(vs)
    if isinstance(vs, valuespec.Integer | valuespec.Age):
        return _one_valuespec(vs, [*_defaults(vs), 1, 0, 10, 100], _INTEGER_VARIANTS)
    if isinstance(vs, valuespec.Float | valuespec.TimeSpan):
        number_variants: Sequence[object] = (
            _TIMESPAN_VARIANTS if isinstance(vs, valuespec.TimeSpan) else _FLOAT_VARIANTS
        )
        return _one_valuespec(vs, [*_float_defaults(vs), 1.5, 0.0, 60.0, 3600.0], number_variants)
    if isinstance(vs, valuespec.Password):
        return _one_valuespec(vs, [*_defaults(vs), "secret"])
    if isinstance(vs, valuespec.TextInput):
        values = _one_valuespec(vs, [*_defaults(vs), *_GENERIC_STRINGS], _STRING_VARIANTS)
        _check_macro_field(report, vs.title(), vs.help(), values)
        return values
    if isinstance(vs, valuespec.Labels):
        return [{}, {"cmk/example": "value"}, *(_LABELS_VARIANTS if _LEAF_VARIANTS.get() else ())]
    if isinstance(vs, valuespec.AbsoluteDate):
        # its default is "now"
        return _one_valuespec(vs, [1700000000.0, None], _DATE_VARIANTS)
    if isinstance(vs, valuespec.TimeofdayRange):
        return _validated_valuespec_values(
            vs, [*_defaults(vs), ((0, 0), (24, 0)), ((8, 30), (17, 0)), None]
        )
    if isinstance(vs, valuespec.IconSelector):
        # An icon name, or an icon with an emblem: the ones the seeded site offers
        # (site_stand_in.py), the stand-in's theme directory holds nothing else.
        return _validated_valuespec_values(
            vs, [*_defaults(vs), None, "checkmark", {"icon": "checkmark", "emblem": "search"}]
        )

    name = type(vs).__name__
    if name not in _DEFAULT_ONLY_VALUESPECS:
        report.unhandled_valuespecs[name] = report.unhandled_valuespecs.get(name, 0) + 1
    return _defaults(vs)


def _defaults(vs: valuespec.ValueSpec[Any]) -> Values:
    values: Values = []
    for default in (vs.default_value, vs.canonical_value):
        try:
            values.append(default())
        except Exception:
            continue
    return values


def _float_defaults(vs: valuespec.ValueSpec[Any]) -> Values:
    """A float valuespec's defaults, which plug-ins like to write as ints; the form writes floats"""
    return [
        float(v) if isinstance(v, int) and not isinstance(v, bool) else v for v in _defaults(vs)
    ]


def _choices(vs: Any) -> list[Any]:
    try:
        return sorted(vs.choices(), key=lambda choice: repr(choice[0]))
    except Exception:
        return []


# Shapes


def _dictionary_values(elements: Mapping[str, tuple[Values, bool]]) -> Values:
    """Only the required keys, every key, and each key's alternatives on the required ones

    The alternatives of a key go on top of the smallest base, so a value stays
    readable and the data does not grow with the square of the dictionary size.
    """
    if any(not values and required for values, required in elements.values()):
        return []
    with_values = {key: values for key, (values, _required) in elements.items() if values}
    base_all = {key: values[0] for key, values in with_values.items()}
    base_required = {key: v for key, v in base_all.items() if elements[key][1]}
    return [
        base_required,
        base_all,
        *({**base_required, key: v} for key, values in with_values.items() for v in values[1:]),
    ]


def _cascading_values(branches: Sequence[tuple[object, Values | None]]) -> Values:
    """Every choice with its branch's first value, every distinct branch's
    other values under the first choice that has it

    A renamed or dropped choice is what a migration trips over, so every
    name is there. A branch's migration is the same code for every choice
    whose branch yields the same values (a form built in a loop over
    instance types, say), so its other values are paired with one of those
    choices: the pairs would otherwise grow with choices times values.
    Two branches of different forms that yield the same values are covered
    once as well; the migration under test is a function of the value.
    A choice without a branch is its bare name.
    """
    seen: set[str] = set()
    values: Values = []
    for name, branch in branches:
        if branch is None:
            values.append(name)
            continue
        if not branch:
            continue
        values.append((name, branch[0]))
        if (key := repr(branch)) not in seen:
            seen.add(key)
            values.extend((name, v) for v in branch[1:])
    return values


def _tuple_values(elements: Sequence[Values]) -> Values:
    if not all(elements):
        return []
    base = [values[0] for values in elements]
    return [
        tuple(base),
        *(
            (*base[:index], v, *base[index + 1 :])
            for index, values in enumerate(elements)
            for v in values[1:]
        ),
    ]


def _list_values(element_values: Values) -> Values:
    return [
        [],
        *([v] for v in element_values),
        *([[element_values[0], element_values[0]]] if element_values else []),
    ]
