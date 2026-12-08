#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# mypy: disable-error-code="unreachable"

from __future__ import annotations

__version__ = "2.5.0p24"

import dataclasses
import enum
import functools
import os
import re
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import ClassVar, Final, Literal, NamedTuple, override, Self


class _EditionValue(NamedTuple):
    short: str
    long: str
    title: str


class Edition(enum.Enum):
    COMMUNITY = _EditionValue("community", "community", "Checkmk Community (formerly Raw)")
    PRO = _EditionValue("pro", "pro", "Checkmk Pro (formerly Enterprise)")
    ULTIMATE = _EditionValue("ultimate", "ultimate", "Checkmk Ultimate (formerly Cloud)")
    ULTIMATEMT = _EditionValue(
        "ultimatemt", "ultimatemt", "Checkmk Ultimate with multi-tenancy (formerly MSP)"
    )
    CLOUD = _EditionValue("cloud", "cloud", "Checkmk Cloud")

    @classmethod
    def from_version_string(cls, raw: str) -> Edition:
        return cls.from_long_edition(raw.split(".")[-1])

    @classmethod
    def from_long_edition(cls, long: str) -> Edition:
        for e in cls:
            if e.value.long == long:
                return e
        raise RuntimeError(f"Unknown long edition: {long}")

    @property
    def title(self) -> str:
        return self.value.title

    @property
    def short(self) -> str:
        return self.value.short

    @property
    def long(self) -> str:
        return self.value.long


@cache
def omd_version(omd_root: Path) -> str:
    version_link = omd_root / "version"
    return version_link.resolve().name


@cache
def edition(omd_root: Path) -> Edition:
    try:
        return Edition.from_version_string(omd_version(omd_root))
    except RuntimeError:
        # Without this fallback Python code executed in the Git context fails, for example:
        # - OpenAPI spec generator
        # - Checkmk doctests
        # It would be better to remove this and make the edition handling explizit in these contexts.
        return Edition.COMMUNITY


def is_cma() -> bool:
    return os.path.exists("/etc/cma/cma.conf")


def edition_has_enforced_licensing(ed: Edition, /) -> bool:
    return ed in (Edition.ULTIMATEMT, Edition.ULTIMATE, Edition.PRO)


def edition_has_license_scheduler(ed: Edition, /) -> bool:
    return ed in (Edition.ULTIMATEMT, Edition.ULTIMATE, Edition.PRO)


def edition_supports_nagvis(ed: Edition, /) -> bool:
    return ed is not Edition.CLOUD


def edition_supports_relay(ed: Edition, /) -> bool:
    return ed in (Edition.ULTIMATEMT, Edition.ULTIMATE, Edition.CLOUD)


# Version string: <major>.<minor>.<sub><vtype><patch>-<year>.<month>.<day>
#                 [------ base -------][-- build ---]-[------ date ------]
# A version string may consist of the three parts "base", "build" and "date".
# A version string must contain at least one of the parts "base" and "date", while the following
# combinations are possible:
#
# _StableVersion:           <base>              e.g. 1.2.3
# _BetaVersion,             <base><build>       e.g. 1.2.3b4
# _InnovationVersion.       <base><build>       e.g. 1.2.3i4
# _PatchVersion:            <base><build>       e.g. 1.2.3p4
# _MasterDailyVersion:      <date>              e.g. 2021.12.24
# _StableDailyVersion:      <base>-<date>       e.g. 1.2.3-2021.12.24
#
# From 3.0.0 on, Checkmk uses the syntax of semantic versioning (https://semver.org):
#
# release:                  <major>.<minor>.<patch>                     e.g. 3.0.1
# beta release:             <major>.<minor>.0-beta.<n>                  e.g. 3.0.0-beta.2
# release candidate:        <release>-rc.<n> / <beta release>.rc.<n>    e.g. 3.0.1-rc.2, 3.0.0-beta.2.rc.1
# daily:                    <release>-daily.<yyyymmdd> / <beta release>.daily.<yyyymmdd>
#                                                       e.g. 3.0.2-daily.20261126, 3.0.0-beta.2.daily.20261126
# sandbox daily:            like a daily, with "sandbox.<name>.<yyyymmdd>" instead of "daily.<yyyymmdd>"
#
# all optionally followed by "+<meta>", e.g. 3.0.1+security.
# The release is the next one of the branch: dailies and release candidates precede it.
# To keep the meaning of `Version.base` ("the branch"), such versions are modelled like their
# old-scheme counterparts: 3.0.1 is base 3.0.0 with patch release 1 (like 3.0.0p1), 3.0.0 is
# base 3.0.0 with patch release 0 and 3.0.0-beta.2 is base 3.0.0 with beta release 2.
# The parsed semantic version is kept in `Version.semver` (sandbox
# dailies are normalized to dailies). Precedence is the one of semver, except that the dailies
# and release candidates of a beta precede the beta (semver ranks 3.0.0-beta.2.rc.1 above
# 3.0.0-beta.2): daily < release candidate < release, each of the same next release.
# Old-scheme 3.x versions (3.0.0b1, 3.0.0-2026.11.26) predate all semantic versions.


class ReleaseType(enum.IntEnum):
    """
    Type of a release.

    We differentiate between:
    - innovation (`i`)
    - beta (`b`)
    - patch (`p`)
    - daily (`daily`)

    Without such a specification we fall back to `na`.

    If you want to know more head to https://docs.checkmk.com/latest/en/cmk_versions.html
    """

    i = 0
    b = 1
    na = 2
    p = 3
    daily = 4

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}.{self.name}"


@dataclass(order=True)
class BuildDate:
    year: int
    month: int
    day: int

    def __str__(self) -> str:
        return f"{self.year:04}.{self.month:02}.{self.day:02}"


@dataclass
class _ReleaseCandidate:
    value: int | None

    def __lt__(self, other: _ReleaseCandidate) -> bool:
        match self.value, other.value:
            case None, None:
                return False
            case int() as this, int() as that:
                return this < that
            case _:
                raise ValueError(
                    "This comparision can only be evaluated by looking at the git history: "
                    "We cannot tell if a release candidate was released as an official release (without the rc suffix)."
                )


@dataclass
class _ReleaseMeta:
    value: str | None

    def __str__(self) -> str:
        return f"{self.value}"


@dataclass(order=True)
class _Release:
    release_type: ReleaseType
    value: int | BuildDate

    def suffix(self) -> str:
        if self.release_type is ReleaseType.na:
            return ""
        if self.release_type is ReleaseType.daily:
            return f"-{self.value}"
        return f"{self.release_type.name}{self.value}"

    def is_unspecified(self) -> bool:
        return self.release_type is ReleaseType.na

    @classmethod
    def unspecified(cls) -> Self:
        return cls(ReleaseType.na, 0)


@dataclass(order=True, frozen=True)
class _BaseVersion:
    major: int
    minor: int
    sub: int

    def __str__(self) -> str:
        return f"{self.major}.{self.minor}.{self.sub}"


@functools.total_ordering
@dataclass(frozen=True, eq=False)
class _SemVer:
    """A version of https://semver.org/spec/v2.0.0.html

    Build metadata doesn't count for precedence and equality (spec item 10).
    """

    # https://semver.org/#is-there-a-suggested-regular-expression-regex-to-check-a-semver-string
    _NUMBER: ClassVar = r"0|[1-9][0-9]*"
    _IDENTIFIER: ClassVar = rf"(?:{_NUMBER}|[0-9]*[a-zA-Z-][0-9a-zA-Z-]*)"
    _RGX: ClassVar = re.compile(
        rf"({_NUMBER})\.({_NUMBER})\.({_NUMBER})"
        rf"(?:-({_IDENTIFIER}(?:\.{_IDENTIFIER})*))?"
        r"(?:\+([0-9a-zA-Z-]+(?:\.[0-9a-zA-Z-]+)*))?"
    )

    major: int
    minor: int
    patch: int
    prerelease: str | None = None
    build: str | None = None

    @classmethod
    def parse(cls, vstring: str) -> Self:
        if not (match := cls._RGX.fullmatch(vstring)):
            raise ValueError(f'Invalid semantic version string "{vstring}"')
        major, minor, patch, prerelease, build = match.groups()
        return cls(int(major), int(minor), int(patch), prerelease, build)

    def _precedence(
        self,
    ) -> tuple[int, int, int, tuple[int, tuple[tuple[int, int, str], ...]]]:
        """A release ranks above its pre-releases, whose identifiers are compared one by one:
        numerically for numbers, lexically otherwise, numbers below the others.
        A longer list of identifiers ranks above its prefix (spec item 11)."""
        if self.prerelease is None:
            return self.major, self.minor, self.patch, (1, ())
        return (
            self.major,
            self.minor,
            self.patch,
            (
                0,
                tuple(
                    (0, int(identifier), "") if identifier.isdigit() else (1, 0, identifier)
                    for identifier in self.prerelease.split(".")
                ),
            ),
        )

    @override
    def __eq__(self, other: object) -> bool:
        if not isinstance(other, _SemVer):
            return NotImplemented
        return self._precedence() == other._precedence()

    @override
    def __hash__(self) -> int:
        return hash(self._precedence())

    def __lt__(self, other: _SemVer) -> bool:
        return self._precedence() < other._precedence()

    @override
    def __str__(self) -> str:
        prerelease = "" if self.prerelease is None else f"-{self.prerelease}"
        build = "" if self.build is None else f"+{self.build}"
        return f"{self.major}.{self.minor}.{self.patch}{prerelease}{build}"


@functools.total_ordering
class Version:
    # Regular expression patterns
    _PAT_BASE = r"([1-9]?\d)\.([1-9]?\d)\.([1-9]?\d)"  # e.g. "2.1.0"
    _PAT_DATE = r"([1-9]\d{3})\.([0-1]\d)\.([0-3]\d)"  # e.g. "2021.12.24"
    _PAT_BUILD = r"([bip])(\d+)"  # b=beta, i=innov, p=patch; e.g. "b4"
    _PAT_RC_CANDIDATE = r"-rc(\d+)"  # e.g. "-rc3"
    _PAT_META_DATA = r"\+(.*)"  # e.g. "+security"
    _PAT_EDITION = r"(?:\.(%s))" % "|".join(map(lambda x: x.short, Edition))  # e.g. ".cre"
    _RGX_STABLE = re.compile(
        rf"{_PAT_BASE}(?:{_PAT_BUILD})?(?:{_PAT_RC_CANDIDATE})?(?:{_PAT_META_DATA})?"
    )  # e.g. "2.1.0p17-rc3+security"
    # e.g. daily of version branch: "2.1.0-2021.12.24",
    # daily of master branch: "2021.12.24"
    # -> The master branch also uses the [branch_version]-[date] schema since 2023-11-16.
    #    Keep old variant in the parser for now for compatibility.
    # daily of master sandbox branch: "2022.06.02-sandbox-lm-2.2-thing"
    # daily of version sandbox branch: "2.1.0-2022.06.02-sandbox-lm-2.2-thing"
    _RGX_DAILY = re.compile(rf"(?:{_PAT_BASE}-)?{_PAT_DATE}(?:-sandbox.+)?{_PAT_EDITION}?")

    # date of a semantic versioning daily, e.g. "20261126" in "3.0.2-daily.20261126"
    _RGX_SEMVER_DATE = re.compile(r"([1-9]\d{3})([0-1]\d)([0-3]\d)")

    @classmethod
    def from_str(cls, raw: str) -> Self:
        if (semver := cls._parse_semver(raw)) is not None:
            return semver
        try:
            return cls._parse_release_version(raw)
        except ValueError:
            return cls._parse_daily_version(raw)

    @classmethod
    def _parse_semver(cls, vstring: str) -> Self | None:
        """Checkmk versions from 3.0.0 on, None for anything else

        Valid semantic versions with other pre-release parts, e.g. "3.0.1-rc1" or the old-scheme
        daily "3.0.0-2026.11.26", are left to the old-scheme parsers.
        """
        try:
            semver = _SemVer.parse(vstring)
        except ValueError:
            return None
        if not 3 <= semver.major < 2000:
            # 2.x versions and old-scheme master dailies like 2021.12.13 (valid semver, too)
            return None

        base = _BaseVersion(semver.major, semver.minor, 0)
        meta = _ReleaseMeta(semver.build)
        parts = [] if semver.prerelease is None else semver.prerelease.split(".")
        match parts:
            case ["beta", beta, *_] if _is_positive_number(beta) and semver.patch == 0:
                release = _Release(ReleaseType.b, int(beta))
                release_parts, rest = parts[:2], parts[2:]
            case _:
                release = _Release(ReleaseType.p, semver.patch)
                release_parts, rest = [], parts

        match rest:
            case []:
                return cls(base, release, _ReleaseCandidate(None), meta, semver=semver)
            case ["rc", rc] if _is_positive_number(rc):
                return cls(base, release, _ReleaseCandidate(int(rc)), meta, semver=semver)
            case ["daily", date] | ["sandbox", _, date] if (
                date_match := cls._RGX_SEMVER_DATE.fullmatch(date)
            ):
                year, month, day = (int(x) for x in date_match.groups())
                return cls(
                    base,
                    _Release(ReleaseType.daily, BuildDate(year, month, day)),
                    _ReleaseCandidate(None),
                    meta,
                    semver=dataclasses.replace(
                        semver, prerelease=".".join([*release_parts, "daily", date])
                    ),
                )
            case _:
                return None

    @classmethod
    def _parse_release_version(cls, vstring: str) -> Self:
        if not (match := cls._RGX_STABLE.fullmatch(vstring)):
            raise ValueError(f'Invalid version string "{vstring}"')

        if int(match.group(1)) >= 3 and match.group(4) in (None, "p"):
            # From 3.0.0 on, releases are semantic versions and have been handled by _parse_semver
            # already, e.g. 3.0.1-rc1 is invalid. Old-scheme patch releases like 3.0.0p1 do not
            # exist and would not be comparable with semantic versions (3.0.0p1 vs. 3.0.1).
            # Betas (3.0.0b1) are still valid.
            raise ValueError(f'Invalid semantic version string "{vstring}"')

        match match.group(1, 2, 3, 4, 5, 6, 7):
            case major, minor, sub, None, None, None, None:
                return cls(
                    _BaseVersion(int(major), int(minor), int(sub)),
                    _Release.unspecified(),
                    _ReleaseCandidate(None),
                    _ReleaseMeta(None),
                )
            case major, minor, sub, None, None, rc, None:
                return cls(
                    _BaseVersion(int(major), int(minor), int(sub)),
                    _Release.unspecified(),
                    _ReleaseCandidate(int(rc)),
                    _ReleaseMeta(None),
                )
            case major, minor, sub, None, None, None, meta:
                return cls(
                    _BaseVersion(int(major), int(minor), int(sub)),
                    _Release.unspecified(),
                    _ReleaseCandidate(None),
                    _ReleaseMeta(meta),
                )
            case major, minor, sub, release_type, patch, None, None:
                return cls(
                    _BaseVersion(int(major), int(minor), int(sub)),
                    _Release(ReleaseType[release_type], int(patch)),
                    _ReleaseCandidate(None),
                    _ReleaseMeta(None),
                )
            case major, minor, sub, release_type, patch, rc, None:
                return cls(
                    _BaseVersion(int(major), int(minor), int(sub)),
                    _Release(ReleaseType[release_type], int(patch)),
                    _ReleaseCandidate(int(rc)),
                    _ReleaseMeta(None),
                )
            case major, minor, sub, release_type, patch, None, meta:
                return cls(
                    _BaseVersion(int(major), int(minor), int(sub)),
                    _Release(ReleaseType[release_type], int(patch)),
                    _ReleaseCandidate(None),
                    _ReleaseMeta(meta),
                )
            case major, minor, sub, release_type, patch, rc, None:
                return cls(
                    _BaseVersion(int(major), int(minor), int(sub)),
                    _Release(ReleaseType[release_type], int(patch)),
                    _ReleaseCandidate(int(rc)),
                    _ReleaseMeta(None),
                )
            case major, minor, sub, release_type, patch, rc, meta:
                return cls(
                    _BaseVersion(int(major), int(minor), int(sub)),
                    _Release(ReleaseType[release_type], int(patch)),
                    _ReleaseCandidate(int(rc)),
                    _ReleaseMeta(meta),
                )
            case _:
                raise ValueError(f'Cannot parse version string "{vstring}".')

    @classmethod
    def _parse_daily_version(cls, vstring: str) -> Self:
        if not (match := cls._RGX_DAILY.fullmatch(vstring)):
            raise ValueError(f'Invalid version string "{vstring}"')

        (major, minor, sub, year, month, day) = match.group(1, 2, 3, 4, 5, 6)

        return cls(
            (
                None
                if all(x is None for x in (major, minor, sub))
                else _BaseVersion(int(major), int(minor), int(sub))
            ),
            _Release(ReleaseType.daily, BuildDate(int(year), int(month), int(day))),
            _ReleaseCandidate(None),
            _ReleaseMeta(None),
        )

    def __init__(
        self,
        base: _BaseVersion | None,
        release: _Release,
        release_candidate: _ReleaseCandidate,
        meta: _ReleaseMeta,
        *,
        semver: _SemVer | None = None,
    ) -> None:
        self.base: Final = base
        self.release: Final = release
        self.release_candidate: Final = release_candidate
        self.meta: Final = meta
        # Only set for semantic versions (3.0.0 and later)
        self.semver: Final = semver

    @property
    def version_base(self) -> str:
        return "" if self.base is None else str(self.base)

    @property
    def version_without_rc(self) -> str:
        if self.semver is not None:
            if self.release_candidate.value is not None:
                return str(_semver_precedence(self.semver)[0])
            return str(dataclasses.replace(self.semver, build=None))
        return f"{'' if self.base is None else self.base}{self.release.suffix()}".lstrip("-")

    @property
    def version_rc_aware(self) -> str:
        return str(self)

    def __repr__(self) -> str:
        optional_semver = "" if self.semver is None else f", semver={self.semver!r}"
        return f"{self.__class__.__name__}({self.base!r}, {self.release!r}, {self.release_candidate!r}, {self.meta!r}{optional_semver})"

    def __str__(self) -> str:
        if self.semver is not None:
            return str(self.semver)
        optional_meta_suffix = "" if self.meta.value is None else f"+{self.meta.value}"
        optional_rc_suffix = (
            "" if self.release_candidate.value is None else f"-rc{self.release_candidate.value}"
        )
        return f"{'' if self.base is None else self.base}{self.release.suffix()}{optional_rc_suffix}{optional_meta_suffix}".lstrip(
            "-"
        )

    def __lt__(self, other: Version) -> bool:
        if not isinstance(other, Version):
            return NotImplemented

        if self.base != other.base:
            if other.base is None:
                return True
            if self.base is None:
                return False
            return self.base < other.base

        if self.semver is not None and other.semver is not None:
            return _semver_precedence(self.semver) < _semver_precedence(other.semver)

        if (self.semver is None) != (other.semver is None):
            # old-scheme 3.x versions (3.0.0b1, 3.0.0-2026.11.26) predate semantic versioning
            return self.semver is None

        if self.release != other.release:
            return self.release < other.release

        return self.release_candidate < other.release_candidate

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Version):
            return NotImplemented
        return (
            self.base == other.base
            and self.release == other.release
            and self.release_candidate == other.release_candidate
            and (
                self.semver == other.semver
                if self.semver is not None and other.semver is not None
                else self.semver is other.semver
            )
        )


def _is_positive_number(identifier: str) -> bool:
    return identifier.isdigit() and int(identifier) > 0 and not identifier.startswith("0")


def _semver_precedence(semver: _SemVer) -> tuple[_SemVer, int, int]:
    """Precedence of a Checkmk semantic version: (next release, daily < rc < release, number)

    Unlike plain semver, the dailies and release candidates of a beta precede the beta:
    3.0.0-beta.2.daily.20261126 < 3.0.0-beta.2.rc.1 < 3.0.0-beta.2 < 3.0.0-daily.20261127.
    Build metadata is ignored.
    """
    parts = [] if semver.prerelease is None else semver.prerelease.split(".")
    match parts:
        case [*release, "daily", date]:
            stage, number = 0, int(date)
        case [*release, "rc", rc]:
            stage, number = 1, int(rc)
        case _:
            release, stage, number = parts, 2, 0
    return (
        dataclasses.replace(semver, prerelease=".".join(release) or None, build=None),
        stage,
        number,
    )


VERSION_PATTERN = re.compile(r"^([.\-a-z]+)?(\d+)")


# DO NOT USE THIS. To compare versions, use `Version.from_str`.
#
# It is impossible to implement `p: str -> int` in a way that
#
#   ∀ v₁, v₂: p(v₁) < p(v₂) ⇔  Version.from_str(v₁) < Version.from_str(v₂)
#
# because there are infinitely many versions between 2.5.0 and 2.6.0 (2.5.0p1, 2.5.0p2, ...),
# but only finitely many integers between any two integers.
# This function in particular gets it wrong for large build numbers
# (e.g. 2.5.0b301 is considered higher than 2.5.0p1).
# It is only kept for existing callers that depend on the integer encoding.
def parse_check_mk_version(v: str) -> int:
    """Convert Checkmk versions into integers (lossy, see comment above).

    Parses versions of Checkmk and converts them into integers that are comparable
    for most, but not all versions.

    >>> p = parse_check_mk_version

    Watch out! This function can do more than just parse Checkmk versions :-(
    Changing this is incompatible, as it might render some rules for
    "Checkmk Agent installation auditing" invalid.
    >>> p("1.2")
    1020050000

    No idea why this should be allowed:
    >>> p("1.2.3i12p4b43")
    1020315504

    All dailies are built equal.

    >>> p("1.5.0-2019.10.10")
    1050090000

    >>> p("1.6.0-2019.10.10")
    1060090000

    >>> p("1.5.0-2019.10.24") == p("1.5.0-2018.05.05")
    True

    >>> p('1.2.4p1')
    1020450001

    >>> p('1.2.4')
    1020450000

    >>> p('1.2.4b1')
    1020420100

    >>> p('1.2.3i1p1')
    1020310101

    >>> p('1.2.3i1')
    1020310100

    >>> p('1.2.4p10')
    1020450010

    >>> p("1.5.0") > p("1.5.0p22")
    False

    >>> p("1.5.0-2019.10.10") > p("1.5.0p22")
    True

    >>> p("1.5.0p13") == p("1.5.0p13")
    True

    >>> p("1.5.0p13") > p("1.5.0p12")
    True

    >>> p("2022.06.23-sandbox-az-sles-15sp3")
    2022062390000

    """
    parts = v.split(".", 2)

    while len(parts) < 3:
        parts.append("0")

    var_map = {
        # identifier: (base-val, multiplier)
        "s": (0, 1),  # sub
        "i": (10000, 100),  # innovation
        "b": (20000, 100),  # beta
        "p": (50000, 1),  # patch-level
        "-": (90000, 0),  # daily
        ".": (90000, 0),  # daily
        # release candidates of the old scheme count as their release: 2.4.0p3-rc1 = 2.4.0p3
        "-rc": (50000, 0),
        # semantic versioning (3.0.0 and later): pre-releases count less than their release
        "-daily.": (40000, 0),  # daily (and sandbox daily) of the next patch release
        "-rc.": (45000, 1),  # release candidate of the next patch release
        "-beta.": (20000, 100),  # beta release
        # dailies and release candidates of a beta count as the beta (like 2.4.0p3-rc1)
        ".daily.": (0, 0),
        ".rc.": (0, 0),
    }

    def _extract_rest(_rest: str) -> tuple[str, int, str]:
        for match in VERSION_PATTERN.finditer(_rest):
            _var_type = match.group(1) or "s"
            _num = match.group(2)
            return _var_type, int(_num), _rest[match.end() :]
        # Default fallback.
        return "p", 0, ""

    major, minor, rest = parts
    _, sub, rest = _extract_rest(rest)

    if (sandbox := rest.find("sandbox.")) > 0:
        # semantic versioning, e.g. 3.0.2-sandbox.<name>.20261126, 3.0.0-beta.1.sandbox.<name>.20261126
        rest = f"{rest[:sandbox]}daily.0"
    elif rest.startswith("-sandbox"):
        rest = ""

    if len(major) == 4:  # daily!
        var_type, num, rest = "-", 0, ""
    else:
        # Only add the base once, else we could do it in the loop.
        var_type, num, rest = _extract_rest(rest)

    base, multiply = var_map[var_type]
    val = base
    val += num * multiply

    while rest:
        var_type, num, rest = _extract_rest(rest)
        _, multiply = var_map[var_type]
        val += num * multiply

    return int(f"{int(major):02}{int(minor):02}{sub:02}{val:05}")


class VersionsCompatible:
    @property
    def is_compatible(self) -> Literal[True]:
        return True


class VersionsIncompatible:
    @property
    def is_compatible(self) -> Literal[False]:
        return False

    def __init__(self, reason: str) -> None:
        self._reason = reason

    def __str__(self) -> str:
        return self._reason


def versions_compatible(
    from_v: Version,
    to_v: Version,
    /,
) -> VersionsCompatible | VersionsIncompatible:
    """Whether or not two versions are compatible (e.g. for omd update or remote automation calls)

    >>> c = versions_compatible

    Nightly build of master branch (with old version scheme) is always compatible as we don't know
    which major version it belongs to. It's also not that important to validate this case.

    >>> isinstance(c(Version.from_str("2.0.0i1"), Version.from_str("2021.12.13")), VersionsCompatible)
    True
    >>> isinstance(c(Version.from_str("2021.12.13"), Version.from_str("2.0.0i1")), VersionsCompatible)
    True
    >>> isinstance(c(Version.from_str("2021.12.13"), Version.from_str("2022.01.01")), VersionsCompatible)
    True
    >>> isinstance(c(Version.from_str("2022.01.01"), Version.from_str("2021.12.13")), VersionsCompatible)
    True

    Nightly branch builds e.g. 2.0.0-2022.01.01 are treated as 2.0.0.

    >>> isinstance(c(Version.from_str("2.0.0-2022.01.01"), Version.from_str("2.0.0p3")), VersionsCompatible)
    True
    >>> isinstance(c(Version.from_str("2.0.0p3"), Version.from_str("2.0.0-2022.01.01")), VersionsCompatible)
    True

    Same major is allowed

    >>> isinstance(c(Version.from_str("2.0.0i1"), Version.from_str("2.0.0p3")), VersionsCompatible)
    True
    >>> isinstance(c(Version.from_str("2.0.0p3"), Version.from_str("2.0.0i1")), VersionsCompatible)
    True
    >>> isinstance(c(Version.from_str("2.0.0p3"), Version.from_str("2.0.0p3")), VersionsCompatible)
    True

    Prev major to new is allowed #1

    >>> isinstance(c(Version.from_str("1.6.0i1"), Version.from_str("2.0.0")), VersionsCompatible)
    True
    >>> isinstance(c(Version.from_str("1.6.0p23"), Version.from_str("2.0.0")), VersionsCompatible)
    True
    >>> isinstance(c(Version.from_str("2.0.0p12"), Version.from_str("2.1.0i1")), VersionsCompatible)
    True

    Prepre major to new not allowed

    >>> str(c(Version.from_str("1.6.0p1"), Version.from_str("2.1.0p3")))
    'Target version too new (one major version jump at maximum).'
    >>> str(c(Version.from_str("1.6.0p1"), Version.from_str("2.1.0b1")))
    'Target version too new (one major version jump at maximum).'
    >>> str(c(Version.from_str("1.5.0i1"), Version.from_str("2.0.0")))
    'Target version too new (one major version jump at maximum).'
    >>> str(c(Version.from_str("1.4.0"), Version.from_str("2.0.0")))
    'Target version too new (one major version jump at maximum).'

    New major to old not allowed

    >>> str(c(Version.from_str("2.0.0"), Version.from_str("1.6.0p1")))
    'Target version too old (older major version is not supported).'
    >>> str(c(Version.from_str("2.1.0"), Version.from_str("2.0.0b1")))
    'Target version too old (older major version is not supported).'

    Specific patch release requirements

    >>> isinstance(c(Version.from_str("2.2.0p8"), Version.from_str("2.3.0i1")), VersionsCompatible)
    True
    >>> str(c(Version.from_str("2.2.0b1000"), Version.from_str("2.3.0i1")))
    'This target version requires at least 2.2.0p...'
    """

    # Daily builds of the master branch (in old format (used until 2023-11-16): YYYY.MM.DD) are
    # always treated to be compatible
    if from_v.base is None or to_v.base is None:
        return VersionsCompatible()

    if from_v.base == to_v.base:
        return VersionsCompatible()

    # Newer major to older is not allowed
    if from_v.base > to_v.base:
        return VersionsIncompatible(
            "Target version too old (older major version is not supported)."
        )

    # Now we need to detect the previous and pre-previous major version.
    # How can we do it without explicitly listing all version numbers?
    #
    # What version changes did we have?
    #
    # - Long ago we increased only the 3rd number which is not done anymore
    # - Until 1.6.0 we only increased the 2nd number
    # - With 2.0.0 we once increased the 1st number
    # - With 2.1.0 we will again only increase the 2nd number
    # - With 3.0.0 we increased the 1st number again after 2.5.0
    # - Increasing of the 1st number may happen again
    #
    # Seems we need to handle these cases for:
    #
    # - Steps in 1st number with reset of 2nd number can happen
    # - Steps in 2nd number can happen
    # - 3rd number and suffixes can completely be ignored for now
    #
    # We could implement a simple logic like this:
    #
    # - 1st number +1, newer 2nd is 0 -> it is uncertain which was the
    #                                    last release. We need an explicit
    #                                    lookup table for this situation.
    # - 1st number +2                      -> preprev major
    # - Equal 1st number and 2nd number +1 -> prev major
    # - Equal 1st number and 2nd number +2 -> preprev major
    #
    # Seems to be sufficient for now.
    #
    # Obviously, this only works as long as we keep the current version scheme.

    target_too_new = VersionsIncompatible(
        "Target version too new (one major version jump at maximum)."
    )

    if to_v.base.major - from_v.base.major > 1:
        return target_too_new  # preprev 1st number

    last_major_releases = {
        1: _BaseVersion(1, 6, 0),
        2: _BaseVersion(2, 5, 0),
    }

    if to_v.base.major - from_v.base.major == 1 and to_v.base.minor == 0:
        # prev major (e.g. last 1.x.0 before 2.0.0)
        if last_major_releases[from_v.base.major] == from_v.base:
            return _check_minimum_patch_release(from_v, to_v)
        return target_too_new  # preprev 1st number

    if to_v.base.major == from_v.base.major:
        if to_v.base.minor - from_v.base.minor > 1:
            return target_too_new  # preprev in 2nd number
        if to_v.base.minor - from_v.base.minor == 1:
            return _check_minimum_patch_release(from_v, to_v)  # prev in 2nd number, ignoring 3rd

    # Everything else is incompatible
    return target_too_new


_REQUIRED_PATCH_RELEASES_MAP: Final = {
    # max can be evaluated in place, obviously, but we keep a list for documentation.
    _BaseVersion(2, 3, 0): max(
        (
            Version.from_str("2.2.0p1"),  # at least the last major version, by default.
            Version.from_str("2.2.0p8"),  # Here we started to sign agents with SHA256
        ),
    ),
    _BaseVersion(2, 4, 0): max(
        (
            Version.from_str("2.3.0p11"),  # dcd piggyback config converted to modern format
            Version.from_str("2.3.0p26"),  # CMK-19258 - \n separated audit log
            Version.from_str("2.3.0p43"),  # SUP-27803 - \n changed custom graph size config
        ),
    ),
    _BaseVersion(2, 5, 0): max(
        (
            Version.from_str("2.4.0p3"),  # copy acknowledged werks from version to site
            Version.from_str("2.4.0p3"),  # inventory tree transformation: repr -> json
            Version.from_str("2.4.0p13"),  # make sure that rules.mk exists
            Version.from_str("2.4.0p16"),  # the-great-renaming: edition compatibility
            Version.from_str("2.4.0p23"),  # CMK-27827: ensure sites.mk exists
        ),
    ),
}


def _check_minimum_patch_release(
    from_v: Version,
    to_v: Version,
    /,
) -> VersionsCompatible | VersionsIncompatible:
    if to_v.base is None:
        return VersionsCompatible()
    if not (required_patch_release := _REQUIRED_PATCH_RELEASES_MAP.get(to_v.base)):
        return VersionsCompatible()
    if from_v >= required_patch_release:
        return VersionsCompatible()
    return VersionsIncompatible(f"This target version requires at least {required_patch_release}")
