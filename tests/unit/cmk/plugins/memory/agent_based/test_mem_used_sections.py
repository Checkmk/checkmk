#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.


import pytest

from cmk.agent_based.v2 import StringTable
from cmk.plugins.lib.memory import SectionMemUsed
from cmk.plugins.memory.agent_based.mem_used_sections import (
    parse_freebsd_mem,
    parse_macos_mem,
    parse_openbsd_mem,
    parse_solaris_mem,
)


@pytest.mark.parametrize(
    "string_table, expected_result",
    [
        (
            [
                ["MemTotal:", "1032116", "kB"],
                ["MemFree:", "744076", "kB"],
                ["SwapTotal:", "186505", "kB"],
                ["SwapFree:", "186505", "kB"],
            ],
            {
                "MemFree": 744076 * 1024,
                "MemTotal": 1032116 * 1024,
                "SwapFree": 186505 * 1024,
                "SwapTotal": 186505 * 1024,
            },
        ),
        pytest.param(
            [
                ["MemTotal:", "1032116", "kB"],
                ["MemFree:", "8125", "MB"],
                ["SwapTotal:", "186505", "kB"],
                ["SwapFree:", "186505", "kB"],
            ],
            {
                "MemFree": 8125 * 1024**2,
                "MemTotal": 1032116 * 1024,
                "SwapFree": 186505 * 1024,
                "SwapTotal": 186505 * 1024,
            },
            id="MemFree in MB",
        ),
        (
            [
                ["MemTotal:", "1032116", "kB"],
                ["MemTotal2:", "1032116", "kB"],
                ["MemFree:", "744076", "kB"],
                ["SwapTotal:", "186505", "kB"],
                ["SwapFree:", "186505", "kB"],
            ],
            None,
        ),
        (
            [
                ["MemTotal:", "1032116", "kB"],
                ["MemFree:", "744076", "kB"],
                ["SwapFree:", "186505", "kB"],
            ],
            None,
        ),
        (
            [
                ["MemTotal:", "aa", "kB"],
                ["MemFree:", "744076", "kB"],
                ["SwapFree:", "186505", "kB"],
            ],
            None,
        ),
    ],
)
def test_parse_openbsd_mem(
    string_table: StringTable,
    expected_result: SectionMemUsed | None,
) -> None:
    result = parse_openbsd_mem(string_table)
    assert result == expected_result


@pytest.mark.parametrize(
    "string_table",
    [([["MemTotal:", "23", "B"], ["MemFree:", "744076", "kB"], ["SwapFree:", "186505", "kB"]])],
)
def test_parse_openbsd_mem_error(string_table: StringTable) -> None:
    with pytest.raises(KeyError):
        parse_openbsd_mem(string_table)


@pytest.mark.parametrize(
    "string_table, expected_result",
    [
        pytest.param(
            [
                ["vm.stats.vm.v_page_size:", "4096"],
                ["vm.stats.vm.v_cache_count:", "0"],
                ["vm.stats.vm.v_free_count:", "1400469"],
                ["vm.kmem_size:", "16567554048"],
                ["vm.swap_total:", "4172431360"],
                ["swap.used", "0"],
            ],
            {
                "MemFree": 5736321024,
                "MemTotal": 16567554048,
                "SwapFree": 4172431360,
                "SwapTotal": 4172431360,
                "Cached": 0,
            },
            id="With trailing colon",
        ),
        pytest.param(
            [
                ["vm.stats.vm.v_page_size", "4096"],
                ["vm.stats.vm.v_cache_count", "0"],
                ["vm.stats.vm.v_free_count", "1400469"],
                ["vm.kmem_size", "16567554048"],
                ["vm.swap_total", "4172431360"],
                ["swap.used", "0"],
            ],
            {
                "MemFree": 5736321024,
                "MemTotal": 16567554048,
                "SwapFree": 4172431360,
                "SwapTotal": 4172431360,
                "Cached": 0,
            },
            id="W/o trailing colon",
        ),
        pytest.param(
            [
                ["vm.stats.vm.v_page_size:", "4096"],
                ["vm.stats.vm.v_cache_count:", "0"],
                ["vm.kmem_size:", "16567554048"],
                ["vm.swap_total:", "4172431360"],
                ["swap.used", "0"],
            ],
            None,
            id="Missing v_free_count",
        ),
    ],
)
def test_parse_freebsd_mem(
    string_table: StringTable,
    expected_result: SectionMemUsed | None,
) -> None:
    result = parse_freebsd_mem(string_table)
    assert result == expected_result


def _solaris_mem(memory_line: str) -> StringTable:
    """Build a <<<solaris_mem>>> section from a `top` "Memory:" line (as the agent ships it)."""
    return [memory_line.split()]


@pytest.mark.parametrize(
    "string_table, expected_result",
    [
        pytest.param(
            _solaris_mem("Memory: 10G phys mem, 1905M free mem, 8002M total swap, 8002M free swap"),
            {
                "MemTotal": 10 * 1024**3,
                "MemFree": 1905 * 1024**2,
                "SwapTotal": 8002 * 1024**2,
                "SwapFree": 8002 * 1024**2,
            },
            id="variant A (phys mem/total swap), all fields",
        ),
        pytest.param(
            # `top` prints only non-zero values, so free swap == 0 drops the last field
            _solaris_mem("Memory: 512M phys mem, 353M free mem, 2000M total swap"),
            {
                "MemTotal": 512 * 1024**2,
                "MemFree": 353 * 1024**2,
                "SwapTotal": 2000 * 1024**2,
                "SwapFree": 0,
            },
            id="variant A, free swap omitted",
        ),
        pytest.param(
            # ... and `top` may leave a dangling "," behind when it drops the field
            _solaris_mem("Memory: 512M phys mem, 353M free mem, 2000M total swap,"),
            {
                "MemTotal": 512 * 1024**2,
                "MemFree": 353 * 1024**2,
                "SwapTotal": 2000 * 1024**2,
                "SwapFree": 0,
            },
            id="variant A, free swap omitted with trailing comma",
        ),
        pytest.param(
            # an omitted *inner* field must not shift the remaining values
            _solaris_mem("Memory: 64G phys mem, 4096M total swap, 8K free swap"),
            {
                "MemTotal": 64 * 1024**3,
                "MemFree": 0,
                "SwapTotal": 4096 * 1024**2,
                "SwapFree": 8 * 1024,
            },
            id="variant A, free mem omitted",
        ),
        pytest.param(
            # no swap configured -> both swap fields drop out
            _solaris_mem("Memory: 64G phys mem, 4972M free mem"),
            {
                "MemTotal": 64 * 1024**3,
                "MemFree": 4972 * 1024**2,
                "SwapTotal": 0,
                "SwapFree": 0,
            },
            id="variant A, no swap",
        ),
        pytest.param(
            _solaris_mem("Memory: 256G real, 54G free, 257G swap in use, 86G swap free"),
            {
                "MemTotal": 256 * 1024**3,
                "MemFree": 54 * 1024**3,
                "SwapTotal": (257 + 86) * 1024**3,  # in use + free
                "SwapFree": 86 * 1024**3,
            },
            id="variant B (real/swap in use), all fields",
        ),
        pytest.param(
            # swap in use == 0 (configured but unused) drops the inner field; SwapFree
            # must stay correct rather than being read as 0 (previously misreported)
            _solaris_mem("Memory: 2048M real, 913M free, 2863M swap free"),
            {
                "MemTotal": 2048 * 1024**2,
                "MemFree": 913 * 1024**2,
                "SwapTotal": 2863 * 1024**2,
                "SwapFree": 2863 * 1024**2,
            },
            id="variant B, swap in use omitted",
        ),
        pytest.param(
            [],
            None,
            id="empty section",
        ),
    ],
)
def test_parse_solaris_mem(
    string_table: StringTable,
    expected_result: SectionMemUsed | None,
) -> None:
    result = parse_solaris_mem(string_table)
    assert result == expected_result


# Output of the macOS agent's macos_mem section on a Mac mini (Apple silicon, macOS 27),
# with swap in use. The swap line is edited, the rest is real.
_MACOS_MEM_OUTPUT = """\
hw.memsize: 34359738368
vm.swapusage: total = 2048.00M  used = 1053.50M  free = 994.50M  (encrypted)
Mach Virtual Memory Statistics: (page size of 16384 bytes)
Pages free:                                    25724.
Pages active:                                 890452.
Pages inactive:                               889859.
Pages speculative:                              1331.
Pages throttled:                                   0.
Pages wired down:                             173589.
Pages purgeable:                               46678.
"Translation faults":                      170181786.
Pages copy-on-write:                        23951126.
Pages zero filled:                          86721755.
Pages reactivated:                            606649.
Pages purged:                                 877609.
File-backed pages:                            811633.
Anonymous pages:                              970009.
Pages stored in compressor:                   155547.
Pages occupied by compressor:                  65808.
Decompressions:                               230730.
Compressions:                                 517242.
Pageins:                                     5196481.
Pageouts:                                     209148.
Swapins:                                        1204.
Swapouts:                                       3311.
Pages tagged:                                 178877.
Pages tagged resident:                        163390.
Pages tagged compressed:                       15487.
Pages tag-storage:                             65536.
Pages tag-storage holding tags:                 8312.
Pages tag-storage free:                           67.
Pages tag-storage non-tag pageable:            57043.
Pages tag-storage non-tag wired:                   3.
Bytes of compressed tags:                    2312064.
Tagged compressions:                           83958.
Tagged decompressions:                         62430.
"""


def _macos_mem(output: str) -> StringTable:
    return [line.split() for line in output.splitlines()]


def _without(output: str, start: str) -> str:
    return "".join(line for line in output.splitlines(keepends=True) if not line.startswith(start))


@pytest.mark.parametrize(
    "string_table, expected_result",
    [
        pytest.param(
            _macos_mem(_MACOS_MEM_OUTPUT),
            {
                # free + inactive + speculative pages; not "Pages tag-storage free"
                "MemFree": (25724 + 889859 + 1331) * 16384,
                "MemTotal": 34359738368,
                "SwapFree": 1042808832,  # 994.50M
                "SwapTotal": 2147483648,  # 2048.00M
            },
            id="swap in use",
        ),
        pytest.param(
            _macos_mem(
                _MACOS_MEM_OUTPUT.replace(
                    "total = 2048.00M  used = 1053.50M  free = 994.50M",
                    "total = 0.00M  used = 0.00M  free = 0.00M",
                )
            ),
            {
                "MemFree": (25724 + 889859 + 1331) * 16384,
                "MemTotal": 34359738368,
                "SwapFree": 0,
                "SwapTotal": 0,
            },
            id="no swap file",
        ),
        pytest.param(
            _macos_mem(_without(_MACOS_MEM_OUTPUT, "Pages free:")),
            None,
            id="missing free pages",
        ),
        pytest.param(
            _macos_mem(_without(_MACOS_MEM_OUTPUT, "hw.memsize:")),
            None,
            id="missing total memory",
        ),
        pytest.param(
            _macos_mem(_without(_MACOS_MEM_OUTPUT, "Mach Virtual Memory Statistics:")),
            None,
            id="missing page size",
        ),
        pytest.param(
            _macos_mem(_without(_MACOS_MEM_OUTPUT, "vm.swapusage:")),
            None,
            id="missing swap usage",
        ),
        pytest.param(
            [],
            None,
            id="empty section",
        ),
    ],
)
def test_parse_macos_mem(
    string_table: StringTable,
    expected_result: SectionMemUsed | None,
) -> None:
    assert parse_macos_mem(string_table) == expected_result
