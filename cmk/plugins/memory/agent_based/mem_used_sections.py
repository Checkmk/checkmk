#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""
BEWARE: half of the information and blob entries about /proc/meminfo
in the internet is unprecise or even totally wrong!

<<<mem>>>
MemTotal:       24707592 kB
MemFree:          441224 kB
Buffers:          320672 kB
Cached:         19981008 kB
SwapCached:         6172 kB
Active:          8756876 kB
Inactive:       13360444 kB
Active(anon):    1481236 kB
Inactive(anon):   371260 kB
Active(file):    7275640 kB
Inactive(file): 12989184 kB
Unevictable:      964808 kB
Mlocked:          964808 kB
SwapTotal:      16777212 kB
SwapFree:       16703328 kB
Dirty:           4408124 kB
Writeback:         38020 kB
AnonPages:       2774444 kB
Mapped:            69456 kB
Shmem:             33772 kB
Slab:             861028 kB
SReclaimable:     756236 kB
SUnreclaim:       104792 kB
KernelStack:        4176 kB
PageTables:        15892 kB
NFS_Unstable:          0 kB
Bounce:                0 kB
WritebackTmp:          0 kB
CommitLimit:    39014044 kB
Committed_AS:    3539808 kB
VmallocTotal:   34359738367 kB
VmallocUsed:      347904 kB
VmallocChunk:   34346795572 kB
HardwareCorrupted:     0 kB
AnonHugePages:         0 kB
HugePages_Total:       0
HugePages_Free:        0
HugePages_Rsvd:        0
HugePages_Surp:        0
Hugepagesize:       2048 kB
DirectMap4k:      268288 kB
DirectMap2M:     8112128 kB
DirectMap1G:    16777216 kB

This is from an earlier kernel (CentOS 5.5). Some entries
are missing here:
<<<mem>>>
MemTotal:       377176 kB
MemFree:         60112 kB
Buffers:         93864 kB
Cached:         116364 kB
SwapCached:          0 kB
Active:         169140 kB
Inactive:        84144 kB
HighTotal:           0 kB
HighFree:            0 kB
LowTotal:       377176 kB
LowFree:         60112 kB
SwapTotal:     2064376 kB
SwapFree:      2062756 kB
Dirty:             172 kB
Writeback:           0 kB
AnonPages:       43080 kB
Mapped:           8352 kB
Slab:            45892 kB
PageTables:       3208 kB
NFS_Unstable:        0 kB
Bounce:              0 kB
CommitLimit:   2252964 kB
Committed_AS:   125968 kB
VmallocTotal: 34359738367 kB
VmallocUsed:     18112 kB
VmallocChunk: 34359719415 kB
HugePages_Total:     0
HugePages_Free:      0
HugePages_Rsvd:      0
Hugepagesize:     2048 kB

Yet earlier kernel (SLES 9):
<<<mem>>>
MemTotal: 6224268 kB
MemFree: 2913660 kB
Buffers: 84712 kB
Cached: 1779052 kB
SwapCached: 0 kB
Active: 1931528 kB
Inactive: 1276156 kB
HighTotal: 5373824 kB
HighFree: 2233984 kB
LowTotal: 850444 kB
LowFree: 679676 kB
SwapTotal: 1052280 kB
SwapFree: 1052280 kB
Dirty: 55680 kB
Writeback: 0 kB
Mapped: 1469268 kB
Slab: 71724 kB
Committed_AS: 2758332 kB
PageTables: 7672 kB
VmallocTotal: 112632 kB
VmallocUsed: 9324 kB
VmallocChunk: 103180 kB
HugePages_Total: 0
HugePages_Free: 0
Hugepagesize: 2048 kB

"""

import contextlib

from cmk.agent_based.v2 import AgentSection, StringTable
from cmk.plugins.lib.memory import SectionMemUsed


def parse_aix_memory(string_table: StringTable) -> SectionMemUsed | None:
    """Parse AIX vmstat output into something compatible with the Linux output of /proc/meminfo

    AIX speaks of 4k pages while Linux of kilobytes.

        >>> import pprint
        >>> section = parse_aix_memory([
        ...   ['32702464', 'memory', 'pages'],
        ...   ['31736528', 'lruable', 'pages'],
        ...   ['858141', 'free', 'pages'],
        ...   ['4', 'memory', 'pools'],
        ...   ['6821312', 'pinned', 'pages'],
        ...   ['80.0', 'maxpin', 'percentage'],
        ...   ['3.0', 'minperm', 'percentage'],
        ...   ['90.0', 'maxperm', 'percentage'],
        ...   ['8.8', 'numperm', 'percentage'],
        ...   ['2808524', 'file', 'pages'],
        ...   ['0.0', 'compressed', 'percentage'],
        ...   ['0', 'compressed', 'pages'],
        ...   ['8.8', 'numclient', 'percentage'],
        ...   ['90.0', 'maxclient', 'percentage'],
        ...   ['2808524', 'client', 'pages'],
        ...   ['0', 'remote', 'pageouts', 'scheduled'],
        ...   ['354', 'pending', 'disk', 'I/Os', 'blocked', 'with', 'no', 'pbuf'],
        ...   ['860832', 'paging', 'space', 'I/Os', 'blocked', 'with', 'no', 'psbuf'],
        ...   ['2228', 'filesystem', 'I/Os', 'blocked', 'with', 'no', 'fsbuf'],
        ...   ['508', 'client', 'filesystem', 'I/Os', 'blocked', 'with', 'no', 'fsbuf'],
        ...   ['1372', 'external', 'pager', 'filesystem', 'I/Os', 'blocked', 'with', 'no', 'fsbuf'],
        ...   ['88.8', 'percentage', 'of', 'memory', 'used', 'for', 'computational', 'pages'],
        ...   ['allocated', '=', '8257536', 'blocks', 'used', '=', '1820821', 'blocks', 'free',
        ...    '=', '6436715', 'blocks'],
        ... ])
        >>> pprint.pprint(section)
        {'Cached': 11503714304,
         'MemFree': 3514945536,
         'MemTotal': 133949292544,
         'SwapFree': 26364784640,
         'SwapTotal': 33822867456}

    """
    k4 = 4 * 1024
    section: SectionMemUsed = {}
    for line in string_table:
        if line[0] == "allocated":  # Swap space
            section["SwapTotal"] = int(line[2]) * k4
            section["SwapFree"] = int(line[10]) * k4
        else:
            varname = " ".join(line[1:])
            if varname == "memory pages":
                section["MemTotal"] = int(line[0]) * k4
            elif varname == "free pages":
                section["MemFree"] = int(line[0]) * k4
            elif varname == "file pages":
                section["Cached"] = int(line[0]) * k4
    return section


agent_section_aix_memory = AgentSection(
    name="aix_memory",
    parsed_section_name="mem_used",
    parse_function=parse_aix_memory,
)


def parse_solaris_mem(string_table: StringTable) -> SectionMemUsed | None:
    """Parses output of `top | grep '^Memory:'` on Solaris.
    Challenges:
    - values can have different names among different versions (`phys mem`/`real`,
      `total swap`/`swap total`, etc.)
    - sometimes we get total and free swap, sometimes (earlier versions) we get used and free swap instead
    - funnily zero-values are omitted at all
    >>> parse_solaris_mem(["Memory: 512M phys mem, 353M free mem, 2000M total swap, 2000M free swap".split()])
    {'MemTotal': 536870912, 'MemFree': 370147328, 'SwapTotal': 2097152000, 'SwapFree': 2097152000}
    """
    # The 1.2.4 agent seems to create an empty section under some circumstances
    if not string_table:
        return None

    units = {"G": 1024**3, "M": 1024**2, "K": 1024}

    vals = {
        parts[-1]: int(parts[0][:-1]) * units[parts[0][-1]]
        for token in " ".join(string_table[0][1:]).split(",")
        if (parts := token.split(maxsplit=1))
    }

    return {
        "MemTotal": vals.get("phys mem") or vals.get("real") or 0,
        "MemFree": vals.get("free mem") or vals.get("free") or 0,
        # the "swap in use" variant reports no total; reconstruct it as in-use + free
        "SwapTotal": vals.get("total swap")
        or (vals.get("swap in use", 0) + vals.get("swap free", 0)),
        "SwapFree": vals.get("free swap") or vals.get("swap free") or 0,
    }


agent_section_solaris_mem = AgentSection(
    name="solaris_mem",
    parsed_section_name="mem_used",
    parse_function=parse_solaris_mem,
)


def parse_statgrab_mem(string_table: StringTable) -> SectionMemUsed | None:
    """
    >>> import pprint
    >>> pprint.pprint(parse_statgrab_mem([
    ...     ['mem.cache', '0'],
    ...     ['mem.total', '4294967296'],
    ...     ['mem.free', '677666816'],
    ...     ['mem.used', '3617300480'],
    ...     ['swap.total', '8589934592'],
    ...     ['swap.free', '4976402432'],
    ...     ['swap.used', '3613532160']
    ... ]))
    {'Cached': 0,
     'MemFree': 677666816,
     'MemTotal': 4294967296,
     'SwapFree': 4976402432,
     'SwapTotal': 8589934592}

    """
    parsed: dict[str, int] = {}
    for var, value in string_table:
        with contextlib.suppress(ValueError):
            parsed.setdefault(var, int(value))

    try:
        totalmem = parsed["mem.total"]
        memused = parsed["mem.used"]
        totalswap = parsed["swap.total"]
        swapused = parsed["swap.used"]
    except KeyError:
        return None

    section: SectionMemUsed = {
        "MemTotal": totalmem,
        "MemFree": totalmem - memused,
        "SwapTotal": totalswap,
        "SwapFree": totalswap - swapused,
    }
    if "mem.cache" in parsed:
        section["Cached"] = parsed["mem.cache"]

    return section


agent_section_statgrab_mem = AgentSection(
    name="statgrab_mem",
    parsed_section_name="mem_used",
    parse_function=parse_statgrab_mem,
    supersedes=["ucd_mem"],
)


def parse_openbsd_mem(string_table: StringTable) -> SectionMemUsed | None:
    units = {"kB": 1024, "MB": 1024**2}

    try:
        mem_data = {k.strip(":"): int(v) * units[u] for k, v, u in string_table}
    except ValueError:
        return None

    if set(mem_data) != {"MemTotal", "MemFree", "SwapTotal", "SwapFree"}:
        return None

    return {
        "MemTotal": mem_data["MemTotal"],
        "MemFree": mem_data["MemFree"],
        "SwapTotal": mem_data["SwapTotal"],
        "SwapFree": mem_data["SwapFree"],
    }


agent_section_openbsd_mem = AgentSection(
    name="openbsd_mem",
    parsed_section_name="mem_used",
    parse_function=parse_openbsd_mem,
)


def parse_freebsd_mem(string_table: StringTable) -> SectionMemUsed | None:
    """
    >>> import pprint
    >>> pprint.pprint(parse_freebsd_mem([
    ...     ['vm.stats.vm.v_page_size:', '4096'],
    ...     ['vm.stats.vm.v_cache_count:', '0'],
    ...     ['vm.stats.vm.v_free_count:', '165446'],
    ...     ['vm.kmem_size:', '4294967296'],
    ...     ['vm.swap_total:', '208896000'],
    ...     ['swap.used', '126976000'],
    ... ]))
    {'Cached': 0,
     'MemFree': 677666816,
     'MemTotal': 4294967296,
     'SwapFree': 81920000,
     'SwapTotal': 208896000}

    """

    raw = {k.strip(":"): int(v) for k, v in string_table}

    try:
        page_size = raw["vm.stats.vm.v_page_size"]
        swap_total = raw["vm.swap_total"]
        section = SectionMemUsed(
            MemTotal=raw["vm.kmem_size"],
            MemFree=raw["vm.stats.vm.v_free_count"] * page_size,
            SwapTotal=swap_total,
            SwapFree=swap_total - raw["swap.used"],
        )
    except KeyError:
        return None

    with contextlib.suppress(KeyError):
        section["Cached"] = raw["vm.stats.vm.v_cache_count"] * page_size

    return section


agent_section_freebsd_mem = AgentSection(
    name="sysctl_mem",
    parsed_section_name="mem_used",
    parse_function=parse_freebsd_mem,
    supersedes=["ucd_mem"],
)


_MACOS_SWAP_UNITS = {"K": 1024, "M": 1024**2, "G": 1024**3, "T": 1024**4}


def _parse_macos_swap_value(value: str) -> int:
    """
    >>> _parse_macos_swap_value("1024.00M")
    1073741824
    >>> _parse_macos_swap_value("0.00M")
    0
    """
    if value[-1:] in _MACOS_SWAP_UNITS:
        return round(float(value[:-1]) * _MACOS_SWAP_UNITS[value[-1]])
    return round(float(value))


def parse_macos_mem(string_table: StringTable) -> SectionMemUsed | None:
    """Parse the raw output of `sysctl hw.memsize vm.swapusage` and `vm_stat`

    Free memory is counted as free, inactive and speculative pages.

    >>> import pprint
    >>> pprint.pprint(parse_macos_mem([
    ...     ['hw.memsize:', '34359738368'],
    ...     ['vm.swapusage:', 'total', '=', '2048.00M', 'used', '=', '1024.00M',
    ...      'free', '=', '1024.00M', '(encrypted)'],
    ...     ['Mach', 'Virtual', 'Memory', 'Statistics:', '(page', 'size', 'of', '16384', 'bytes)'],
    ...     ['Pages', 'free:', '25724.'],
    ...     ['Pages', 'inactive:', '889859.'],
    ...     ['Pages', 'speculative:', '1331.'],
    ...     ['Pages', 'tag-storage', 'free:', '67.'],
    ... ]))
    {'MemFree': 15022718976,
     'MemTotal': 34359738368,
     'SwapFree': 1073741824,
     'SwapTotal': 2147483648}

    """
    page_size: int | None = None
    pages: dict[str, int] = {}
    swap: dict[str, int] = {}
    mem_total: int | None = None

    for line in string_table:
        if not line:
            continue
        try:
            if line[0] == "hw.memsize:":
                mem_total = int(line[1])
            elif line[0] == "vm.swapusage:":
                fields = line[1:]
                for index, word in enumerate(fields[:-2]):
                    if fields[index + 1] == "=":
                        swap[word] = _parse_macos_swap_value(fields[index + 2])
            elif line[:4] == ["Mach", "Virtual", "Memory", "Statistics:"]:
                page_size = int(line[line.index("of") + 1])
            else:
                pages[" ".join(line[:-1])] = int(line[-1].rstrip("."))
        except (IndexError, ValueError):
            continue

    if mem_total is None or page_size is None:
        return None

    try:
        free_pages = (
            pages["Pages free:"]
            + pages["Pages inactive:"]
            + pages.get("Pages speculative:", 0)
        )
        return SectionMemUsed(
            MemTotal=mem_total,
            MemFree=free_pages * page_size,
            SwapTotal=swap["total"],
            SwapFree=swap["free"],
        )
    except KeyError:
        return None


agent_section_macos_mem = AgentSection(
    name="macos_mem",
    parsed_section_name="mem_used",
    parse_function=parse_macos_mem,
)
