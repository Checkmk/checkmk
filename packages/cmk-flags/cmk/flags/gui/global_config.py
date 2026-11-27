#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""GUI integration for experimental flags.

This module exposes the file-backed experimental flags (defined in the ``cmk-flags``
package) in the global settings UI. Changed flags are visible to consumer after
all changes are activated.

The config variables are generated from
:data:`cmk.flags.gui.descriptions.FLAG_DESCRIPTIONS`, so declaring and describing a
flag is enough to make it appear in the UI -- no per-flag boilerplate here.

Who sees a flag depends on the lifecycle stage of its feature: unfinished
features only on development sites (see :func:`is_development_site`),
experimental features for every user.
"""

import os
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Final, override

from cmk.flags.config import CONFIG_FILENAME as EXPERIMENTAL_FLAGS_CONFIG_FILENAME
from cmk.flags.config import flag_names, FlagConfig, read, STAGED_CONFIG_FILENAME, write
from cmk.flags.gui.descriptions import ExperimentalFeature, Feature, UnfinishedFeature
from cmk.gui.i18n import _, _l
from cmk.gui.type_defs import GlobalSettings
from cmk.gui.watolib.config_domain_name import (
    ABCConfigDomain,
    ActivationContext,
    ConfigDomainName,
    ConfigVariable,
    ConfigVariableGroup,
    FEATURE_FLAGS,
    RemoveIn310,
    SerializedSettings,
)
from cmk.rulesets.v1 import form_specs as fs
from cmk.rulesets.v1 import Help, Label, Title
from cmk.utils.paths import default_config_dir, omd_root
from cmk.web.utils.html import HTML
from cmk.web.utils.icons import IconNames

EXPERIMENTAL_FLAGS_CONFIG_ID: Final = FEATURE_FLAGS
EXPERIMENTAL_FLAGS_CONFIG_DIR: Final = default_config_dir
EXPERIMENTAL_FLAGS_STAGED_FILENAME: Final = STAGED_CONFIG_FILENAME


def is_development_site(environ: Mapping[str, str] = os.environ) -> bool:
    return environ.get("CMK_DEV", "").lower() == "true"


class ConfigDomainExperimentalFlags(ABCConfigDomain):
    """Persists the experimental flags as JSON, not as a Python-literal ``.mk`` file.

    ``feature_flags.json`` is read by ``cmk.flags.config.read`` from
    both the GUI and ``sitecustomize.py``, so it has to be valid JSON. The base class
    would write Python literals and read them back via ``exec``; we override
    ``save`` and ``load_full_config`` to use JSON instead.
    """

    # Distributed setups are not supported yet: nothing is synced to remote sites,
    # so they keep the default flags.
    needs_sync = False
    always_activate = True
    _flags_changed = False

    @classmethod
    @override
    def ident(cls) -> ConfigDomainName:
        return EXPERIMENTAL_FLAGS_CONFIG_ID

    @classmethod
    @override
    def previous_idents(cls) -> Sequence[RemoveIn310]:
        return (RemoveIn310("release_flags"),)

    @classmethod
    @override
    def hint(cls) -> HTML:
        return HTML.without_escaping(
            _(
                "Experimental features may change or be removed without notice. "
                "Changing one restarts the whole site during activate changes."
            )
        )

    @override
    def config_dir(self) -> Path:
        return EXPERIMENTAL_FLAGS_CONFIG_DIR

    @override
    def config_file(self, site_specific: bool) -> Path:
        return self.config_dir() / EXPERIMENTAL_FLAGS_STAGED_FILENAME

    def active_config_file(self) -> Path:
        return self.config_dir() / EXPERIMENTAL_FLAGS_CONFIG_FILENAME

    @override
    def load_full_config(
        self, site_specific: bool = False, custom_site_path: str | None = None
    ) -> GlobalSettings:
        # Without a staged file nothing has been changed since the last activation,
        # e.g. right after an update, so the active file is the current state.
        candidates = [self.config_file(site_specific), self.active_config_file()]
        if custom_site_path:
            candidates = [Path(custom_site_path) / f.relative_to(omd_root) for f in candidates]
        filename = next((f for f in candidates if f.exists()), None)
        if filename is None:
            return {}
        config = read(filename)
        # A flag that is off shows as default: off and not set are the same.
        return {name: True for name in flag_names() if getattr(config, name)}

    @override
    def save(
        self,
        settings: GlobalSettings,
        site_specific: bool = False,
        custom_site_path: str | None = None,
    ) -> None:
        filename = self.config_file(site_specific)
        if custom_site_path:
            filename = Path(custom_site_path) / os.path.relpath(filename, omd_root)
        filename.parent.mkdir(mode=0o770, exist_ok=True, parents=True)
        write(FlagConfig.parse(dict(settings)), filename)

    @override
    def save_site_globals(
        self, settings: GlobalSettings, custom_site_path: str | None = None
    ) -> None:
        pass

    @override
    def create_artifacts(self, settings: SerializedSettings | None = None) -> list[str]:
        # Move the final flags in place in the create artifacts stage, so consumers
        # can use them in the activate stage.
        staged = self.config_file(site_specific=False)
        self._flags_changed = False
        if staged.exists():
            before = read(self.active_config_file())
            staged.replace(self.active_config_file())
            self._flags_changed = read(self.active_config_file()) != before
        return []

    def drop_undeclared_flags(self) -> None:
        for config_file in (self.config_file(site_specific=False), self.active_config_file()):
            if config_file.exists():
                write(read(config_file), config_file)

    @override
    def activate(
        self, settings: SerializedSettings | None = None, *, ctx: ActivationContext
    ) -> list[str]:
        if not self._flags_changed:
            return []
        self._flags_changed = False
        return self._restart_site()

    def _restart_site(self) -> list[str]:
        completed_process = subprocess.run(
            ["omd", "restart"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            close_fds=True,
            encoding="utf-8",
            check=False,
        )
        return [completed_process.stdout] if completed_process.returncode else []

    @override
    def default_globals(self) -> GlobalSettings:
        return dict.fromkeys(flag_names(), False)


ConfigVariableGroupExperimentalFlags = ConfigVariableGroup(
    title=_l("Experimental features"),
    sort_index=200,
    icon=IconNames.experiment,
    description=_l(
        "Try out features that are not finished yet. They may change or be removed in a "
        "future version."
    ),
)


_HELP_WITH_DISCLAIMER: Final = Help(
    "%(description)s<br><br>This feature is experimental. It may change or be "
    "removed in a future version and must not be relied on for permanent "
    "configuration."
)


def _title_and_help(name: str, feature: Feature) -> tuple[Title, Help]:
    match feature:
        case UnfinishedFeature(description=description):
            # For developers only, so neither is localized.
            title = Title(name)  # astrein: disable=localization
            return title, _HELP_WITH_DISCLAIMER % {"description": description}
        case ExperimentalFeature(title=title, help=help_text):
            return title, _HELP_WITH_DISCLAIMER % {"description": help_text}


def _is_shown(feature: Feature, *, dev_site: bool) -> bool:
    match feature:
        case UnfinishedFeature():
            return dev_site
        case ExperimentalFeature():
            return True


def _make_flag_config_variable(name: str, feature: Feature, *, dev_site: bool) -> ConfigVariable:
    title, help_text = _title_and_help(name, feature)
    return ConfigVariable(
        group=ConfigVariableGroupExperimentalFlags,
        primary_domain=ConfigDomainExperimentalFlags,
        ident=name,
        form_spec=lambda context: fs.BooleanChoice(  # noqa: ARG005
            title=title,
            label=Label("Enabled"),
            help_text=help_text,
        ),
        in_global_settings=_is_shown(feature, dev_site=dev_site),
    )


def experimental_flag_config_variables(
    flag_features: Mapping[str, Feature], *, dev_site: bool
) -> list[ConfigVariable]:
    return [
        _make_flag_config_variable(name, feature, dev_site=dev_site)
        for name, feature in flag_features.items()
    ]
