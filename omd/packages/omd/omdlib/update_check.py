#!/usr/bin/env python3
# Copyright (C) 2025 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
import enum
import sys
from collections.abc import Mapping
from pathlib import Path

from pydantic import BaseModel, Field

from omdlib.dialog import dialog_menu, dialog_yesno
from omdlib.site_paths import SitePaths
from omdlib.system_apache import apache_hook_is_outdated
from omdlib.version_utils import exec_other_omd, omd_versions

from cmk.ccc.version import (
    Version,
    versions_compatible,
    VersionsCompatible,
    VersionsIncompatible,
)


class ConfirmVersion(enum.StrEnum):
    INSTALL = "install"
    ASK = "ask"


class ConfirmEdition(enum.StrEnum):
    INSTALL = "install"
    ASK = "ask"


class IgnoreEditionsIncompatible(enum.StrEnum):
    INSTALL = "install"
    ABORT = "abort"


class ConfirmRequiresRoot(enum.StrEnum):
    INSTALL = "install"
    ASK = "ask"


class IgnoreVersionsIncompatible(enum.StrEnum):
    INSTALL = "install"
    ABORT = "abort"


class OptionName(enum.StrEnum):
    confirm_version = "confirm-version"
    confirm_edition = "confirm-edition"
    confirm_requires_root = "confirm-requires-root"
    ignore_versions_incompatible = "ignore-versions-incompatible"
    ignore_editions_incompatible = "ignore-editions-incompatible"


class ConflictResolution(BaseModel, frozen=True, extra="forbid", validate_by_name=True):
    confirm_version: ConfirmVersion = Field(
        ConfirmVersion.ASK,
        validation_alias=OptionName.confirm_version,
    )
    confirm_edition: ConfirmEdition = Field(
        ConfirmEdition.ASK,
        validation_alias=OptionName.confirm_edition,
    )
    ignore_editions_incompatible: IgnoreEditionsIncompatible = Field(
        IgnoreEditionsIncompatible.ABORT,
        validation_alias=OptionName.ignore_editions_incompatible,
    )
    confirm_requires_root: ConfirmRequiresRoot = Field(
        ConfirmRequiresRoot.ASK,
        validation_alias=OptionName.confirm_requires_root,
    )
    ignore_versions_incompatible: IgnoreVersionsIncompatible = Field(
        IgnoreVersionsIncompatible.ABORT,
        validation_alias=OptionName.ignore_versions_incompatible,
    )


def _omd_to_check_mk_version(omd_version: str) -> Version:
    """
    >>> f = _omd_to_check_mk_version
    >>> f("2.5.0p3.pro")
    Version(_BaseVersion(major=2, minor=5, sub=0), _Release(release_type=ReleaseType.p, value=3), _ReleaseCandidate(value=None), _ReleaseMeta(value=None))
    >>> f("1.6.0p3.cee")
    Version(_BaseVersion(major=1, minor=6, sub=0), _Release(release_type=ReleaseType.p, value=3), _ReleaseCandidate(value=None), _ReleaseMeta(value=None))
    >>> f("2.0.0p3.cee")
    Version(_BaseVersion(major=2, minor=0, sub=0), _Release(release_type=ReleaseType.p, value=3), _ReleaseCandidate(value=None), _ReleaseMeta(value=None))
    >>> f("2021.12.13.cee")
    Version(None, _Release(release_type=ReleaseType.daily, value=BuildDate(year=2021, month=12, day=13)), _ReleaseCandidate(value=None), _ReleaseMeta(value=None))
    """
    parts = omd_version.split(".")

    # Strip the edition suffix away
    del parts[-1]

    return Version.from_str(".".join(parts))


def _omd_versions_compatible(
    from_version: str, to_version: str
) -> VersionsCompatible | VersionsIncompatible:
    """
    A version this Checkmk version doesn't know, e.g. one of a newer version scheme, is not
    compatible:

    >>> str(_omd_versions_compatible("3.0.0-alpha.1.ultimate", "2.5.0p1.ultimate"))
    'Unknown version: Invalid version string "3.0.0-alpha.1"'
    """
    try:
        cmk_from_version = _omd_to_check_mk_version(from_version)
        cmk_to_version = _omd_to_check_mk_version(to_version)
    except ValueError as e:
        return VersionsIncompatible(f"Unknown version: {e}")
    return versions_compatible(cmk_from_version, cmk_to_version)


def _obtain_force_options(force: bool) -> dict[str, str]:
    if force:
        return {
            OptionName.confirm_version: ConfirmVersion.INSTALL,
            OptionName.confirm_edition: ConfirmEdition.INSTALL,
            OptionName.ignore_editions_incompatible: IgnoreEditionsIncompatible.INSTALL,
            OptionName.confirm_requires_root: ConfirmRequiresRoot.INSTALL,
            OptionName.ignore_versions_incompatible: IgnoreVersionsIncompatible.INSTALL,
        }
    return {}


def prepare_conflict_resolution(options: Mapping[str, object], force: bool) -> ConflictResolution:
    set_options = {
        option: set_value
        for option, set_value in [
            (OptionName.confirm_version, ConfirmVersion.INSTALL),
            (OptionName.confirm_edition, ConfirmEdition.INSTALL),
            (OptionName.ignore_editions_incompatible, IgnoreEditionsIncompatible.INSTALL),
            (OptionName.confirm_requires_root, ConfirmRequiresRoot.INSTALL),
            (OptionName.ignore_versions_incompatible, IgnoreVersionsIncompatible.INSTALL),
        ]
        if option in options
    }
    force_options = _obtain_force_options(force)
    if force_options and set_options:
        sys.exit(
            "legacy argument --force cannot be combined with the option(s): "
            + ", ".join(set_options)
        )
    return ConflictResolution.model_validate(_obtain_force_options(force) | set_options)


def check_update_possible(
    from_edition: str,
    to_edition: str,
    from_version: str,
    to_version: str,
    site_name: str,
    resolution: ConflictResolution,
    versions_path: Path = Path("/omd/versions/"),
) -> None:
    # source and target are identical if 'omd update' is called
    # from within a site. In that case we make the user choose
    # the target version explicitely and the re-exec the bin/omd
    # of the target version he has choosen.
    if from_version == to_version:
        possible_versions = [v for v in omd_versions(versions_path) if v != from_version]
        possible_versions.sort(reverse=True)
        if len(possible_versions) == 0:
            sys.exit("There is no other OMD version to update to.")
        elif len(possible_versions) == 1:
            to_version = possible_versions[0]
        else:
            success, to_version = dialog_menu(
                "Choose target version",
                "Please choose the version this site should be updated to",
                [(v, "Version %s" % v) for v in possible_versions],
                possible_versions[0],
                "Update now",
                "Cancel",
            )
            if not success:
                sys.exit("Aborted.")
        exec_other_omd(to_version)

    if resolution.ignore_versions_incompatible is IgnoreVersionsIncompatible.ABORT and isinstance(
        compatibility := _omd_versions_compatible(from_version, to_version),
        VersionsIncompatible,
    ):
        sys.exit(
            f"ERROR: You are trying to update from {from_version} to {to_version} which is not "
            f"supported. Reason: {compatibility}\n\n"
            "* Major downgrades are not supported\n"
            "* Major version updates need to be done step by step.\n\n"
            "If you are really sure about what you are doing, you can still do the "
            f"update with '--{OptionName.ignore_versions_incompatible}'.\n"
            "But you will be on your own from there."
        )

    # This line is reached, if the version of the OMD binary (the target)
    # is different from the current version of the site.
    if resolution.confirm_version is ConfirmVersion.ASK and not dialog_yesno(
        "You are going to update the site %s from version %s to version %s. "
        "This will include updating all of your configuration files and merging "
        "changes in the default files with changes made by you. In case of conflicts "
        "your help will be needed." % (site_name, from_version, to_version),
        "Update!",
        "Abort",
    ):
        sys.exit("Aborted.")

    # In case the user changes the installed Checkmk Edition during update let the
    # user confirm this step.
    if (
        resolution.ignore_editions_incompatible is IgnoreEditionsIncompatible.ABORT
        and from_edition == "ultimatemt"
        and to_edition != "ultimatemt"
    ):
        sys.exit(
            f"ERROR: Changing from {from_edition.title()} to {to_edition.title()} is not possible. Aborted."
        )

    if (
        resolution.confirm_edition is ConfirmEdition.ASK
        and from_edition != to_edition
        and not dialog_yesno(
            text=f"You are changing your edition from {from_edition.title()} to {to_edition.title()}. Is this intended?",
            default_no=True,
        )
    ):
        sys.exit("Aborted.")

    if (
        resolution.confirm_requires_root is ConfirmRequiresRoot.ASK
        and apache_hook_is_outdated(SitePaths.from_site_name(site_name).apache_conf)
        and not dialog_yesno(
            "This update requires additional actions: The system apache configuration has changed "
            "with the new version and needs to be updated.\n\n"
            f"You will have to execute 'omd update-apache-config {site_name}' as root user. "
            f"Running 'omd -V {to_version} update {site_name}' as root does this for you.\n\n"
            "Otherwise, please do it right after 'omd update' to prevent inconsistencies. If "
            "nobody with root access can do it now, consider postponing the update. Have a look "
            "at #22273 for further information.\n\n"
            "Do you want to proceed?"
        )
    ):
        sys.exit("Aborted.")
