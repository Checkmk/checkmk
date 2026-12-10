#!/usr/bin/env python3
# Copyright (C) 2023 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.


import pytest

from cmk.werks.flavor.cmk.config import CmkConfig
from cmk.werks.tool.convert import werkv1_to_werkv2, werkv2_to_werkv3
from cmk.werks.tool.parse import WerkV2ParseResult, WerkV3ParseResult

WERK_V1_SIMPLE = """Title: Simple Title
Class: fix
Compatible: compat
Component: wato
Date: 1500000000
Edition: cre
Level: 1
Version: 2.2.0p1

Short description

H2: headline

LI: one
LI: two

C+:
code
C-:

smth
"""

WERK_V1_SIMPLE_RESULT = """[//]: # (werk v2)
# Simple Title

key | value
--- | ---
compatible | yes
version | 2.2.0p1
date | 2017-07-14T02:40:00+00:00
level | 1
class | fix
component | wato
edition | cre

Short description

## headline

* one
* two

```
code
```

smth"""

WERK_V1 = """Title: Fix rule analyzation issues on service object parameter page
Class: fix
Compatible: compat
Component: wato
Date: 1576509403
Edition: cre
Knowledge: undoc
Level: 1
State: unknown
Version: 2.0.0i1

Two issues on the object parameter page have been fixed:

The links to the rules that are used to create "Classical active and passive
Monitoring checks" services on the WATO "Parameters of service" page could
be wrong in case there were disabled rules on top of the rule list.

The effective settings of rulesets could be displayed with a wrong value.

F+:
{
   ...
}
F-:

F+:filename
content
F-:


C+:
code
C-:

NL: first
OM:omd start
RP:reboot

LI: check_mk_agent.aix
LI: check_mk_agent.freebsd
LI: check_mk_agent.macosx

"""

WERK_V1_RESULT = """[//]: # (werk v2)
# Fix rule analyzation issues on service object parameter page

key | value
--- | ---
compatible | yes
version | 2.0.0i1
date | 2019-12-16T15:16:43+00:00
level | 1
class | fix
component | wato
edition | cre

Two issues on the object parameter page have been fixed:

The links to the rules that are used to create "Classical active and passive
Monitoring checks" services on the WATO "Parameters of service" page could
be wrong in case there were disabled rules on top of the rule list.

The effective settings of rulesets could be displayed with a wrong value.

```
{
   ...
}
```

`filename`
```
content
```


```
code
```

1. first
OMD[mysite]:~$ omd start
root@linux:~# reboot

* check_mk_agent.aix
* check_mk_agent.freebsd
* check_mk_agent.macosx"""


_DEFAULTS = {"compatible": "compat", "edition": "cre"}


def test_convert_werk_simple() -> None:
    assert werkv1_to_werkv2(WERK_V1, 1234, _DEFAULTS) == WERK_V1_RESULT


def test_roundtrip() -> None:
    assert werkv1_to_werkv2(WERK_V1_SIMPLE, 1234, _DEFAULTS) == WERK_V1_SIMPLE_RESULT


def test_a_v1_werk_without_compatibility_gets_the_default() -> None:
    werk_v1 = WERK_V1_SIMPLE.replace("Compatible: compat\n", "")

    assert "compatible | yes\n" in werkv1_to_werkv2(werk_v1, 1234, _DEFAULTS)


def test_a_v1_werk_with_an_unknown_compatibility_is_rejected() -> None:
    werk_v1 = WERK_V1_SIMPLE.replace("Compatible: compat\n", "Compatible: maybe\n")

    with pytest.raises(ValueError, match="got 'maybe'"):
        werkv1_to_werkv2(werk_v1, 1234, _DEFAULTS)


def test_a_v1_line_without_a_key_is_rejected() -> None:
    werk_v1 = WERK_V1_SIMPLE.replace("Class: fix\n", "Class fix\n")

    with pytest.raises(RuntimeError, match="Can not parse line 'Class fix' of werk 1234"):
        werkv1_to_werkv2(werk_v1, 1234, _DEFAULTS)


def test_werkv2_to_werkv3_maps_the_edition() -> None:
    werk = WerkV2ParseResult({"id": "1234", "edition": "cre", "class": "fix"}, "A description.")

    config = CmkConfig(
        flavor="cmk",
        components=[],
        classes=[],
        levels=[],
        compatible=[],
        online_url="",
        current_version="3.0.0-beta.1",
        editions=[],
        edition_components={},
    )

    converted = werkv2_to_werkv3(werk, config)

    assert converted == WerkV3ParseResult(
        {"id": "1234", "edition": "community", "class": "fix"}, "A description."
    )
