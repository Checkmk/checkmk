#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

"""Select hosts by the Setup folder they are configured in, by its path or by its title.

Livestatus has no folder column: a host's folder is only implied by ``filename``, the ``hosts.mk``
Setup writes per folder below ``/wato``. The titles are Setup's, so they are passed in.
"""

import re
from collections.abc import Callable, Iterable, Mapping

from cmk.gui.utils.setup_folder_files import folder_path_from_filename
from cmk.livestatus_client import lqencode

from ._text_search import contains_wildcard


def folder_matching_filters(value: str, titles: Mapping[str, str]) -> list[str]:
    """Livestatus filter lines selecting the hosts whose folder title carries ``value``.

    A title is Setup's word, not Livestatus', so which folders carry the value is decided here and
    Livestatus is only asked about their files.

        >>> for line in folder_matching_filters("Munich", {"dc_muc": "Data center Munich"}):
        ...     print(line)
        Filter: filename = /wato/dc_muc/hosts.mk

        >>> for line in folder_matching_filters("Rack", {"dc_muc": "Data center Munich"}):
        ...     print(line)
        Filter: state >= 0
        Negate:
    """
    if not (files := folder_files_matching(value, titles)):
        # No folder carries the value, so no host does. Every host has a state, hence not having
        # one selects none - said as a filter, because saying nothing would select every host.
        return ["Filter: state >= 0", "Negate:"]

    lines = [f"Filter: filename = {file}" for file in files]
    if len(files) > 1:
        lines.append(f"Or: {len(files)}")
    return lines


def folder_path_filter(path: str, *, with_subfolders: bool, column: str) -> str:
    """The Livestatus filter line selecting the hosts in the folder at ``path`` by the file
    ``column`` names, and with ``with_subfolders`` also the hosts in its subfolders.

        >>> folder_path_filter("dc/muc", with_subfolders=True, column="filename")
        'Filter: filename ~ ^/wato/dc/muc/'

        >>> folder_path_filter("", with_subfolders=False, column="host_filename")
        'Filter: host_filename = /wato/hosts.mk'
    """
    filename = _filename_of(path)
    if with_subfolders:
        directory = filename.removesuffix("hosts.mk")
        return f"Filter: {column} ~ {lqencode(f'^{re.escape(directory)}')}"
    return f"Filter: {column} = {lqencode(filename)}"


def folder_files_matching(value: str, titles: Mapping[str, str]) -> list[str]:
    """The files of the folders whose title carries ``value``, in a settled order."""
    return [_filename_of(path) for path in folders_titled(value, titles)]


def folders_titled(value: str, titles: Mapping[str, str]) -> list[str]:
    """The paths of the folders whose title carries ``value`` as ``contains_wildcard()`` says,
    in a settled order."""
    return [path for path, title in sorted(titles.items()) if contains_wildcard(title, value)]


def folders_below(patterns: Iterable[str], titles: Mapping[str, str]) -> list[str]:
    """The paths of the folders below any of ``patterns``, in a settled order.

    A pattern is a folder path as the global search takes it: matched case-insensitively from the
    start of the path, with ``*`` as a wildcard, and its last part may continue - like the legacy
    quicksearch, which asks Livestatus for ``^/wato/<pattern>[^/]*/``.

        >>> folders_below(["linux"], {"linux": "", "linux/web": "", "linux10": "", "win": ""})
        ['linux', 'linux/web', 'linux10']

        >>> folders_below(["*/web"], {"linux": "", "linux/web": "", "win/web": ""})
        ['linux/web', 'win/web']
    """
    regexes = [
        re.compile(".*".join(re.escape(part) for part in pattern.split("*")) + "[^/]*/", re.I)
        for pattern in patterns
    ]
    return [path for path in sorted(titles) if any(r.match(f"{path}/") for r in regexes)]


def may_open_in_setup(
    may_read_host: Callable[[str, str], bool], host_name: str, filename: str
) -> bool:
    """Whether the user may open the host defined in ``filename`` in Setup, as ``may_read_host``
    says for a host and its folder.

    A host whose file is not Setup's is no Setup host, which is said without asking Setup: by
    name alone, it would search its whole tree for the host, for every such row.
    """
    if (path := folder_path_from_filename(filename)) is None:
        return False
    return may_read_host(host_name, path)


def _filename_of(path: str) -> str:
    """The file Setup writes the hosts of the folder at ``path`` into."""
    return f"/wato/{path}/hosts.mk" if path else "/wato/hosts.mk"
