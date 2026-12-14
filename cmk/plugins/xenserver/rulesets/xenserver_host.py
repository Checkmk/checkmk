#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from cmk.rulesets.v1 import Title
from cmk.rulesets.v1.form_specs import (
    DefaultValue,
    DictElement,
    Dictionary,
    Float,
    LevelDirection,
    SimpleLevels,
)
from cmk.rulesets.v1.rule_specs import CheckParameters, HostAndItemCondition, Topic


def _upper_levels(title: Title, warn: float, crit: float, unit: str) -> SimpleLevels[float]:
    return SimpleLevels(
        title=title,
        level_direction=LevelDirection.UPPER,
        form_spec_template=Float(unit_symbol=unit),
        prefill_fixed_levels=DefaultValue((warn, crit)),
    )


def _parameter_form() -> Dictionary:
    return Dictionary(
        elements={
            "memory_upper": DictElement(
                parameter_form=_upper_levels(Title("Memory usage"), 80.0, 90.0, "%"),
            ),
            "cpu_upper": DictElement(
                parameter_form=_upper_levels(Title("CPU utilization"), 80.0, 90.0, "%"),
            ),
            "load_per_cpu_upper": DictElement(
                parameter_form=_upper_levels(Title("Load per CPU"), 3.0, 4.0, ""),
            ),
            "clock_offset_upper": DictElement(
                parameter_form=_upper_levels(
                    Title("Clock offset to the Checkmk server"), 30.0, 60.0, "s"
                ),
            ),
        }
    )


rule_spec_xenserver_host = CheckParameters(
    name="xenserver_host",
    title=Title("Citrix XenServer host"),
    topic=Topic.VIRTUALIZATION,
    parameter_form=_parameter_form,
    condition=HostAndItemCondition(item_title=Title("Host name")),
)
