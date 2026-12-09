#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
import os
import re
import sys
from collections.abc import Collection
from pathlib import Path
from typing import NoReturn


def default_version(versions_path: Path) -> str:
    return (versions_path / "default").resolve().name


def omd_versions(versions_path: Path = Path("/omd/versions")) -> Collection[str]:
    try:
        return sorted(d.name for d in versions_path.iterdir() if d.name != "default")
    except FileNotFoundError:
        return []


def version_exists(v: str, versions_path: Path = Path("/omd/versions")) -> bool:
    return v in omd_versions(versions_path)


def version_from_site_dir(site_dir: Path) -> str | None:
    """The version of a site is solely determined by the link ~SITE/version
    In case the version of a site can not be determined, it reports None."""
    try:
        return (site_dir / "version").readlink().name
    except Exception:
        return None


def werk_18891_warning(version: str) -> str:
    return (
        f"WARNING: Executing vulnerable omd version '{version}'.\n"
        f"For more details on this vulnerability and the required updates, see:\n"
        f"https://checkmk.com/werk/18891\n"
    )


def ensure_version_exists(version: str) -> None:
    if not version_exists(version):
        available = " ".join(omd_versions())
        sys.exit(f"Version {version} is not installed, available versions:\n{available}\n")


def exec_other_omd(version: str) -> NoReturn:
    """Rerun current omd command with other version"""
    omd_path = "/omd/versions/%s/bin/omd" % version
    ensure_version_exists(version)

    # Prevent inheriting environment variables from this versions/site environment
    # into the executed omd call. The omd call must import the python version related
    # modules and libraries. This only works when PYTHONPATH and LD_LIBRARY_PATH are
    # not already set when calling omd.
    os.environ.pop("PYTHONPATH", None)
    os.environ.pop("LD_LIBRARY_PATH", None)

    os.execv(omd_path, sys.argv)
    sys.exit("Cannot run bin/omd of version %s." % version)


_MAJOR_VERSION = re.compile(r"(\d{1,2})\.\d+\.\d+")


def verify_security(version: str, versions_path: Path = Path("/omd/versions")) -> bool:
    """Whether the omd of the given version contains the fix of werk 18891

    All versions from 3.0.0 on contain the fix. Older versions are fixed if they
    ship the flag file. We still ship the flag file, because omd 2.x checks for it
    in newer versions. Once omd 2.x is no longer supported, remove the flag file
    and this check.

    A version that is not installed is never considered secure: callers rely on
    this to run its bin/omd.
    """
    if (match := _MAJOR_VERSION.match(version)) and int(match.group(1)) >= 3:
        return (versions_path / version).is_dir()
    return (versions_path / version / "share/omd/security-werk-18891.flag").exists()
