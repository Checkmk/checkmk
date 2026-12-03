#!/usr/bin/env python3
# Copyright (C) 2025 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import base64
import datetime as dt
import ipaddress
import json
import re
from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from typing import Annotated, ClassVar, Literal, overload, override, Self

from annotated_types import Ge
from pydantic import (
    AfterValidator,
    Discriminator,
    Field,
    GetCoreSchemaHandler,
    GetJsonSchemaHandler,
    model_validator,
    PlainSerializer,
    PlainValidator,
    ValidationInfo,
)
from pydantic.json_schema import JsonSchemaValue
from pydantic_core import core_schema, CoreSchema

from cmk.ccc.exceptions import MKGeneralException
from cmk.ccc.hostaddress import HostName
from cmk.gui.config import active_config
from cmk.gui.exceptions import MKUserError
from cmk.gui.fields.fields_filter import FieldsFilter, parse_fields_filter
from cmk.gui.fields.utils import tree_to_expr
from cmk.gui.openapi.framework import QueryParam
from cmk.gui.openapi.framework.model import api_field, api_model
from cmk.gui.openapi.framework.model.converter import folder_tree_of, TypedPlainValidator
from cmk.gui.openapi.framework.model.omitted import ApiOmitted
from cmk.gui.valuespec import TimerangeValue
from cmk.gui.watolib.hosts_and_folders import Folder, FolderTree
from cmk.livestatus_client.expressions import has_lookaround, NothingExpression, QueryExpression
from cmk.livestatus_client.types import Column, Table

type AnnotatedHostName = Annotated[
    HostName,
    TypedPlainValidator(str, HostName.parse),
    PlainSerializer(str, return_type=str),
]


def reject_blank[StrT: str](value: StrT) -> StrT:
    if not value.strip():
        raise ValueError("must not be blank")
    return value


type NonBlankStr = Annotated[str, AfterValidator(reject_blank)]

# without alpha channel, either 3 or 6 hex digits
type ColorHex = Annotated[str, Field(pattern=r"^#(?:[0-9A-Fa-f]{3}){1,2}$")]


class BinaryBase64(bytes):
    """Binary data encoded as base64 for use in REST API responses.

    Serializes to {"value_type": "binary_base64", "value": "<base64>"}.
    Validates from either raw bytes or the wire-format dict.
    """

    @classmethod
    def __get_pydantic_core_schema__(
        cls, _source_type: CoreSchema, _handler: GetCoreSchemaHandler
    ) -> CoreSchema:
        return core_schema.no_info_plain_validator_function(
            cls._validate,
            serialization=core_schema.plain_serializer_function_ser_schema(
                cls._serialize,
                info_arg=False,
                return_schema=core_schema.dict_schema(),
            ),
        )

    @classmethod
    def __get_pydantic_json_schema__(
        cls, _core_schema: CoreSchema, _handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        return {
            "type": "object",
            "properties": {
                "value_type": {
                    "const": "binary_base64",
                    "description": "Indicates that the value is base64-encoded binary data",
                },
                "value": {"type": "string", "description": "Base64-encoded binary data"},
            },
            "required": ["value_type", "value"],
        }

    @classmethod
    def _validate(cls, v: object) -> BinaryBase64:
        if isinstance(v, bytes):
            return cls(v)
        if (
            isinstance(v, dict)
            and v.get("value_type") == "binary_base64"
            and isinstance(v.get("value"), str)
        ):
            return cls(base64.decodebytes(v["value"].encode("ascii")))
        raise ValueError(f"Expected bytes or binary_base64 dict, got {v!r}")

    @classmethod
    def _serialize(cls, v: BinaryBase64) -> dict[str, str]:
        return {
            "value_type": "binary_base64",
            "value": base64.encodebytes(bytes(v)).decode("ascii"),
        }


type LivestatusValue = (
    str
    | int
    | float
    | bool
    | None
    | dict[str, LivestatusValue]
    | list[LivestatusValue]
    | BinaryBase64
)


def _validate_regex(value: str) -> str:
    """Check if the value is a valid regex."""
    try:
        re.compile(value)
    except re.error as e:
        raise ValueError(str(e)) from e
    return value


def _validate_livestatus_regex(value: str) -> str:
    _validate_regex(value)
    if has_lookaround(value):
        raise ValueError("Livestatus does not support look-arounds.")
    if "\n" in value:
        raise ValueError("The regular expression must not contain a line break.")
    return value


type LivestatusRegex = Annotated[str, AfterValidator(_validate_livestatus_regex)]


class RegexString(str):
    """Normal string that is validated as a regex."""

    @classmethod
    def __get_pydantic_core_schema__(
        cls, _source_type: CoreSchema, _handler: GetCoreSchemaHandler
    ) -> CoreSchema:
        return core_schema.no_info_after_validator_function(
            _validate_regex, core_schema.str_schema()
        )

    @classmethod
    def __get_pydantic_json_schema__(
        cls, core_schema: CoreSchema, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        json_schema = handler(core_schema)
        json_schema.setdefault("format", "regex")
        return json_schema


def _validate_ipv4(value: str) -> str:
    """Check if the value is a valid IPv4 address."""
    ipaddress.IPv4Address(value)
    return value


class IPv4String(str):
    """Normal string that is validated as an IPv4 address."""

    @classmethod
    def __get_pydantic_core_schema__(
        cls, _source_type: CoreSchema, _handler: GetCoreSchemaHandler
    ) -> CoreSchema:
        return core_schema.no_info_after_validator_function(
            _validate_ipv4, core_schema.str_schema()
        )

    @classmethod
    def __get_pydantic_json_schema__(
        cls, core_schema: CoreSchema, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        json_schema = handler(core_schema)
        json_schema.setdefault("format", "ipv4")
        return json_schema


type _ValidatedFieldsFilter = Annotated[FieldsFilter, TypedPlainValidator(str, parse_fields_filter)]
type FieldsFilterType = Annotated[
    _ValidatedFieldsFilter | ApiOmitted,
    QueryParam(
        description="""The fields to include/exclude.

The syntax is a comma-separated list of field paths.
Each field path is a sequence of field names separated by a tilde (`~`).
Field names may contain alphanumeric characters, dashes (`-`) and underscores (`_`).
The field path may be followed by a list of subfields enclosed in parentheses (`(` and `)`).

The outermost fields must be enclosed in parentheses and may be prefixed with an exclamation mark (`!`) to negate the selection.

Examples:
- `(ipaddress)` selects the field `ipaddress`, all other fields will be omitted.
- `!(ipaddress)` excludes the field `ipaddress`, all other fields will be included.
- `(ipaddress,ipv6address)` selects only the fields `ipaddress` and `ipv6address`.
- `(attributes~ipaddress)` selects the field `ipaddress` within `attributes`, all other fields (not just within attributes) will be omitted.
- `(attributes(ipaddress,ipv6address))` selects the fields `ipaddress` and `ipv6address` within `attributes`, again all other fields will be omitted.
- `!(extensions~attributes(ipaddress,ipv6address))` excludes the fields `ipaddress` and `ipv6address` within `attributes` under `extensions`, all other fields will be included.
""",
        example="(id)",
    ),
]


class _FolderValidation:
    @staticmethod
    def _normalize_folder(folder_id: str) -> str:
        r"""Normalizes a folder representation.

        This means replacing the separators with slashes, and stripping extra ones.
        The leading separator will also be removed!

        Examples:

            >>> _FolderValidation._normalize_folder("\\")
            ''

            >>> _FolderValidation._normalize_folder("~")
            ''

            >>> _FolderValidation._normalize_folder("/foo/bar")
            'foo/bar'

            >>> _FolderValidation._normalize_folder("\\foo\\bar")
            'foo/bar'

            >>> _FolderValidation._normalize_folder("~foo~bar")
            'foo/bar'

            >>> _FolderValidation._normalize_folder("/foo/bar/")
            'foo/bar'
        """
        for sep in ("\\", "~"):
            folder_id = folder_id.replace(sep, "/")

        return folder_id.strip("/")

    @staticmethod
    def _is_hex(hex_string: str) -> bool:
        try:
            int(hex_string, 16)
            return True
        except ValueError:
            return False

    @classmethod
    def validate(cls, value: str, info: ValidationInfo[object]) -> Folder:
        return cls.validate_in_tree(value, folder_tree_of(info))

    @classmethod
    def validate_in_tree(cls, value: str, tree: FolderTree) -> Folder:
        try:
            if cls._is_hex(value):
                return tree._by_id(value)  # noqa: SLF001

            value = cls._normalize_folder(value)
            if value == "":
                return tree.root_folder()

            return tree.folder(value)
        except (MKGeneralException, MKUserError) as e:
            raise ValueError(str(e)) from e

    @staticmethod
    def serialize(value: Folder) -> str:
        return "/" + value.path()


type AnnotatedFolder = Annotated[
    Folder,
    TypedPlainValidator(str, _FolderValidation.validate),
    PlainSerializer(_FolderValidation.serialize, return_type=str),
]

type _ZeroOrPositiveInt = Annotated[int, Ge(0)]


@api_model
class _BaseTimerangeValue(ABC):
    @abstractmethod
    def to_internal(self) -> TimerangeValue:
        """Convert the timerange value to an internal representation."""
        raise NotImplementedError


@api_model
class _TimerangeGraph(_BaseTimerangeValue):
    timerange_type: Literal["graph"] = api_field(
        serialization_alias="type", description="Select a predefined graph timerange."
    )
    duration: Annotated[int, Ge(1)] = api_field(description="The duration in seconds.")

    def __post_init__(self) -> None:
        for timerange in active_config.graph_timeranges:
            if timerange["duration"] == self.duration:
                return

        raise ValueError("The selected graph timerange does not exist.")

    @override
    def to_internal(self) -> TimerangeValue:
        return self.duration


@api_model
class _TimerangeAge(_BaseTimerangeValue):
    timerange_type: Literal["age"] = api_field(
        serialization_alias="type", description="Manually define a relative timerange."
    )
    days: _ZeroOrPositiveInt | ApiOmitted = api_field(
        description="The number of days to look back.",
        default_factory=ApiOmitted,
    )
    hours: _ZeroOrPositiveInt | ApiOmitted = api_field(
        description="The number of hours to look back.",
        default_factory=ApiOmitted,
    )
    minutes: _ZeroOrPositiveInt | ApiOmitted = api_field(
        description="The number of minutes to look back.",
        default_factory=ApiOmitted,
    )
    seconds: _ZeroOrPositiveInt | ApiOmitted = api_field(
        description="The number of seconds to look back.",
        default_factory=ApiOmitted,
    )

    @model_validator(mode="after")
    def _validate(self) -> Self:
        if not any(
            (
                self.days,
                self.hours,
                self.minutes,
                self.seconds,
            )
        ):
            raise ValueError("At least one of days, hours, minutes or seconds must be set.")
        return self

    @override
    def to_internal(self) -> TimerangeValue:
        age = self.seconds or 0
        age += (self.minutes or 0) * 60
        age += (self.hours or 0) * 3600
        age += (self.days or 0) * 86400
        return "age", age

    @classmethod
    def from_seconds(cls, duration: int) -> _TimerangeAge:
        return cls(
            timerange_type="age",
            days=duration // 86400,
            hours=(duration % 86400) // 3600,
            minutes=(duration % 3600) // 60,
            seconds=duration % 60,
        )


@api_model
class _TimerangeDate(_BaseTimerangeValue):
    timerange_type: Literal["date"] = api_field(
        serialization_alias="type", description="Manually define a fixed timerange."
    )
    start: dt.date = api_field(
        description="The start date in ISO format (YYYY-MM-DD).",
    )
    end: dt.date = api_field(
        description="The end date in ISO format (YYYY-MM-DD).",
    )

    @staticmethod
    def _date_to_timestamp(value: dt.date) -> float:
        """Convert a date to a UTC timestamp."""
        return dt.datetime(
            year=value.year, month=value.month, day=value.day, tzinfo=dt.UTC
        ).timestamp()

    @override
    def to_internal(self) -> TimerangeValue:
        return "date", (self._date_to_timestamp(self.start), self._date_to_timestamp(self.end))


@api_model
class _TimerangeDateTime(_BaseTimerangeValue):
    timerange_type: Literal["time"] = api_field(
        serialization_alias="type", description="Manually define a fixed timerange with UTC times."
    )
    start: dt.datetime = api_field(
        description="The start date and time in ISO format (YYYY-MM-DDTHH:MM:SS).",
    )
    end: dt.datetime = api_field(
        description="The end date and time in ISO format (YYYY-MM-DDTHH:MM:SS).",
    )

    @override
    def to_internal(self) -> TimerangeValue:
        return "date", (self.start.timestamp(), self.end.timestamp())


@api_model
class _TimerangePredefined(_BaseTimerangeValue):
    # NOTE: these are more user-friendly names for the timeranges defined in the Timerange ValueSpec
    type _Predefined = Literal[
        "last_4_hours",
        "last_25_hours",
        "last_8_days",
        "last_35_days",
        "last_400_days",
        "today",
        "yesterday",
        "7_days_ago",
        "8_days_ago",
        "this_week",
        "last_week",
        "2_weeks_ago",
        "this_month",
        "last_month",
        "this_year",
        "last_year",
    ]
    MAPPING: ClassVar[Mapping[_Predefined, TimerangeValue]] = {
        "last_4_hours": "4h",
        "last_25_hours": "25h",
        "last_8_days": "8d",
        "last_35_days": "35d",
        "last_400_days": "400d",
        "today": "d0",
        "yesterday": "d1",
        "7_days_ago": "d7",
        "8_days_ago": "d8",
        "this_week": "w0",
        "last_week": "w1",
        "2_weeks_ago": "w2",
        "this_month": "m0",
        "last_month": "m1",
        "this_year": "y0",
        "last_year": "y1",
    }
    timerange_type: Literal["predefined"] = api_field(
        serialization_alias="type", description="Select a predefined timerange."
    )
    value: _Predefined = api_field(description="The timerange.")

    @override
    def to_internal(self) -> TimerangeValue:
        return self.MAPPING[self.value]


type TimerangeModel = Annotated[
    _TimerangePredefined | _TimerangeGraph | _TimerangeAge | _TimerangeDate,
    Discriminator("timerange_type"),
]
type TimerangeWithTimesModel = Annotated[
    _TimerangePredefined | _TimerangeGraph | _TimerangeAge | _TimerangeDate | _TimerangeDateTime,
    Discriminator("timerange_type"),
]


@overload
def timerange_from_internal(
    timerange: TimerangeValue, with_times: Literal[False] = False
) -> TimerangeModel: ...


@overload
def timerange_from_internal(
    timerange: TimerangeValue, with_times: Literal[True]
) -> TimerangeWithTimesModel: ...


def timerange_from_internal(
    timerange: TimerangeValue, with_times: bool = False
) -> TimerangeModel | TimerangeWithTimesModel:
    """Convert an internal timerange value to the API model."""
    match timerange:
        case str() as lookup:
            for key, value in _TimerangePredefined.MAPPING.items():
                if lookup == value:
                    return _TimerangePredefined(timerange_type="predefined", value=key)
        case int() as duration:
            # A stored duration that is no longer one of the configured graph time ranges (an admin
            # edited or removed it under Setup > Global settings > Graph time ranges) would fail
            # _TimerangeGraph validation. Emit it as a plain relative age instead, so the widget
            # still renders "now - duration" rather than erroring on dashboard load or data fetch.
            if any(tr["duration"] == duration for tr in active_config.graph_timeranges):
                return _TimerangeGraph(timerange_type="graph", duration=duration)
            return _TimerangeAge.from_seconds(duration)
        # mypy doesn't understand that this can only be an int
        case ("age", age) if isinstance(age, int):
            return _TimerangeAge.from_seconds(age)
        case ("date", (start, end)):
            return _TimerangeDate(
                timerange_type="date",
                start=dt.date.fromtimestamp(start),
                end=dt.date.fromtimestamp(end),
            )
        case ("time", (start, end)) if with_times:
            return _TimerangeDateTime(
                timerange_type="time",
                start=dt.datetime.fromtimestamp(start, dt.UTC),
                end=dt.datetime.fromtimestamp(end, dt.UTC),
            )
    raise ValueError(f"Invalid timerange value: {timerange}")


def parse_query_expression(
    table: type[Table], value: object, *, allow_empty: bool = False
) -> QueryExpression:
    """Parse and validate a Livestatus filter expression against a call-time table.

    This is the single owner of the wire-value filter rules, shared by the
    static-table `query_expression_validator` factory and the dynamic-table
    endpoint. It hides JSON-string vs dict handling, empty-value handling
    (`NothingExpression`), the `tree_to_expr` wiring, and normalization of
    every failure to `ValueError`. The `table` is supplied at call time, so
    column names are validated against whichever table the caller passes.

    Args:
        table: A Livestatus Table class used to validate column names.
        value: Either a JSON string or an already-deserialized dict.
        allow_empty: If True, an empty dict or empty string is accepted and
            treated as NothingExpression (no filter applied).
    """
    if not isinstance(value, str | dict):
        raise ValueError(f"Expected str or dict, got {value!r}")
    if allow_empty and (not value or value == "{}"):
        return NothingExpression()
    if isinstance(value, str):
        try:
            data: Mapping[str, object] = json.loads(value)
        except json.JSONDecodeError as e:
            raise ValueError(f"Invalid JSON query expression: {e}") from e
    else:
        data = value
    try:
        return tree_to_expr(data, table)
    except (ValueError, KeyError) as e:
        raise ValueError(str(e)) from e


def parse_columns(
    table: type[Table], value: object, *, mandatory: Sequence[str] = ()
) -> list[Column]:
    """Validate column names against a call-time table and resolve them to Columns.

    This is the single owner of the wire-value column rules, shared by the
    static-table `columns_validator` factory and the dynamic-table endpoint. It
    hides column-name validation against `table.__columns__()`, prepending any
    missing mandatory columns in order, and resolving names to `Column` objects.
    The `table` is supplied at call time.

    Args:
        table: A Livestatus Table class used to validate column names.
        value: The list of column-name strings to validate.
        mandatory: Column names that must always be present; prepended in order
            if absent. These are assumed to be valid columns of `table` and are
            NOT re-validated here (the `columns_validator` factory checks them
            eagerly at annotation time); an unknown mandatory name surfaces as an
            `AttributeError` from column resolution, not a `ValueError`. Callers
            that accept `Column` objects normalize them to names before calling.
    """
    if not isinstance(value, list):
        raise ValueError(f"Expected list, got {type(value).__name__!r}")
    valid_columns = set(table.__columns__())
    columns: list[str] = []
    for item in value:
        if not isinstance(item, str):
            raise ValueError(f"Expected str column name, got {type(item).__name__!r}")
        if item not in valid_columns:
            raise ValueError(f"Unknown column {item!r} for table {table.__tablename__!r}")
        columns.append(item)
    for mand in reversed(mandatory):
        if mand not in columns:
            columns.insert(0, mand)
    return [getattr(table, col) for col in columns]


def query_expression_validator(table: type[Table], *, allow_empty: bool = False) -> PlainValidator:
    """Returns a pydantic PlainValidator that parses and validates a JSON Livestatus query expression string.

    Equivalent to the marshmallow-based `query_field` for use in the new dataclass-based
    framework. Intended to be used inside an Annotated type alias:

        type MyQueryAlias = Annotated[QueryExpression, query_expression_validator(MyTable)]

    Accepts either a JSON string (e.g. from a query parameter) or an already-deserialized
    dict (e.g. from a JSON request body), validates the column names against the given table,
    and returns a QueryExpression.

    Note: The table class must be exported from `cmk.livestatus_client.tables` for column
    validation to work.

    Args:
        table: A Livestatus Table class used to validate column names in the expression.
        allow_empty: If True, an empty dict or empty string is accepted and treated as
            NothingExpression (no filter applied). Matches the behavior of the legacy
            marshmallow query_field.

    Example JSON value:
        '{"op": "=", "left": "event_host", "right": "myhost"}'
        '{"op": "and", "expr": [{"op": "=", "left": "event_host", "right": "myhost"}, {"op": "~", "left": "event_text", "right": "error"}]}'
    """

    def _parse(value: object) -> QueryExpression:
        return parse_query_expression(table, value, allow_empty=allow_empty)

    return PlainValidator(func=_parse, json_schema_input_type=str | dict[str, object])


def columns_validator(
    table: type[Table],
    mandatory: list[Column | str] | None = None,
) -> PlainValidator:
    """Returns a pydantic PlainValidator that validates a list of Livestatus column names.

    Equivalent to the marshmallow-based `column_field` for use in the new dataclass-based
    framework. Intended to be used inside an annotation:
    `Annotated[list[Column], columns_validator(Hosts, mandatory=[Hosts.name])]`

    Accepts a list of column-name strings, validates each against the table, converts to Column
    objects, and prepends any mandatory columns that are missing from the list.

    Args:
        table:     A Livestatus Table class used to validate column names.
        mandatory: Columns that must always be present; prepended in order if absent.
    """
    _mandatory: list[str] = []
    if mandatory:
        for col in mandatory:
            name = col.name if isinstance(col, Column) else col
            if name not in table.__columns__():
                raise ValueError(
                    f"Mandatory column {name!r} is not a column of table {table.__tablename__!r}"
                )
            _mandatory.append(name)

    def _parse(value: object) -> list[Column]:
        return parse_columns(table, value, mandatory=_mandatory)

    return PlainValidator(func=_parse, json_schema_input_type=list[str])
