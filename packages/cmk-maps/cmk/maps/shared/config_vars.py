#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""GUI↔daemon ``.mk``-file variable names for the Maps daemon's prepared config.

The Maps daemon has no GUI/RBAC context, so the GUI writes the daemon's runtime
config, prepared Livestatus site specs and SETUP-folder skeleton to ``.mk`` files
under ``maps.d/`` and the daemon reads them back. Both sides name the file
variables from here so the on-disk contract can't drift by a stray string edit;
the file *shapes* are pinned separately by the ``test_*_contract`` tests.

Written by ``cmk.maps.gui`` (``_config_domain`` / ``_sites`` / ``_folders``), read
by ``cmk.maps.backend.integrations`` (``checkmk_globals`` / ``checkmk_sites`` /
``checkmk_folders``). Of the authoring defaults the daemon reads only the object
defaults' templates, to know whether states have to carry labels.
"""

from typing import TypedDict

from pydantic import BaseModel, ConfigDict, field_validator

# Runtime global settings — ConfigDomainMaps' global.mk / sitespecific.mk.
VAR_CONNECTIONS = "maps_connections"
VAR_LOG_LEVEL = "maps_log_level"
VAR_STATE_REFRESH_INTERVAL = "maps_state_refresh_interval"
# The object defaults, written by the GUI's settings page; see ObjectDefaultTemplates.
VAR_OBJECT_DEFAULTS = "maps_object_defaults"
# Seconds. The daemon keeps the states it fetched for polls that long.
MAX_STATE_REFRESH_INTERVAL = 300

# Prepared Livestatus site specs — maps.d/sitespecs.mk.
VAR_SITE_SPECS = "maps_site_specs"

# Prepared SETUP-folder skeleton — maps.d/wato/folder_perms.mk.
VAR_FOLDER_PERMS = "maps_folder_perms"
# Setup's ``wato_hide_folders_without_read_permissions``, written with the skeleton.
VAR_FOLDER_HIDE_UNREADABLE = "maps_folder_hide_unreadable"


class FolderPermEntry(TypedDict):
    """One SETUP folder in the prepared skeleton stored under ``VAR_FOLDER_PERMS``.

    ``permitted_groups`` is the effective *read* permission (the folder's own
    contact groups plus those inherited from any ancestor with ``recurse_perms``),
    resolved GUI-side via the real ``Folder.groups()``. It is user-independent, so
    one file serves every viewer; the daemon only does the per-user scope match.
    """

    path: str
    title: str
    folder_id: str
    permitted_groups: list[str]


class ObjectDefaultTemplates(BaseModel):
    """The templates of the object defaults stored under ``VAR_OBJECT_DEFAULTS``.

    Every map and object without a template of its own falls back to them. The
    GUI hands them to the SPA; the daemon reads them to know whether states have
    to carry labels. A template left empty is none.
    """

    model_config = ConfigDict(frozen=True, extra="ignore")

    label_template: str | None = None
    hover_template: str | None = None
    context_template: str | None = None

    @field_validator("*", mode="before")
    @classmethod
    def _text_or_none(cls, value: object) -> str | None:
        return value if isinstance(value, str) and value else None

    def texts(self) -> list[str | None]:
        return [self.label_template, self.hover_template, self.context_template]
