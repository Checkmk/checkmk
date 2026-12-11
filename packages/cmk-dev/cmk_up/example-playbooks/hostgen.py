# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
# TODO: typing debt imported with cmk-werk-zeug, burn it down
# mypy: disable-error-code="type-arg"
"""Host and service generators for cmk-up playbooks (see 10-advanced-scripting.yaml).

A plain module: import it in a playbook with `imports: {hg: ./hostgen.py}`
and call it from a snippet, passing the snippet's seeded `random` along.
Test it on its own with `python3 -m doctest -v hostgen.py`.
"""

import random

ROLES = ("web", "db", "cache", "proxy")
STATES = {"OK": 7, "WARN": 2, "CRIT": 1}


def names(rng: random.Random, count: int, domain: str = "lab.example") -> list[str]:
    """`count` host names `<role>-<nn>.<domain>`, numbered per role.

    >>> names(random.Random(0), 3)
    ['proxy-01.lab.example', 'proxy-02.lab.example', 'web-01.lab.example']
    >>> names(random.Random(0), 3) == names(random.Random(0), 3)
    True
    """
    roles = [rng.choice(ROLES) for _ in range(count)]
    return [f"{role}-{roles[: idx + 1].count(role):02}.{domain}" for idx, role in enumerate(roles)]


def services(rng: random.Random, count: int, weights: dict[str, int] | None = None) -> list[dict]:
    """`count` faked services `Check <n>` with weighted random states.

    >>> [s["state"] for s in services(random.Random(1), 4)]
    ['OK', 'WARN', 'WARN', 'OK']
    >>> services(random.Random(1), 1, {"CRIT": 1})[0]
    {'name': 'Check 1', 'state': 'CRIT', 'summary': 'generated check 1 of 1'}
    """
    table = weights or STATES
    return [
        {
            "name": f"Check {n}",
            "state": rng.choices(list(table), weights=list(table.values()))[0],
            "summary": f"generated check {n} of {count}",
        }
        for n in range(1, count + 1)
    ]
