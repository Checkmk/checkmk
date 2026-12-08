#!/usr/bin/env python3
# Copyright (C) 2023 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.


import ipaddress
import re
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from functools import cached_property
from typing import Final, Self

__all__ = [
    "Cluster",
    "HostAddress",
    "Hosts",
    "HostName",
    "HostNameValidationError",
    "MonitoredHost",
    "RealHost",
    "resolve_host",
]


class HostNameValidationError(ValueError):
    def __init__(self, message: str, raw: str) -> None:
        super().__init__(message)
        self.raw = raw


@dataclass(frozen=True)
class Hosts:
    hosts: Sequence[HostName]
    clusters: Mapping[HostName, Sequence[HostName]]
    shadow_hosts: Sequence[HostName]
    host_paths: Mapping[HostName, str]

    @cached_property
    def clusters_of_nodes(self) -> Mapping[HostName, Sequence[HostName]]:
        clusters_of_nodes = dict[HostName, list[HostName]]()
        for cluster, nodes in self.clusters.items():
            for node in nodes:
                clusters_of_nodes.setdefault(node, []).append(cluster)
        return clusters_of_nodes

    def duplicates(self, /, pred: Callable[[HostName], bool]) -> Iterable[HostName]:
        return (
            hn
            for hn, count in Counter(hn for hn in self.all_configured_hosts if pred(hn)).items()
            if count > 1
        )

    @cached_property
    def all_configured_hosts(self) -> Sequence[HostName]:
        return (*self.hosts, *self.clusters, *self.shadow_hosts)


class HostAddress(str):
    """A Checkmk HostAddress or HostName"""

    _ALLOWED_CHARS_CLASS: Final = r"-0-9a-zA-Z_."
    REGEX_HOST_NAME: Final = re.compile(rf"\A\w[{_ALLOWED_CHARS_CLASS}]*\Z", re.ASCII)
    REGEX_INVALID_CHAR: Final = re.compile(rf"[^{_ALLOWED_CHARS_CLASS}]")

    def __new__(cls, text: str) -> Self:
        """Construct a new HostAddress object

        Raises:
            - HostNameValidationError: whenever the given text is not a valid HostAddress
        """
        if len(text) > 240:
            # Ext4 and others allow filenames of up to 255 bytes.
            # As we add prefixes and/or suffixes, the number has to be way lower.
            # 240 seems to be OK to still be able to delete a host if it causes
            # trouble elsewhere
            raise HostNameValidationError(f"host address too long: {text[:16] + '…'!r}", raw=text)

        try:
            ipaddress.ip_address(text)
        except ValueError:
            # TODO: Why do we want to allow empty host names?
            if text and not HostAddress.REGEX_HOST_NAME.match(text):
                raise HostNameValidationError(f"invalid host address: {text!r}", raw=text)

        return super().__new__(cls, text)

    @classmethod
    def parse(cls, x: object) -> Self:
        if isinstance(x, cls):
            return x
        if isinstance(x, str):
            return cls(x)
        raise HostNameValidationError(f"invalid host address: {x!r}", raw=repr(x))

    @classmethod
    def project_valid(cls, text: str) -> Self:
        """Create a valid host name from input.

        This is a projection in the sense that the function is not injective.
        Different input might be projected onto the same output.

        Raises:
            - ValueError: whenever the given text is not a valid HostAddress
            even after replacing invalid characters.

        """
        return cls(cls.REGEX_INVALID_CHAR.sub("_", text))


# Let us be honest here, we do not actually make a difference
# between HostAddress and HostName in our code.
HostName = HostAddress


@dataclass(frozen=True)
class RealHost:
    name: HostName

    @property
    def data_hosts(self) -> Sequence[HostName]:
        return (self.name,)


@dataclass(frozen=True)
class Cluster:
    name: HostName
    nodes: tuple[HostName, ...]

    @property
    def data_hosts(self) -> Sequence[HostName]:
        return self.nodes


type MonitoredHost = RealHost | Cluster


def resolve_host(
    clusters: Mapping[HostName, Sequence[HostName]], host_name: HostName
) -> MonitoredHost:
    if host_name in clusters:
        return Cluster(host_name, tuple(clusters[host_name]))
    return RealHost(host_name)
