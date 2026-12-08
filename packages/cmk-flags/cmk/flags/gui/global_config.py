#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""GUI integration for feature flags.

This module exposes the file-backed feature flags (defined in the ``cmk-flags``
package) in the global settings UI. Changed flags take effect once the changes
are activated.

The config variables are generated from
:data:`cmk.flags.descriptions.FLAG_DESCRIPTIONS`, so declaring and describing a
flag is enough to make it appear in the UI -- no per-flag boilerplate here.

Who sees a flag depends on the lifecycle stage of its feature: unfinished
features only on development sites (see :func:`is_development_site`), all
other stages every user.
"""

import os
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Final, override

from cmk.flags.config import CONFIG_FILENAME as FEATURE_FLAGS_CONFIG_FILENAME
from cmk.flags.config import (
    flag_names,
    FlagConfig,
    read,
    STAGED_CONFIG_FILENAME,
    stored_flag_names,
    write,
)
from cmk.flags.descriptions import (
    DeprecatedFeature,
    ExperimentalFeature,
    FallbackToPrevious,
    Feature,
    UnfinishedFeature,
)
from cmk.gui.i18n import _, _l
from cmk.gui.type_defs import GlobalSettings
from cmk.gui.watolib.config_domain_name import (
    ABCConfigDomain,
    ActivationContext,
    ConfigDomainName,
    ConfigVariable,
    ConfigVariableGroup,
    FEATURE_FLAGS,
    LastSentIn250,
    SerializedSettings,
)
from cmk.gui.watolib.hosts_and_folders import FolderTree
from cmk.gui.watolib.sample_config import SampleConfigGenerator
from cmk.rulesets.v1 import form_specs as fs
from cmk.rulesets.v1 import Help, Label, Title
from cmk.utils.paths import default_config_dir, omd_root
from cmk.web.utils.html import HTML
from cmk.web.utils.icons import IconNames

FEATURE_FLAGS_CONFIG_ID: Final = FEATURE_FLAGS
FEATURE_FLAGS_CONFIG_DIR: Final = default_config_dir
FEATURE_FLAGS_STAGED_FILENAME: Final = STAGED_CONFIG_FILENAME


def is_development_site(environ: Mapping[str, str] = os.environ) -> bool:
    return environ.get("CMK_DEV", "").lower() == "true"


class ConfigDomainFeatureFlags(ABCConfigDomain):
    """Persists the feature flags as JSON, not as a Python-literal ``.mk`` file.

    ``feature_flags.json`` is read by ``cmk.flags.config.read`` from
    both the GUI and ``sitecustomize.py``, so it has to be valid JSON. The base class
    would write Python literals and read them back via ``exec``; we override
    ``save`` and ``load_full_config`` to use JSON instead.
    """

    # Distributed setups are not supported yet: nothing is synced, each site keeps its
    # own flag files.
    needs_sync = False
    always_activate = True
    _flags_changed = False

    @classmethod
    @override
    def ident(cls) -> ConfigDomainName:
        return FEATURE_FLAGS_CONFIG_ID

    @classmethod
    @override
    def previous_idents(cls) -> Sequence[LastSentIn250]:
        return (LastSentIn250("release_flags"),)

    @classmethod
    @override
    def hint(cls) -> HTML:
        return HTML.without_escaping(
            _("Changing one of these options restarts the whole site during activate changes.")
        )

    @override
    def config_dir(self) -> Path:
        return FEATURE_FLAGS_CONFIG_DIR

    @override
    def config_file(self, site_specific: bool) -> Path:
        return self.config_dir() / FEATURE_FLAGS_STAGED_FILENAME

    def active_config_file(self) -> Path:
        return self.config_dir() / FEATURE_FLAGS_CONFIG_FILENAME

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

    def store_all_declared_flags(self) -> None:
        """Make the flag files of a new site hold exactly the declared flags, all off."""
        self.update_declared_flags({})

    def update_declared_flags(self, flag_features: Mapping[str, Feature]) -> None:
        """Make the flag files hold exactly the declared flags.

        Newly declared flags are added as off, undeclared ones are dropped. Readers
        don't rely on this, as a missing flag is off, but the next update does: it
        keeps a deprecated feature on only if the site doesn't store its flag yet.
        The staged file is only rewritten if it exists, as its existence means that
        there are pending changes.

        On update, the site keeps its deprecated features: the flag of a newly
        deprecated feature in ``flag_features`` is stored as on (see
        :func:`_keep_deprecated_features`).
        """
        paths = [self.active_config_file()]
        if (staged := self.config_file(site_specific=False)).exists():
            paths.append(staged)
        for path in paths:
            write(
                _keep_deprecated_features(stored_flag_names(path), read(path), flag_features), path
            )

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


def _keep_deprecated_features(
    stored: frozenset[str], config: FlagConfig, flag_features: Mapping[str, Feature]
) -> FlagConfig:
    """``config``, with the flags of deprecated features switched on that aren't ``stored`` yet.

    A deprecated feature gets a new flag, so a site that stores it already has
    made its choice. A site that doesn't store it yet had the feature until now.
    """
    return replace(
        config,
        **{
            name: True
            for name, feature in flag_features.items()
            if isinstance(feature, DeprecatedFeature) and name not in stored
        },
    )


class ConfigGeneratorFeatureFlags(SampleConfigGenerator):
    """Stores the declared flags with their defaults in a new site.

    So a new site stores the flags of deprecated features as off, and the next
    update doesn't take it for a site that had them (see
    :meth:`ConfigDomainFeatureFlags.update_declared_flags`).
    """

    @classmethod
    @override
    def ident(cls) -> str:
        return "feature_flags"

    @classmethod
    @override
    def sort_index(cls) -> int:
        return 80

    @override
    def generate(self, tree: FolderTree) -> None:
        ConfigDomainFeatureFlags().store_all_declared_flags()


ConfigVariableGroupFeatureFlags = ConfigVariableGroup(
    title=_l("Feature switches"),
    sort_index=200,
    icon=IconNames.experiment,
    description=_l(
        "Try out new features before they become the default, go back to the previous "
        "behavior of a feature that recently became the default, or keep a deprecated "
        "feature for now. "
        "Each option will be removed in a future version."
    ),
)


_HELP_WITH_DISCLAIMER: Final = Help(
    "%(description)s<br><br>This feature is experimental. It may change or be "
    "removed in a future version and must not be relied on for permanent "
    "configuration."
)


_HELP_FOR_DEPRECATED: Final = Help(
    "%(description)s<br><br>This feature is deprecated and will be removed in a future version."
)
_HELP_FOR_FALLBACK: Final = Help(
    "%(description)s<br><br>Switch this on to go back to the previous behavior. "
    "This option will be removed in a future version."
)


def _title_and_help(name: str, feature: Feature) -> tuple[Title, Help]:
    match feature:
        case UnfinishedFeature(description=description):
            # For developers only, so neither is localized.
            title = Title(name)  # astrein: disable=localization
            return title, _HELP_WITH_DISCLAIMER % {"description": description}
        case ExperimentalFeature(title=title, help=help_text):
            return title, _HELP_WITH_DISCLAIMER % {"description": help_text}
        case FallbackToPrevious(title=title, help=help_text):
            return title, _HELP_FOR_FALLBACK % {"description": help_text}
        case DeprecatedFeature(title=title, help=help_text):
            return title, _HELP_FOR_DEPRECATED % {"description": help_text}


def _is_shown(feature: Feature, *, dev_site: bool) -> bool:
    match feature:
        case UnfinishedFeature():
            return dev_site
        case ExperimentalFeature() | FallbackToPrevious() | DeprecatedFeature():
            return True


def _make_flag_config_variable(name: str, feature: Feature, *, dev_site: bool) -> ConfigVariable:
    title, help_text = _title_and_help(name, feature)
    return ConfigVariable(
        group=ConfigVariableGroupFeatureFlags,
        primary_domain=ConfigDomainFeatureFlags,
        ident=name,
        form_spec=lambda context: fs.BooleanChoice(  # noqa: ARG005
            title=title,
            label=Label("Enabled"),
            help_text=help_text,
        ),
        in_global_settings=_is_shown(feature, dev_site=dev_site),
    )


def feature_flag_config_variables(
    flag_features: Mapping[str, Feature], *, dev_site: bool
) -> list[ConfigVariable]:
    return [
        _make_flag_config_variable(name, feature, dev_site=dev_site)
        for name, feature in flag_features.items()
    ]
