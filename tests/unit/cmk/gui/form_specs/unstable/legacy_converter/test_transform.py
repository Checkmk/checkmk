#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from collections.abc import Callable
from typing import Any

from cmk.gui.form_specs.unstable.legacy_converter import (
    TransformDataForLegacyFormatOrRecomposeFunction,
    without_help_text,
)
from cmk.rulesets.v1 import Help, Title
from cmk.rulesets.v1.form_specs import FormSpec, Integer


def _identity(value: object) -> object:
    return value


def _transform(
    wrapped_form_spec: FormSpec[Any] | Callable[[], FormSpec[Any]],
    help_text: Help | None = None,
) -> TransformDataForLegacyFormatOrRecomposeFunction:
    return TransformDataForLegacyFormatOrRecomposeFunction(
        wrapped_form_spec=wrapped_form_spec,
        from_disk=_identity,
        to_disk=_identity,
        help_text=help_text,
    )


def _wrapped(form_spec: FormSpec[Any]) -> FormSpec[Any]:
    assert isinstance(form_spec, TransformDataForLegacyFormatOrRecomposeFunction)
    wrapped = form_spec.wrapped_form_spec
    return wrapped() if callable(wrapped) else wrapped


def test_without_help_text_keeps_the_title_of_a_plain_form_spec() -> None:
    stripped = without_help_text(Integer(title=Title("Plain"), help_text=Help("Plain help")))

    assert stripped.help_text is None
    assert stripped.title == Title("Plain")


def test_without_help_text_looks_through_transforms() -> None:
    stripped = without_help_text(_transform(_transform(Integer(help_text=Help("Innermost help")))))

    assert _wrapped(_wrapped(stripped)).help_text is None


def test_without_help_text_strips_only_the_help_text_that_is_resolved() -> None:
    stripped = without_help_text(
        _transform(Integer(help_text=Help("Wrapped help")), help_text=Help("Explicit help"))
    )

    assert stripped.help_text is None
    assert _wrapped(stripped).help_text == Help("Wrapped help")


def test_without_help_text_looks_through_lazy_wrapped_form_spec() -> None:
    stripped = without_help_text(_transform(lambda: Integer(help_text=Help("Lazy help"))))

    assert _wrapped(stripped).help_text is None
