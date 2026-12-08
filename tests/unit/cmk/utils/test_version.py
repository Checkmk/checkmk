#!/usr/bin/env python3
# Copyright (C) 2023 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.


from pathlib import Path

import pytest

import cmk.ccc.version as cmk_version
from cmk.ccc.version import parse_check_mk_version, Version, versions_compatible, VersionsCompatible


def test_version() -> None:
    assert isinstance(cmk_version.__version__, str)


class TestVersion:
    def test_stable(self) -> None:
        Version.from_str("1.2.3")

    def test_innovation(self) -> None:
        Version.from_str("1.2.4i8")

    def test_beta(self) -> None:
        Version.from_str("1.2.4b1")

    def test_patch(self) -> None:
        Version.from_str("1.2.4p3")

    def test_stable_daily(self) -> None:
        Version.from_str("1.2.3-2023.12.24")

    def test_master_daily_old_scheme(self) -> None:
        Version.from_str("2023.12.24")

    def test_invalid_vtype(self) -> None:
        with pytest.raises(ValueError):
            Version.from_str("1.2.3g5")

    def test_invalid_combo(self) -> None:
        # currently invalid.
        with pytest.raises(ValueError):
            Version.from_str("1.2.3b5-2023.01.01")
        with pytest.raises(ValueError):
            Version.from_str("2.2.0rc1")
        with pytest.raises(ValueError):
            Version.from_str("2.2.0p5-rc")
        with pytest.raises(ValueError):
            Version.from_str("1.2.3-2023.12.24-rc1")
        with pytest.raises(ValueError):
            Version.from_str("2023.12.24-rc1")

    @pytest.mark.parametrize(
        "vers",
        [
            Version.from_str("2.3.0p34"),
            Version.from_str("2.3.0p34-rc42"),
            Version.from_str("2.3.0p34-rc42+security"),
            Version.from_str("1.2.3-2023.12.24"),
            Version.from_str("2023.12.24"),
        ],
    )
    def test_roundtrip(self, vers: Version) -> None:
        assert Version.from_str(str(vers)) == vers

    def test_version_base_master(self) -> None:
        assert Version.from_str("1984.04.01").version_base == ""

    def test_version_base_stable(self) -> None:
        assert Version.from_str("1.2.3").version_base == "1.2.3"

    def test_version_base_release(self) -> None:
        assert Version.from_str("1.5.6p8").version_base == "1.5.6"

    def test_version_base_stable_daily(self) -> None:
        assert Version.from_str("1.2.3-2023.12.24").version_base == "1.2.3"

    def test_version_release_candidate(self) -> None:
        assert Version.from_str("2.3.0b4-rc1").release_candidate.value == 1

    def test_version_meta_data(self) -> None:
        assert Version.from_str("2.3.0p21+security").meta.value == "security"

    def test_version_without_rc_master(self) -> None:
        assert Version.from_str("1984.04.01").version_without_rc == "1984.04.01"

    def test_version_without_rc_stable(self) -> None:
        assert Version.from_str("1.2.3").version_without_rc == "1.2.3"

    def test_version_without_rc_release(self) -> None:
        assert Version.from_str("1.5.6p8").version_without_rc == "1.5.6p8"

    def test_version_without_rc_release_candidate(self) -> None:
        assert Version.from_str("2.3.0b4-rc1").version_without_rc == "2.3.0b4"

    def test_version_without_rc_stable_daily(self) -> None:
        assert Version.from_str("1.2.3-2023.12.24").version_without_rc == "1.2.3-2023.12.24"

    def test_version_without_rc_stable_daily_and_edition(self) -> None:
        assert (
            Version.from_str("1.2.3-2023.12.24.ultimate").version_without_rc == "1.2.3-2023.12.24"
        )

    def test_version_rc_aware_master(self) -> None:
        assert Version.from_str("1984.04.01").version_rc_aware == "1984.04.01"

    def test_version_rc_aware_stable(self) -> None:
        assert Version.from_str("1.2.3").version_rc_aware == "1.2.3"

    def test_version_rc_aware_stable_release_candidate(self) -> None:
        assert Version.from_str("1.2.3-rc1").version_rc_aware == "1.2.3-rc1"

    def test_version_rc_aware_release(self) -> None:
        assert Version.from_str("1.5.6p8").version_rc_aware == "1.5.6p8"

    def test_version_rc_aware_release_candidate(self) -> None:
        assert Version.from_str("2.3.0b4-rc1").version_rc_aware == "2.3.0b4-rc1"

    def test_version_rc_aware_stable_daily(self) -> None:
        assert Version.from_str("1.2.3-2023.12.24").version_rc_aware == "1.2.3-2023.12.24"

    @pytest.mark.parametrize(
        "vers, expected",
        [
            (
                Version.from_str("1.2.3"),
                "Version(_BaseVersion(major=1, minor=2, sub=3), _Release(release_type=ReleaseType.na, value=0), _ReleaseCandidate(value=None), _ReleaseMeta(value=None))",
            ),
            (
                Version.from_str("1.2.3+security"),
                "Version(_BaseVersion(major=1, minor=2, sub=3), _Release(release_type=ReleaseType.na, value=0), _ReleaseCandidate(value=None), _ReleaseMeta(value='security'))",
            ),
            (
                Version.from_str("1.2.3-rc7"),
                "Version(_BaseVersion(major=1, minor=2, sub=3), _Release(release_type=ReleaseType.na, value=0), _ReleaseCandidate(value=7), _ReleaseMeta(value=None))",
            ),
            (
                Version.from_str("2024.03.14"),
                "Version(None, _Release(release_type=ReleaseType.daily, value=BuildDate(year=2024, month=3, day=14)), _ReleaseCandidate(value=None), _ReleaseMeta(value=None))",
            ),
            (
                Version.from_str("1.4.5p8"),
                "Version(_BaseVersion(major=1, minor=4, sub=5), _Release(release_type=ReleaseType.p, value=8), _ReleaseCandidate(value=None), _ReleaseMeta(value=None))",
            ),
            (
                Version.from_str("1.2.3-2024.09.09"),
                "Version(_BaseVersion(major=1, minor=2, sub=3), _Release(release_type=ReleaseType.daily, value=BuildDate(year=2024, month=9, day=9)), _ReleaseCandidate(value=None), _ReleaseMeta(value=None))",
            ),
            (
                Version.from_str("1.2.3-2023.12.24.ultimate"),
                "Version(_BaseVersion(major=1, minor=2, sub=3), _Release(release_type=ReleaseType.daily, value=BuildDate(year=2023, month=12, day=24)), _ReleaseCandidate(value=None), _ReleaseMeta(value=None))",
            ),
            (
                Version.from_str("2.2.0p5-rc1"),
                "Version(_BaseVersion(major=2, minor=2, sub=0), _Release(release_type=ReleaseType.p, value=5), _ReleaseCandidate(value=1), _ReleaseMeta(value=None))",
            ),
            (
                Version.from_str("2.2.0p5-rc1+security"),
                "Version(_BaseVersion(major=2, minor=2, sub=0), _Release(release_type=ReleaseType.p, value=5), _ReleaseCandidate(value=1), _ReleaseMeta(value='security'))",
            ),
            (
                Version.from_str("2.2.0p5+security"),
                "Version(_BaseVersion(major=2, minor=2, sub=0), _Release(release_type=ReleaseType.p, value=5), _ReleaseCandidate(value=None), _ReleaseMeta(value='security'))",
            ),
        ],
    )
    def test_repr(self, vers: Version, expected: str) -> None:
        assert repr(vers) == expected

    @pytest.mark.parametrize(
        "vers, expected",
        [
            (Version.from_str("1.2.3"), "1.2.3"),
            (Version.from_str("2024.03.14"), "2024.03.14"),
            (Version.from_str("1.4.5p8"), "1.4.5p8"),
            (Version.from_str("1.7.8p9-rc1"), "1.7.8p9-rc1"),
            (Version.from_str("1.7.8p9-rc1+security"), "1.7.8p9-rc1+security"),
            (Version.from_str("1.2.3-2024.09.09"), "1.2.3-2024.09.09"),
            (Version.from_str("2022.06.23-sandbox-az-sles-15sp3"), "2022.06.23"),
        ],
    )
    def test_str(self, vers: Version, expected: str) -> None:
        assert str(vers) == expected

    @pytest.mark.parametrize(
        "smaller, bigger",
        [
            (Version.from_str("1.2.0b1"), Version.from_str("1.2.0b2")),
            (Version.from_str("1.2.0i1"), Version.from_str("1.2.0i2")),
            (Version.from_str("1.2.0"), Version.from_str("1.2.0p1")),
            (Version.from_str("1.2.0p1"), Version.from_str("1.2.0p2")),
            (Version.from_str("1.2.0b1"), Version.from_str("1.2.0")),
            (Version.from_str("1.2.0"), Version.from_str("1.2.1")),
            (Version.from_str("1.2.3-2024.09.09"), Version.from_str("1.2.4-1970.01.01")),
            (Version.from_str("1.2.3"), Version.from_str("1.2.4")),
            (Version.from_str("2.0.0"), Version.from_str("2.0.0-2020.05.26")),
            (Version.from_str("2.0.0-2019.05.26"), Version.from_str("2.0.0-2020.05.26")),
            (Version.from_str("2.0.0-2020.04.26"), Version.from_str("2.0.0-2020.05.26")),
            (Version.from_str("2.0.0-2020.05.25"), Version.from_str("2.0.0-2020.05.26")),
            (Version.from_str("2.0.0b2"), Version.from_str("2.0.0-2020.05.26")),
            (Version.from_str("2.0.0i2"), Version.from_str("2.0.0-2020.05.26")),
            (Version.from_str("2.0.0p7"), Version.from_str("2.0.0-2020.05.26")),
            (Version.from_str("1.2.1"), Version.from_str("2.0.0")),
            (Version.from_str("2.0.0-2020.05.26"), Version.from_str("2.0.1-2020.05.26")),
            (Version.from_str("2.0.0-2020.05.25"), Version.from_str("2020.05.26")),
            (Version.from_str("2020.04.26"), Version.from_str("2020.05.26")),
            (Version.from_str("2020.05.25"), Version.from_str("2020.05.26")),
            (Version.from_str("2022.06.01"), Version.from_str("2022.06.02-sandbox-lm-2.2-thing")),
            (Version.from_str("2024.03.12"), Version.from_str("2024.03.14")),
            (Version.from_str("2.0.0-2020.05.26"), Version.from_str("2.1.0-2020.05.26")),
            (
                Version.from_str("2.1.0-2022.06.01"),
                Version.from_str("2.1.0-2022.06.02-sandbox-lm-2.2-thing"),
            ),
            (Version.from_str("1.4.5p8"), Version.from_str("1.5.5p4")),
            (Version.from_str("2.3.0p8-rc1"), Version.from_str("2.3.0p8-rc2")),
            (Version.from_str("2.3.0p8-rc1"), Version.from_str("2.3.0p9")),
            (Version.from_str("2.3.0p8"), Version.from_str("2.3.0p9-rc1")),
            (Version.from_str("2.3.0p8"), Version.from_str("2.3.0p9+security")),
            (Version.from_str("2.3.0p8+security"), Version.from_str("2.3.0p9")),
            (Version.from_str("2.3.0p8-rc1+security"), Version.from_str("2.3.0p8-rc2+security")),
        ],
    )
    def test_lt(self, smaller: Version, bigger: Version) -> None:
        assert smaller < bigger

    def test_lt_unknown(self) -> None:
        with pytest.raises(ValueError):
            _ = Version.from_str("2.3.0p8-rc1") < Version.from_str("2.3.0p8")

    @pytest.mark.parametrize(
        "one, other, equal",
        [
            (Version.from_str("1.2.3"), Version.from_str("1.2.3"), True),
            (Version.from_str("1.2.3"), Version.from_str("1.3.3"), False),
            (Version.from_str("2024.03.14"), Version.from_str("2024.03.14"), True),
            (Version.from_str("2024.03.13"), Version.from_str("2024.03.14"), False),
            (Version.from_str("1.4.5p8"), Version.from_str("1.4.5p8"), True),
            (Version.from_str("1.4.5p8"), Version.from_str("1.4.5p7"), False),
            (Version.from_str("1.2.3-2024.09.09"), Version.from_str("1.2.3-2024.09.09"), True),
            (Version.from_str("1.2.3-2024.09.09"), Version.from_str("1.2.3-2024.09.19"), False),
            (Version.from_str("2024.03.13"), Version.from_str("1.4.5p8"), False),
            (Version.from_str("2.3.0p5-rc2"), Version.from_str("2.3.0p5-rc2"), True),
            (Version.from_str("2.3.0p5-rc2"), Version.from_str("2.3.0p5-rc3"), False),
            (
                Version.from_str("2.3.0p5-rc3+security"),
                Version.from_str("2.3.0p5-rc3+security"),
                True,
            ),
            (
                Version.from_str("2.3.0p5-rc4+security"),
                Version.from_str("2.3.0p5-rc4"),
                True,  # https://semver.org/#spec-item-10, Build metadata MUST be ignored when determining version precedence
            ),
        ],
    )
    def test_eq(self, one: Version, other: Version, equal: bool) -> None:
        assert (one == other) is equal


@pytest.mark.parametrize(
    "version_string, expected",
    [
        ("1.5.0-2019.10.10", 1050090000),
        ("1.6.0-2019.10.10", 1060090000),
        ("1.5.0-2019.10.24", 1050090000),
        ("1.2.4p1", 1020450001),
        ("1.2.4", 1020450000),
        ("1.2.4b1", 1020420100),
        ("1.2.3p1", 1020350001),
        ("1.2.3i1", 1020310100),
        ("1.2.4p10", 1020450010),
        ("1.5.0-2019.10.10", 1050090000),
        ("1.5.0p22", 1050050022),
        ("2020.05.26", 2020052690000),
        ("2022.06.23-sandbox-az-sles-15sp3", 2022062390000),
        pytest.param("2.1.0p17-rc3", 2010050017, id="release candidate counts as its release"),
        pytest.param("3.0.2", 3000250000, id="semver release"),
        pytest.param("3.0.2-rc.3", 3000245003, id="semver release candidate"),
        pytest.param("3.0.2-daily.20261126", 3000240000, id="semver daily"),
        pytest.param("3.0.2-sandbox.tb-foo.20261126", 3000240000, id="semver sandbox daily"),
        pytest.param("3.0.0-beta.2", 3000020200, id="semver beta"),
        pytest.param("3.0.0-beta.2.rc.1", 3000020200, id="semver beta rc counts as its beta"),
        pytest.param("3.0.0-beta.2.daily.20261126", 3000020200, id="semver beta daily"),
        pytest.param(
            "3.0.0-beta.2.sandbox.tb-foo.20261126", 3000020200, id="semver beta sandbox daily"
        ),
    ],
)
def test_parse_check_mk_version(version_string: str, expected: int) -> None:
    assert parse_check_mk_version(version_string) == expected


def test_omd_version_reads_from_version_link(tmp_path: Path) -> None:
    link_path = tmp_path / "version"
    link_path.symlink_to("/omd/versions/2016.09.12.pro")
    # Is set dynamically by fake_version_and_paths
    assert cmk_version.orig_omd_version(link_path.parent) == "2016.09.12.pro"  # type: ignore[attr-defined]
    link_path.unlink()


class TestEdition:
    @pytest.mark.parametrize(
        "omd_version_str, expected",
        [
            ("1.4.0i1.community", cmk_version.Edition.COMMUNITY),
            ("1.4.0i1.pro", cmk_version.Edition.PRO),
            ("2016.09.22.pro", cmk_version.Edition.PRO),
            ("2.1.0p3.ultimatemt", cmk_version.Edition.ULTIMATEMT),
            ("2.1.0p3.ultimate", cmk_version.Edition.ULTIMATE),
            ("2.1.0p3.cloud", cmk_version.Edition.CLOUD),
        ],
    )
    def test_from_version_string(self, omd_version_str: str, expected: cmk_version.Edition) -> None:
        assert cmk_version.Edition.from_version_string(omd_version_str) is expected


class TestSemanticVersion:
    """From 3.0.0 on, Checkmk versions follow https://semver.org"""

    @pytest.mark.parametrize(
        "version_string",
        [
            pytest.param("3.0.0", id="first release"),
            pytest.param("3.0.12", id="patch release"),
            pytest.param("3.0.0-beta.2", id="beta release"),
            pytest.param("3.0.0-beta.2.rc.1", id="beta release candidate"),
            pytest.param("3.0.0-beta.2.daily.20261126", id="beta daily"),
            pytest.param("3.0.1-rc.2", id="release candidate"),
            pytest.param("3.0.1-rc.12+security", id="release candidate with metadata"),
            pytest.param("3.0.1+security", id="release with metadata"),
            pytest.param("3.0.2-daily.20261126", id="daily"),
            pytest.param("10.20.30", id="two-digit parts"),
            pytest.param("3.0.1337", id="patch releases beyond 99"),
            pytest.param("1999.0.0", id="majors below 2000"),
        ],
    )
    def test_str_is_the_parsed_version_string(self, version_string: str) -> None:
        assert str(Version.from_str(version_string)) == version_string

    @pytest.mark.parametrize(
        "version_string, expected",
        [
            pytest.param(
                "3.0.2-sandbox.lm-thing.20261126", "3.0.2-daily.20261126", id="sandbox daily"
            ),
            pytest.param(
                "3.0.0-beta.2.sandbox.lm-thing.20261126",
                "3.0.0-beta.2.daily.20261126",
                id="beta sandbox daily",
            ),
        ],
    )
    def test_sandbox_daily_drops_the_sandbox_name(self, version_string: str, expected: str) -> None:
        assert str(Version.from_str(version_string)) == expected

    @pytest.mark.parametrize(
        "version_string",
        [
            pytest.param("3.0.1-rc1", id="rc without dot"),
            pytest.param("3.0.1-rc.0", id="rc zero"),
            pytest.param("3.0.1-rc.01", id="rc with leading zero"),
            pytest.param("3.0.01", id="patch with leading zero"),
            pytest.param("3.0.2-daily.2026.11.26", id="daily with dotted date"),
            pytest.param("3.0.2-daily", id="daily without date"),
            pytest.param("3.0.2-sandbox.20261126", id="sandbox without name"),
            pytest.param("3.0.0p1", id="old-scheme patch release"),
            pytest.param("3.0.0p1-rc2", id="old-scheme patch release candidate"),
            pytest.param("3.0.0-beta.0", id="beta zero"),
            pytest.param("3.0.0-beta", id="beta without number"),
            pytest.param("3.0.1-beta.1", id="beta of a patch release"),
            pytest.param("3.0.0-beta.1-rc.1", id="beta rc with dash"),
            pytest.param("3.0.0-rc.1.beta.1", id="rc before beta"),
        ],
    )
    def test_invalid_semantic_version_string_raises(self, version_string: str) -> None:
        with pytest.raises(ValueError):
            Version.from_str(version_string)

    @pytest.mark.parametrize(
        "version_string",
        [
            pytest.param("3.0.0b1", id="beta"),
            pytest.param("3.0.0-2026.11.26", id="daily"),
        ],
    )
    def test_old_scheme_3x_versions_still_parse(self, version_string: str) -> None:
        assert str(Version.from_str(version_string)) == version_string

    @pytest.mark.parametrize(
        "version_string",
        [
            pytest.param("3.0.0", id="first release"),
            pytest.param("3.0.7", id="patch release"),
            pytest.param("3.0.7-rc.1", id="release candidate"),
            pytest.param("3.0.7-daily.20261126", id="daily"),
            pytest.param("3.0.0-beta.2", id="beta release"),
            pytest.param("3.0.0-beta.2.rc.1", id="beta release candidate"),
        ],
    )
    def test_version_base_is_the_branch(self, version_string: str) -> None:
        assert Version.from_str(version_string).version_base == "3.0.0"

    @pytest.mark.parametrize(
        "version_string, expected",
        [
            pytest.param("3.0.7-rc.3", "3.0.7", id="release candidate"),
            pytest.param("3.0.7-rc.3+security", "3.0.7", id="release candidate with metadata"),
            pytest.param("3.0.7-daily.20261126", "3.0.7-daily.20261126", id="daily"),
            pytest.param("3.0.0-beta.2.rc.3", "3.0.0-beta.2", id="beta release candidate"),
            pytest.param(
                "3.0.0-beta.2.daily.20261126", "3.0.0-beta.2.daily.20261126", id="beta daily"
            ),
        ],
    )
    def test_version_without_rc_leaves_out_release_candidate_and_meta(
        self, version_string: str, expected: str
    ) -> None:
        assert Version.from_str(version_string).version_without_rc == expected

    @pytest.mark.parametrize(
        "version_string",
        [
            pytest.param("3.0.1-rc.12", id="release candidate"),
            pytest.param("3.0.0-beta.2.rc.12", id="beta release candidate"),
        ],
    )
    def test_release_candidate_is_the_number_after_rc_dot(self, version_string: str) -> None:
        assert Version.from_str(version_string).release_candidate.value == 12

    def test_beta_is_a_beta_release(self) -> None:
        release = Version.from_str("3.0.0-beta.2").release
        assert (release.release_type, release.value) == (cmk_version.ReleaseType.b, 2)

    @pytest.mark.parametrize(
        "older, newer",
        [
            pytest.param("2.5.0p30", "3.0.0-daily.20261101", id="2.x before 3.x daily"),
            pytest.param("3.0.0b1", "3.0.0-rc.1", id="old-scheme beta before release candidate"),
            pytest.param("3.0.0-daily.20261101", "3.0.0-rc.1", id="daily before release candidate"),
            pytest.param("3.0.0-rc.2", "3.0.0-rc.10", id="release candidates numerically"),
            pytest.param("3.0.0-rc.10", "3.0.0", id="release candidate before release"),
            pytest.param("3.0.0", "3.0.1-daily.20261126", id="release before next daily"),
            pytest.param("3.0.1-daily.20261126", "3.0.1-daily.20261127", id="dailies by date"),
            pytest.param("3.0.1", "3.0.2", id="patch releases"),
            pytest.param("3.0.9", "3.0.10", id="patch releases numerically"),
            pytest.param("3.0.10", "3.1.0-daily.20270101", id="minor before patch"),
            pytest.param("2.5.0p30", "3.0.0-beta.1.daily.20261101", id="2.x before beta daily"),
            pytest.param("3.0.0b1", "3.0.0-beta.1.daily.20261101", id="old-scheme beta first"),
            pytest.param(
                "3.0.0-2026.12.24", "3.0.0-beta.1.daily.20261101", id="old-scheme daily first"
            ),
            pytest.param(
                "3.0.0-beta.1.daily.20261201", "3.0.0-beta.1.rc.1", id="beta daily before rc"
            ),
            pytest.param("3.0.0-beta.1.rc.2", "3.0.0-beta.1.rc.10", id="beta rcs numerically"),
            pytest.param("3.0.0-beta.1.rc.10", "3.0.0-beta.1", id="beta rc before beta"),
            pytest.param(
                "3.0.0-beta.1", "3.0.0-beta.2.daily.20261202", id="beta before next beta daily"
            ),
            pytest.param("3.0.0-beta.9", "3.0.0-beta.10", id="betas numerically"),
            pytest.param("3.0.0-beta.2", "3.0.0-daily.20261203", id="beta before release daily"),
            pytest.param("3.0.0-beta.2", "3.0.0-rc.1", id="beta before release candidate"),
        ],
    )
    def test_older_version_is_less(self, older: str, newer: str) -> None:
        assert Version.from_str(older) < Version.from_str(newer)

    @pytest.mark.parametrize(
        "one, other",
        [
            pytest.param("3.0.1", "3.0.2", id="patch releases"),
            pytest.param("3.0.1", "3.0.1-rc.1", id="release and its candidate"),
            pytest.param("3.0.0-beta.1", "3.0.0-beta.1.rc.1", id="beta and its candidate"),
            pytest.param("3.0.0-beta.1", "3.0.0b1", id="beta and old-scheme beta"),
        ],
    )
    def test_different_versions_are_not_equal(self, one: str, other: str) -> None:
        assert Version.from_str(one) != Version.from_str(other)

    def test_metadata_is_ignored_for_equality(self) -> None:
        assert Version.from_str("3.0.1+security") == Version.from_str("3.0.1")


@pytest.mark.parametrize(
    "from_version, to_version",
    [
        pytest.param("2.5.0p999", "3.0.0", id="3.0.0 after a 2.5.0 patch release"),
        pytest.param("2.5.0p999", "3.0.3", id="3.0 patch release after a 2.5.0 patch release"),
        pytest.param("2.5.0p999", "3.0.0-beta.1", id="3.0.0 beta after a 2.5.0 patch release"),
        pytest.param("2.5.0p999", "3.0.0-beta.1.daily.20261207", id="3.0.0 beta daily after 2.5.0"),
        pytest.param("2.5.0p999", "3.0.1-rc.2", id="3.0 release candidate after 2.5.0"),
        pytest.param("3.0.0-beta.1.daily.20261126", "3.0.0-beta.2", id="semver beta daily to beta"),
        pytest.param("3.0.0-beta.2", "3.0.0", id="semver beta to release"),
        pytest.param("3.0.0", "3.0.1", id="next semver patch release"),
    ],
)
def test_versions_are_compatible(from_version: str, to_version: str) -> None:
    assert isinstance(
        versions_compatible(Version.from_str(from_version), Version.from_str(to_version)),
        VersionsCompatible,
    )


@pytest.mark.parametrize(
    "from_version, to_version",
    [
        pytest.param("3.0.0-beta.1.daily.20261207", "2.5.0p999", id="3.0 beta daily to 2.5.0"),
        pytest.param("3.0.1", "2.5.0p999", id="3.0 patch release to 2.5.0"),
    ],
)
def test_downgrade_from_semver_is_incompatible(from_version: str, to_version: str) -> None:
    assert not isinstance(
        versions_compatible(Version.from_str(from_version), Version.from_str(to_version)),
        VersionsCompatible,
    )
