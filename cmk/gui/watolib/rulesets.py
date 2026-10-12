#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# mypy: disable-error-code="explicit-any"
# mypy: disable-error-code="type-arg"


import dataclasses
import itertools
import os
import pprint
import re
from collections.abc import (
    Callable,
    Container,
    Generator,
    Iterable,
    Iterator,
    Mapping,
    Sequence,
)
from enum import auto, Enum
from pathlib import Path
from typing import Any, assert_never, cast, Final, Literal, override, TypedDict

from cmk import trace
from cmk.automations.results import AnalyseServiceResult
from cmk.ccc import store
from cmk.ccc.exceptions import MKGeneralException
from cmk.ccc.hostaddress import HostAddress, HostName
from cmk.ccc.regex import escape_regex_chars
from cmk.ccc.version import Edition, edition
from cmk.checkengine.plugins import CheckPluginName
from cmk.gui import hooks
from cmk.gui.config import active_config, Config
from cmk.gui.exceptions import MKAuthException, MKUserError
from cmk.gui.form_specs import DEFAULT_VALUE, get_visitor, RawDiskData, VisitorOptions
from cmk.gui.form_specs.generators.config_host_name import create_config_host_name
from cmk.gui.form_specs.unstable import (
    BinaryConditionChoices,
    CommentTextArea,
    ConditionChoices,
    not_empty,
)
from cmk.gui.form_specs.unstable.catalog import Catalog, Locked, Topic, TopicElement
from cmk.gui.form_specs.unstable.condition_choices import (
    Condition,
    ConditionGroup,
)
from cmk.gui.form_specs.unstable.time_specific import TimeSpecific
from cmk.gui.form_specs.unstable.validators import HostAddressList
from cmk.gui.hooks import request_memoize
from cmk.gui.htmllib.html import html
from cmk.gui.http import request
from cmk.gui.i18n import _, _l
from cmk.gui.log import logger
from cmk.gui.logged_in import user
from cmk.gui.oauth2_connections.watolib.store import load_oauth2_connections
from cmk.gui.utils.misc import gen_id
from cmk.gui.valuespec import DropdownChoiceEntries
from cmk.gui.watolib.check_mk_automations import (
    analyze_host_rule_effectiveness,
    analyze_host_rulesets,
    analyze_host_rulesets_ineffective_rules,
    analyze_service_rule_matches,
    get_check_information_cached,
)
from cmk.gui.watolib.config_domain_name import CORE
from cmk.gui.watolib.configuration_bundle_store import is_locked_by_config_bundle
from cmk.gui.watolib.pending_changes import (
    Change,
    ChangeScope,
    PendingChanges,
)
from cmk.gui.watolib.predefined_conditions import PredefinedConditionStore
from cmk.ruleset_matcher import matcher as ruleset_matcher
from cmk.ruleset_matcher.conditions import (
    allow_host_label_conditions,
    allow_service_id_conditions,
    allow_service_label_conditions,
    HostOrServiceConditionRegex,
    HostOrServiceConditions,
    HostOrServiceConditionsSimple,
    ServiceID,
    ServiceIDCondition,
    ServiceIDConditions,
    ServiceIDConditionsSimple,
)
from cmk.ruleset_matcher.definition import RuleGroup
from cmk.ruleset_matcher.labels import LabelGroups, Labels
from cmk.ruleset_matcher.matcher import (
    RuleConditionsSpec,
    RuleOptionsSpec,
    RulesetName,
    RuleSpec,
    TagCondition,
    TagConditionNE,
)
from cmk.ruleset_matcher.tags import AuxTag, TagGroup, TagGroupID, TagID
from cmk.rulesets.internal.form_specs import (
    Autocompleter,
    AutocompleterData,
    AutocompleterParams,
    FetchMethod,
)
from cmk.rulesets.internal.form_specs import (
    ListOfStrings as ListOfStringsAPI,
)
from cmk.rulesets.internal.form_specs import (
    SingleChoiceElementExtended as SingleChoiceElementExtendedAPI,
)
from cmk.rulesets.internal.form_specs import (
    SingleChoiceExtended as SingleChoiceExtendedAPI,
)
from cmk.rulesets.v1 import Help, Label, Message, Title
from cmk.rulesets.v1.form_specs import BooleanChoice as BooleanChoiceAPI
from cmk.rulesets.v1.form_specs import CascadingSingleChoice as CascadingSingleChoiceAPI
from cmk.rulesets.v1.form_specs import (
    CascadingSingleChoiceElement as CascadingSingleChoiceElementAPI,
)
from cmk.rulesets.v1.form_specs import DefaultValue as DefaultValueAPI
from cmk.rulesets.v1.form_specs import DictElement as DictElementAPI
from cmk.rulesets.v1.form_specs import Dictionary as DictionaryAPI
from cmk.rulesets.v1.form_specs import FieldSize as FieldSizeAPI
from cmk.rulesets.v1.form_specs import FixedValue as FixedValueAPI
from cmk.rulesets.v1.form_specs import (
    FormSpec,
    InvalidElementMode,
    InvalidElementValidator,
    MatchingScope,
)
from cmk.rulesets.v1.form_specs import List as ListAPI
from cmk.rulesets.v1.form_specs import MultipleChoice as MultipleChoiceAPI
from cmk.rulesets.v1.form_specs import MultipleChoiceElement as MultipleChoiceElementAPI
from cmk.rulesets.v1.form_specs import RegularExpression as RegularExpressionAPI
from cmk.rulesets.v1.form_specs import String as StringAPI
from cmk.server_side_calls_backend.config_processing import (
    GlobalProxiesWithLookup,
    OAuth2Connection,
    process_configuration_to_parameters,
)
from cmk.utils import paths
from cmk.utils.automation_config import LocalAutomationConfig, RemoteAutomationConfig
from cmk.utils.global_ident_type import GlobalIdent
from cmk.utils.object_diff import make_diff, make_diff_text
from cmk.utils.servicename import ServiceName
from cmk.utils.timeperiod import TIMESPECIFIC_DEFAULT_KEY, TIMESPECIFIC_VALUES_KEY
from cmk.web.utils.html import HTML
from cmk.web.utils.urls import makeuri_contextless

from .check_mk_automations import get_services_labels, update_merged_password_file
from .hosts_and_folders import (
    Folder,
    FolderTree,
    Host,
    make_folder_tree,
)
from .objref import ObjectRef, ObjectRefType
from .rulespecs import (
    FormSpecNotImplementedError,
    MatchType,
    Rulespec,
    rulespec_group_registry,
    rulespec_registry,
    RulespecAllowList,
    TimeperiodValuespec,
)
from .simple_config_file import WatoConfigFile
from .timeperiods import TimeperiodUsage
from .utils import ALL_HOSTS, ALL_SERVICES, NEGATE, wato_root_dir

tracer = trace.get_tracer()

FolderPath = str
SearchOptions = dict[str, Any]
RuleValue = Any


# This macro is needed to make the to_config() methods be able to use native pprint/repr for the
# ruleset data structures. Have a look at to_config() for further information.
_FOLDER_PATH_MACRO = "%#%FOLDER_PATH%#%"


class InvalidRuleException(MKGeneralException):
    pass


@dataclasses.dataclass()
class RuleOptions:
    disabled: bool | None
    description: str
    comment: str
    docu_url: str
    predefined_condition_id: str | None = None

    @classmethod
    def from_config(
        cls,
        rule_options_config: RuleOptionsSpec,
    ) -> RuleOptions:
        return cls(
            disabled=rule_options_config.get("disabled", None),
            description=rule_options_config.get("description", ""),
            comment=rule_options_config.get("comment", ""),
            docu_url=rule_options_config.get("docu_url", ""),
            predefined_condition_id=rule_options_config.get("predefined_condition_id"),
        )

    def to_config(self) -> RuleOptionsSpec:
        rule_options_config: RuleOptionsSpec = {}
        if self.disabled is not None:
            rule_options_config["disabled"] = self.disabled
        if self.description:
            rule_options_config["description"] = self.description
        if self.comment:
            rule_options_config["comment"] = self.comment
        if self.docu_url:
            rule_options_config["docu_url"] = self.docu_url
        if self.predefined_condition_id:
            rule_options_config["predefined_condition_id"] = self.predefined_condition_id
        return rule_options_config


class UseHostFolder(Enum):
    NONE = auto()
    MACRO = auto()
    # cmk.gui uses folders like this:
    # subfolder/subsubfolder/...
    # cf. Folder.folder, Folder.folder_choices etc.
    HOST_FOLDER_FOR_UI = auto()
    # cmk.base sets folders this way when loading the configuration:
    # /wato/subfolder/subsubfolder/...
    # cf. FOLDER_PATH in cmk.base.config
    HOST_FOLDER_FOR_BASE = auto()


class RuleConditions:
    def __init__(
        self,
        host_folder: str,
        host_tags: Mapping[TagGroupID, TagCondition] | None = None,
        host_label_groups: LabelGroups | None = None,
        host_name: HostOrServiceConditions | None = None,
        service_description: HostOrServiceConditions | None = None,
        service_id: ServiceIDConditions | None = None,
        service_label_groups: LabelGroups | None = None,
    ) -> None:
        self.host_folder: Final = host_folder
        self.host_tags: Final[Mapping[TagGroupID, TagCondition]] = host_tags or {}
        self.host_label_groups: Final = host_label_groups or []
        self.host_name: Final = host_name
        self.service_description: Final = service_description
        self.service_id: Final = service_id
        self.service_label_groups: Final = service_label_groups or []

    @classmethod
    def from_config(cls, host_folder: str, conditions: Mapping[str, Any]) -> RuleConditions:
        return cls(
            host_folder=conditions.get("host_folder", host_folder),
            host_tags=conditions.get("host_tags", {}),
            host_label_groups=conditions.get("host_label_groups", []),
            host_name=conditions.get("host_name"),
            service_description=conditions.get("service_description"),
            service_id=conditions.get("service_id"),
            service_label_groups=conditions.get("service_label_groups", []),
        )

    def to_config(self, use_host_folder: UseHostFolder) -> RuleConditionsSpec:
        """Create serializable data structure for the conditions

        In the Setup folder hierarchy each folder may have a rules.mk which
        contains the rules of that folder.

        It is an important feature that there is no path stored in the .mk
        files of the folders. This makes the user able to move the folders around
        without the need to update the files.

        However, Checkmk still needs the information which rule has been loaded
        from which folder. To make this possible we add the _FOLDER_PATH_MACRO here
        and replace it with the FOLDER_PATH reference before writing the rules.mk to
        disk.

        Checkmk can then resolve the FOLDER_PATH while loading the configuration file.
        Have a look at _load_folder_rulesets() for an example.
        """
        cfg: RuleConditionsSpec = {}

        if self.host_tags:
            cfg["host_tags"] = self.host_tags

        if self.host_label_groups:
            cfg["host_label_groups"] = self.host_label_groups

        if self.host_name is not None:
            cfg["host_name"] = self.host_name

        if self.service_description is not None:
            cfg["service_description"] = self.service_description

        if self.service_id is not None:
            cfg["service_id"] = self.service_id

        if self.service_label_groups:
            cfg["service_label_groups"] = self.service_label_groups

        match use_host_folder:
            case UseHostFolder.NONE:
                pass
            case UseHostFolder.MACRO:
                cfg["host_folder"] = _FOLDER_PATH_MACRO
            case UseHostFolder.HOST_FOLDER_FOR_UI:
                cfg["host_folder"] = self.host_folder
            case UseHostFolder.HOST_FOLDER_FOR_BASE:
                cfg["host_folder"] = str(Path("/wato") / self.host_folder)
            case _:
                assert_never(use_host_folder)

        return cfg

    def names_a_service_id(self) -> bool:
        """Whether the identity condition names an identity at all

        An empty list names none, however it is spelled, and is no condition at all:
        the matcher drops such a condition rather than matching nothing with it.
        """
        if self.service_id is None:
            return False
        _negate, service_ids = ruleset_matcher.parse_negated_service_id_conditions(self.service_id)
        return bool(service_ids)

    def has_only_explicit_service_conditions(self) -> bool:
        if self.service_description is None:
            return False

        service_name_conditions = (
            self.service_description.get("$nor", [])
            if isinstance(self.service_description, dict)
            else self.service_description
        )

        return bool(service_name_conditions) and all(
            not isinstance(i, dict) or i["$regex"].endswith("$") for i in service_name_conditions
        )

    # Compatibility code for pre 1.6 Setup code
    @property
    def tag_list(self) -> Container[TagID | None]:
        tag_list = []
        for tag_spec in self.host_tags.values():
            is_not = isinstance(tag_spec, dict) and "$ne" in tag_spec
            if isinstance(tag_spec, dict) and is_not:
                tag_id = cast(TagConditionNE, tag_spec)["$ne"]
            else:
                tag_id = cast(TagID | None, tag_spec)

            tag_list.append(TagID("!%s" % tag_id) if is_not else tag_id)
        return tag_list

    def tag_conditions_to_tags_list(self) -> set[TagID]:
        tags: set[TagID] = set()
        for condition in self.host_tags.values():
            match condition:
                case {"$or": list() as or_list}:
                    tags.update({tag_id for tag_id in or_list if tag_id is not None})
                case {"$nor": list() as nor_list}:
                    tags.update(
                        {TagID("!%s" % tag_id) for tag_id in nor_list if tag_id is not None}
                    )
                case {"$ne": str() as tag_id}:
                    tags.add(TagID("!%s" % tag_id))
                case str():
                    tags.add(condition)
                case _:
                    raise MKGeneralException("Invalid tag condition: %s" % condition)

        return tags

    # Compatibility code for pre 1.6 Setup code
    @property
    def host_list(self) -> tuple[list[str], bool] | None:
        return self._condition_list(self.host_name, is_service=False)

    # Compatibility code for pre 1.6 Setup code
    @property
    def item_list(self) -> tuple[list[str], bool] | None:
        return self._condition_list(self.service_description, is_service=True)

    def _condition_list(
        self, object_list: HostOrServiceConditions | None, is_service: bool
    ) -> tuple[list[str], bool] | None:
        if object_list is None:
            return None

        negate, object_list = ruleset_matcher.parse_negated_condition_list(object_list)

        pattern_list = []
        for entry in object_list:
            if isinstance(entry, dict):
                if "$regex" not in entry:
                    raise NotImplementedError

                if is_service:
                    pattern_list.append("%s" % entry["$regex"])
                else:
                    pattern_list.append("~%s" % entry["$regex"])
            else:
                pattern_list.append(entry)

        return pattern_list, negate

    def clone(self) -> RuleConditions:
        return RuleConditions(
            host_folder=self.host_folder,
            host_tags={**self.host_tags},
            host_label_groups=self.host_label_groups,
            host_name=(
                self.host_name.copy()
                if isinstance(
                    self.host_name,
                    dict,
                )
                else [*self.host_name]
                if self.host_name is not None
                else None
            ),
            service_description=(
                self.service_description.copy()
                if isinstance(
                    self.service_description,
                    dict,
                )
                else [*self.service_description]
                if self.service_description is not None
                else None
            ),
            service_id=(
                self.service_id.copy()
                if isinstance(
                    self.service_id,
                    dict,
                )
                else [*self.service_id]
                if self.service_id is not None
                else None
            ),
            service_label_groups=self.service_label_groups,
        )

    def __bool__(self) -> bool:
        return bool(self.to_config(UseHostFolder.HOST_FOLDER_FOR_UI))

    @override
    def __eq__(self, other: object) -> bool:
        return isinstance(other, RuleConditions) and self.to_config(
            UseHostFolder.HOST_FOLDER_FOR_UI
        ) == other.to_config(UseHostFolder.HOST_FOLDER_FOR_UI)


class RulesetCollection:
    """A collection of rulesets."""

    def __init__(self, rulesets: Mapping[RulesetName, Ruleset]) -> None:
        super().__init__()
        # A dictionary containing all ruleset objects of the collection.
        # The name of the ruleset is used as key in the dict.
        self._rulesets = dict(rulesets)
        self._unknown_rulesets: dict[str, dict[str, Sequence[RuleSpec[object]]]] = {}

    @staticmethod
    def _initialize_rulesets(
        only_varname: RulesetName | None = None,
    ) -> Mapping[RulesetName, Ruleset]:
        varnames = [only_varname] if only_varname else rulespec_registry.keys()
        return {varname: Ruleset(varname) for varname in varnames}

    def _load_folder_rulesets(
        self, folder: Folder, only_varname: RulesetName | None = None
    ) -> None:
        if not folder.rules_file_path().exists():
            return  # Do not initialize rulesets when no rule at all exists

        self.replace_folder_config(
            folder,
            RuleConfigFile(folder).load_for_reading(),
            only_varname,
        )

    @staticmethod
    def _context_helpers(folder: Folder) -> Mapping[str, object]:
        return {
            "ALL_HOSTS": ALL_HOSTS,
            "ALL_SERVICES": ALL_SERVICES,
            "NEGATE": NEGATE,
            "FOLDER_PATH": folder.path(),
        }

    # Remove this in 3.1
    @staticmethod
    def _prepare_empty_rulesets() -> Mapping[str, Sequence[object] | Mapping[str, object]]:
        """Prepare empty rulesets so that rules.mk has something to append to

        We need to initialize all variables here, even when only loading with only_varname.

        UPDATE: The above was true for Checkmk < 3.0. Since 3.0, all rulesets are written
        in a self-bootstrapping manner, such that we can remove this function in 3.1
        """
        default: Callable[[], Sequence[object] | Mapping[str, object]] = dict
        return dict(
            ((name.split(":")[0], default()) if ":" in name else (name, []))
            for name in rulespec_registry
        )

    def get_ruleset_configs_from_file(
        self,
        folder: Folder,
        loaded_file_config: Mapping[str, Any],
        only_varname: RulesetName | None = None,
    ) -> Iterable[tuple[RulesetName, list[RuleSpec[object]]]]:
        if only_varname:
            variable_names_to_load: list[RulesetName] = [only_varname]
        else:

            def varnames_from_item(name: str, value: object) -> Sequence[str]:
                if isinstance(value, dict):
                    return [f"{name}:{key}" for key in value]
                if isinstance(value, list):
                    return [name]
                return []

            helpers = RulesetCollection._context_helpers(folder)
            variable_names_to_load = [
                name
                for config_varname, value in loaded_file_config.items()
                for name in varnames_from_item(config_varname, value)
                if name not in helpers
            ]

        for varname in variable_names_to_load:
            if ":" in varname:
                config_varname, subkey = varname.split(":", 1)
                rulegroup_config = loaded_file_config.get(config_varname, {})
                if subkey not in rulegroup_config:
                    continue  # Nothing configured: nothing left to do

                yield varname, rulegroup_config[subkey]
            else:
                yield varname, loaded_file_config.get(varname, [])

    def replace_folder_ruleset_config(
        self, folder: Folder, ruleset_config: Sequence[RuleSpec[object]], varname: RulesetName
    ) -> None:
        if varname in self._rulesets:
            self._rulesets[varname].replace_folder_config(folder, ruleset_config)
        else:
            self._unknown_rulesets.setdefault(folder.path(), {})[varname] = ruleset_config

    def replace_folder_config(
        # The Any below should most likely be RuleSpec[object] but I am not sure.
        self,
        folder: Folder,
        loaded_file_config: Mapping[str, Any],
        only_varname: RulesetName | None = None,
    ) -> None:
        for varname, ruleset_config in self.get_ruleset_configs_from_file(
            folder, loaded_file_config, only_varname
        ):
            if not ruleset_config:
                continue  # Nothing configured: nothing left to do

            self.replace_folder_ruleset_config(folder, ruleset_config, varname)

    @staticmethod
    def _save_folder(
        folder: Folder,
        rulesets: Mapping[RulesetName, Ruleset],
        unknown_rulesets: Mapping[str, Mapping[str, Sequence[RuleSpec[object]]]],
        *,
        pprint_value: bool,
    ) -> bool:
        RuleConfigFile(folder).save_rulesets_and_unknown_rulesets(
            rulesets, unknown_rulesets, pprint_value=pprint_value
        )

        # check if this contains a password. If so, the password file must be updated
        return any(
            process_configuration_to_parameters(
                rule.value,
                global_proxies_with_lookup=GlobalProxiesWithLookup(
                    global_proxies={},
                    password_lookup=lambda _name: None,
                ),
                oauth2_connections={
                    ident: OAuth2Connection(**entry)
                    for ident, entry in load_oauth2_connections().items()
                },
                usage_hint=f"ruleset: {name}",
                is_internal=True,
            ).found_secrets
            for name, rules in rulesets.items()
            if RuleGroup.is_active_checks_rule(name) or RuleGroup.is_special_agents_rule(name)
            for rule in rules.get_folder_rules(folder)
            if isinstance(rule.value, dict)  # this is true for all _FormSpec_ SSC rules.
        )

    def exists(self, name: RulesetName) -> bool:
        return name in self._rulesets

    def get(self, name: RulesetName) -> Ruleset:
        return self._rulesets[name]

    def set(self, name: RulesetName, ruleset: Ruleset) -> None:
        self._rulesets[name] = ruleset

    def delete(self, name: RulesetName) -> None:
        del self._rulesets[name]

    def delete_unknown_rule(self, folder_path: FolderPath, name: RulesetName, rule_id: str) -> None:
        self._unknown_rulesets[folder_path][name] = [
            rs for rs in self._unknown_rulesets[folder_path][name] if rs["id"] != rule_id
        ]

    def delete_unknown(self, folder_path: FolderPath, name: RulesetName) -> None:
        del self._unknown_rulesets[folder_path][name]

    def get_rulesets(self) -> Mapping[RulesetName, Ruleset]:
        return self._rulesets

    def rulesets_matching_search(
        self, search_options: SearchOptions, *, debug: bool
    ) -> Mapping[RulesetName, Ruleset]:
        """The rulesets that match the search, see `Ruleset.matches_search_with_rules`

        The effectiveness of the rules, if the search asks for it, comes from one
        automation call for all rulesets the search considers.
        """
        candidates = [
            ruleset
            for ruleset in self._rulesets.values()
            if ruleset.matches_ruleset_search_options(search_options)
        ]
        rule_effectiveness = (
            host_rule_effectiveness(candidates, debug=debug)
            if "rule_ineffective" in search_options
            else {}
        )
        return {
            ruleset.name: ruleset
            for ruleset in candidates
            if ruleset.matches_search_with_rules(
                search_options, debug=debug, rule_effectiveness=rule_effectiveness
            )
        }

    def get_unknown_rulesets(
        self,
    ) -> Mapping[FolderPath, Mapping[RulesetName, Sequence[RuleSpec[object]]]]:
        return self._unknown_rulesets


def _paths_with_rules_file(folder_paths: Sequence[str]) -> list[str]:
    """Filter folder paths (with trailing slash) to those that have a rules.mk file"""
    root_dir = str(wato_root_dir())
    return [path for path in folder_paths if os.path.exists(f"{root_dir}/{path}rules.mk")]


class AllRulesets(RulesetCollection):
    def __init__(self, rulesets: Mapping[RulesetName, Ruleset], tree: FolderTree) -> None:
        super().__init__(rulesets)
        self._tree = tree

    def _load_rulesets_recursively(self, folder: Folder) -> None:
        # Note: The sort order of the folders does not matter here
        #       self._load_folder_rulesets ultimately puts each folder into a dict
        #       and groups/sorts them later on with a different mechanism
        if (
            subfolder_paths := folder.tree.cache.recursive_subfolders_for_path(
                f"{folder.path()}/".lstrip("/")
            )
        ) is not None:
            for folder_path in _paths_with_rules_file(subfolder_paths):
                self._load_folder_rulesets(folder.tree.folder(folder_path.strip("/")))
            return

        for subfolder in folder.subfolders():
            self._load_rulesets_recursively(subfolder)

        self._load_folder_rulesets(folder)

    @staticmethod
    def load_all_rulesets(tree: FolderTree) -> AllRulesets:
        """Load all rules of all folders"""
        rulesets = RulesetCollection._initialize_rulesets()  # noqa: SLF001
        self = AllRulesets(rulesets, tree)
        self._load_rulesets_recursively(tree.root_folder())
        return self

    def save(self, *, pprint_value: bool, debug: bool) -> None:
        """Save all rulesets of all folders recursively"""
        if self._save_rulesets_recursively(self._tree.root_folder(), pprint_value=pprint_value):
            update_merged_password_file(debug=debug)

    def save_folder(self, folder: Folder, *, pprint_value: bool, debug: bool) -> None:
        if self._save_folder(
            folder, self._rulesets, self._unknown_rulesets, pprint_value=pprint_value
        ):
            update_merged_password_file(debug=debug)

    def _save_rulesets_recursively(self, folder: Folder, *, pprint_value: bool) -> bool:
        needs_password_file_updating = False
        for subfolder in folder.subfolders():
            needs_password_file_updating |= self._save_rulesets_recursively(
                subfolder, pprint_value=pprint_value
            )

        needs_password_file_updating |= self._save_folder(
            folder, self._rulesets, self._unknown_rulesets, pprint_value=pprint_value
        )
        return needs_password_file_updating


def visible_rulesets(rulesets: Mapping[RulesetName, Ruleset]) -> Mapping[RulesetName, Ruleset]:
    if edition(paths.omd_root) is not Edition.CLOUD:
        return rulesets

    allow_list = RulespecAllowList.from_config()
    return {
        name: ruleset
        for name, ruleset in rulesets.items()
        if allow_list.is_visible(ruleset.rulespec.name)
    }


def visible_ruleset(rulespec_name: str) -> bool:
    if edition(paths.omd_root) is not Edition.CLOUD:
        return True

    return RulespecAllowList.from_config().is_visible(rulespec_name)


class SingleRulesetRecursively(RulesetCollection):
    # Load single ruleset from all folders
    def _load_rulesets_recursively(self, folder: Folder, only_varname: RulesetName) -> None:
        # Copy/paste from AllRulesets

        # Note: The sort order of the folders does not matter here
        #       self._load_folder_rulesets ultimately puts each folder into a dict
        #       and groups/sorts them later on with a different mechanism
        if (
            subfolder_paths := folder.tree.cache.recursive_subfolders_for_path(
                f"{folder.path()}/".lstrip("/")
            )
        ) is not None:
            for folder_path in _paths_with_rules_file(subfolder_paths):
                self._load_folder_rulesets(folder.tree.folder(folder_path.strip("/")), only_varname)
            return

        for subfolder in folder.subfolders():
            self._load_rulesets_recursively(subfolder, only_varname)

        self._load_folder_rulesets(folder, only_varname)

    @staticmethod
    def load_single_ruleset_recursively(
        tree: FolderTree, name: RulesetName
    ) -> SingleRulesetRecursively:
        rulesets = RulesetCollection._initialize_rulesets(only_varname=name)  # noqa: SLF001
        self = SingleRulesetRecursively(rulesets)
        self._load_rulesets_recursively(tree.root_folder(), only_varname=name)
        return self


class FolderRulesets(RulesetCollection):
    def __init__(
        self,
        rulesets: Mapping[RulesetName, Ruleset],
        *,
        folder: Folder,
    ) -> None:
        super().__init__(rulesets)
        self._folder: Final = folder

    @staticmethod
    def load_folder_rulesets(folder: Folder) -> FolderRulesets:
        rulesets = RulesetCollection._initialize_rulesets()  # noqa: SLF001
        self = FolderRulesets(rulesets, folder=folder)
        self._load_folder_rulesets(folder)
        return self

    def save_folder(self, *, pprint_value: bool, debug: bool) -> None:
        if RulesetCollection._save_folder(  # noqa: SLF001
            self._folder, self._rulesets, self._unknown_rulesets, pprint_value=pprint_value
        ):
            update_merged_password_file(debug=debug)


class Ruleset:
    # These constants are used to give a name to positions within the ruleset.
    # mylist[-1] is the last element, mylist[0] is the first. See `move_to_folder`.
    TOP = 0
    BOTTOM = -1

    def __init__(
        self,
        name: RulesetName,
        rulespec: Rulespec | None = None,
    ) -> None:
        super().__init__()
        self.name: Final = name
        self.rulespec: Final = rulespec_registry[name] if rulespec is None else rulespec

        # Holds list of the rules. Using the folder paths as keys.
        self._rules: dict[FolderPath, list[Rule]] = {}
        self._rules_by_id: dict[str, Rule] = {}

        # Temporary needed during search result processing
        self.search_matching_rules: list[Rule] = []

    def clone(self) -> Ruleset:
        cloned = Ruleset(self.name, self.rulespec)
        for folder, _rule_index, rule in self.get_rules():
            cloned.append_rule(folder, rule)
        return cloned

    def object_ref(self) -> ObjectRef:
        return ObjectRef(ObjectRefType.Ruleset, self.name)

    def is_empty(self) -> bool:
        return self.num_rules() == 0

    def is_empty_in_folder(self, folder: Folder) -> bool:
        return not self.get_folder_rules(folder)

    def num_rules(self) -> int:
        return len(self._rules_by_id)

    def num_rules_in_folder(self, folder: Folder) -> int:
        return len(self.get_folder_rules(folder))

    def get_rules(self) -> list[tuple[Folder, int, Rule]]:
        rules = []
        for _folder_path, folder_rules in self._rules.items():
            for rule_index, rule in enumerate(folder_rules):
                rules.append((rule.folder, rule_index, rule))
        return sorted(
            rules, key=lambda x: (x[0].path().split("/"), len(rules) - x[1]), reverse=True
        )

    def get_folder_rules(self, folder: Folder) -> list[Rule]:
        try:
            return self._rules[folder.path()]
        except KeyError:
            return []

    def _num_bundle_locked_rules(self, folder: Folder) -> int:
        # the assertion is that all bundle-locked rules are at the top
        folder_rules = self.get_folder_rules(folder)
        for idx, rule in enumerate(folder_rules):
            if not is_locked_by_config_bundle(rule.locked_by):
                return idx
        # if we get here either there are no rules or all of them are bundle-locked
        return len(folder_rules)

    def get_index_for_move(self, folder: Folder, rule: Rule, target: int) -> int:
        num_locked_rules = self._num_bundle_locked_rules(folder)
        if is_locked_by_config_bundle(rule.locked_by):
            if rule in self.get_folder_rules(folder):
                return min(num_locked_rules - 1, target)

            return min(num_locked_rules, target)

        return max(num_locked_rules, target)

    def prepend_rule(self, folder: Folder, rule: Rule) -> None:
        rules = self._rules.setdefault(folder.path(), [])
        rules.insert(self.get_index_for_move(folder, rule, 0), rule)
        self._rules_by_id[rule.id] = rule
        self._on_change()

    def clone_rule(self, orig_rule: Rule, rule: Rule, *, pending_changes: PendingChanges) -> None:
        if rule.folder == orig_rule.folder:
            self.insert_rule_after(rule, orig_rule)
        else:
            self.append_rule(rule.folder, rule)

        pending_changes.add(
            Change(
                action_name="new-rule",
                text=_l(
                    'Cloned rule from rule %(rule_id)s in rule set "%(ruleset)s" in folder "%(folder)s"'
                )
                % {
                    "rule_id": orig_rule.id,
                    "ruleset": self.title(),
                    "folder": rule.folder.alias_path(),
                },
                object_ref=rule.object_ref(),
                diff_text=self.diff_rules(None, rule),
                domains=[CORE],
            ),
            ChangeScope.sites(rule.folder.all_site_ids()),
        )

    def move_to_folder(
        self,
        rule: Rule,
        folder: Folder,
        index: int = BOTTOM,
        *,
        pending_changes: PendingChanges,
    ) -> None:
        source_folder = rule.folder
        if source_folder == folder:
            # same folder, use the simpler audit log entry
            # BOTTOM is a sentinel (-1) that get_index_for_move doesn't handle, so resolve it here
            if index == Ruleset.BOTTOM:
                index = len(self._rules.get(folder.path(), [])) - 1
            self.move_rule_to(rule, index=index, pending_changes=pending_changes)
            return

        source_rules = self._rules[source_folder.path()]
        dest_rules = self._rules.setdefault(folder.path(), [])

        # The actual move
        source_rules.remove(rule)
        if index == Ruleset.BOTTOM:
            index = len(dest_rules)  # write correct index to audit log
            dest_rules.append(rule)
        else:
            index = self.get_index_for_move(folder, rule, index)
            dest_rules.insert(index, rule)
        rule.folder = folder

        affected_sites = set(source_folder.all_site_ids())
        affected_sites.update(folder.all_site_ids())

        pending_changes.add(
            Change(
                action_name="edit-rule",
                text=_l(
                    'Moved rule %(rule_id)s of rule set "%(ruleset)s" from folder "%(source_folder)s" to position #%(index)d in folder "%(target_folder)s"'
                )
                % {
                    "rule_id": rule.id,
                    "ruleset": self.title(),
                    "source_folder": source_folder.title(),
                    "index": index,
                    "target_folder": folder.title(),
                },
                object_ref=rule.object_ref(),
                domains=[CORE],
            ),
            ChangeScope.sites(list(affected_sites)),
        )
        self._on_change()

    def append_rule(self, folder: Folder, rule: Rule) -> int:
        rules = self._rules.setdefault(folder.path(), [])
        if is_locked_by_config_bundle(rule.locked_by):
            index = self._num_bundle_locked_rules(folder)
            rules.insert(index, rule)
        else:
            index = len(rules)
            rules.append(rule)
        self._rules_by_id[rule.id] = rule
        self._on_change()
        return index

    def add_new_rule_change(
        self, index: int, folder: Folder, rule: Rule, *, pending_changes: PendingChanges
    ) -> None:
        pending_changes.add(
            Change(
                action_name="new-rule",
                text=_(
                    'Created new rule #%(index)d in rule set "%(ruleset)s" in folder "%(folder)s"'
                )
                % {"index": index, "ruleset": self.title(), "folder": folder.alias_path()},
                object_ref=rule.object_ref(),
                diff_text=self.diff_rules(None, rule),
                domains=[CORE],
            ),
            ChangeScope.sites(folder.all_site_ids()),
        )

    def insert_rule_after(self, rule: Rule, after: Rule) -> None:
        rules = self._rules[rule.folder.path()]
        index = self.get_index_for_move(rule.folder, rule, rules.index(after) + 1)
        rules.insert(index, rule)
        self._rules_by_id[rule.id] = rule
        self._on_change()

    def replace_folder_config(
        self,
        folder: Folder,
        rules_config: Sequence[RuleSpec[object]],
    ) -> None:
        if not rules_config:
            return

        if folder.path() in self._rules:
            for rule in self._rules[folder.path()]:
                del self._rules_by_id[rule.id]

        # Resets the rules of this ruleset for this folder!
        self._rules[folder.path()] = []

        for rule_config in rules_config:
            rule = Rule.from_config(folder, self, rule_config)
            self._rules[folder.path()].append(rule)
            self._rules_by_id[rule.id] = rule

    def to_config(self, folder: Folder, pprint_value: bool) -> str:
        return self.format_raw_value(
            self.name,
            (r.to_config() for r in self._rules[folder.path()]),
            self.is_optional(),
            pprint_value=pprint_value,
        )

    @staticmethod
    def format_raw_value(
        name: str, rule_specs: Iterable[RuleSpec], is_optional: bool, pprint_value: bool
    ) -> str:
        """Format one ruleset as an exec-style .mk block.

        Each block emits its own parent-dict bootstrap, so files with several
        rulesets of the same family repeat the line. This is deliberate:
        `setdefault` makes repetition a no-op, and it keeps every block
        self-contained — loadable regardless of which file it lands in or
        what precedes it.
        """
        content = ""

        if ":" in name:
            dictname, subkey = name.split(":")
            varname = f"{dictname}[{subkey!r}]"

            content += f"\n{store.bootstrap_statement(dictname, '{}')}\n"
            content += f"\n{dictname}.setdefault({subkey!r}, [])\n"
        else:
            varname = name

            content += "\nglobals().setdefault(%r, [])\n" % (varname)

            if is_optional:
                content += f"\nif {varname} is None:\n    {varname} = []\n"

        content += "\n%s = [\n" % varname
        for rule_spec in rule_specs:
            # When using pprint we get a deterministic representation of the
            # data structures because it cares about sorting of the dict keys
            text = pprint.pformat(rule_spec) if pprint_value else repr(rule_spec)

            content += "%s,\n" % text
        content += "] + %s\n\n" % varname

        return content

    def matches_search_with_rules(
        self,
        search_options: SearchOptions,
        *,
        debug: bool,
        rule_effectiveness: Mapping[str, bool] | None = None,
    ) -> bool:
        """Whether the ruleset itself or any of its rules matches the search

        `rule_effectiveness`, if given, holds for every rule whether it is effective and
        saves the automation call per ruleset, see `host_rule_effectiveness`.
        """
        if not self.matches_ruleset_search_options(search_options):
            return False

        # The ruleset matched or did not decide to skip the whole ruleset.
        # The ruleset should be matched in case a rule matches.
        if not self.has_rule_search_options(search_options):
            return self.matches_fulltext_search(search_options)

        rules = self.get_rules()

        # Compute rule effectiveness for all rules in a rule set if needed
        # Interesting: This has always tried host matching. Whether or not a service ruleset
        # does not match any service has never been tested. Probably because this would be
        # too expensive.
        if rule_effectiveness is None:
            rule_effectiveness = (
                analyze_host_rule_effectiveness(
                    [r.to_single_base_ruleset() for _f, _i, r in rules], debug=debug
                ).results
                if rules and "rule_ineffective" in search_options
                else {}
            )

        # Store the matching rules for later result rendering
        self.search_matching_rules = []
        for _folder, _rule_index, rule in rules:
            if rule.matches_search(search_options, rule_effectiveness):
                self.search_matching_rules.append(rule)

        # Show all rulesets where at least one rule matched
        if self.search_matching_rules:
            return True

        # e.g. in case ineffective rules are searched and no fulltext
        # search is filled in: Then don't show empty rulesets.
        if not search_options.get("fulltext"):
            return False

        return self.matches_fulltext_search(search_options)

    def has_rule_search_options(self, search_options: SearchOptions) -> bool:
        return bool([k for k in search_options if k == "fulltext" or k.startswith("rule_")])

    def matches_fulltext_search(self, search_options: SearchOptions) -> bool:
        return _match_one_of_search_expression(
            search_options,
            "fulltext",
            [self.name, lambda: str(self.title()), lambda: str(self.help())],
        )

    def matches_ruleset_search_options(self, search_options: SearchOptions) -> bool:
        return (
            (
                "ruleset_deprecated" not in search_options
                or search_options["ruleset_deprecated"] == self.is_deprecated()
            )
            and (
                "ruleset_used" not in search_options
                or search_options["ruleset_used"] is not self.is_empty()
            )
            and (
                "ruleset_group" not in search_options or self._matches_group_search(search_options)
            )
            and _match_search_expression(search_options, "ruleset_name", self.name)
            and _match_search_expression(search_options, "ruleset_title", lambda: str(self.title()))
            and _match_search_expression(search_options, "ruleset_help", lambda: str(self.help()))
        )

    def _matches_group_search(self, search_options: SearchOptions) -> bool:
        # All rulesets are in a single group. Only the two rulesets "agent_ports" and
        # "agent_encryption" are in the RulespecGroupAgentCMKAgent but are also used
        # by the Agent Bakery. Users often try to find the ruleset in the wrong group.
        # For this reason we make the ruleset available in both groups.
        # Instead of making the ruleset specification more complicated for this special
        # case we hack it here into the ruleset search which is used to populate the
        # group pages.
        if search_options["ruleset_group"] == "agents" and self.rulespec.name in [
            "agent_ports",
            "agent_encryption",
        ]:
            return True

        return self.rulespec.group_name in rulespec_group_registry.get_matching_group_names(
            search_options["ruleset_group"]
        )

    def get_rule(self, folder: Folder, rule_index: int) -> Rule:
        return self._rules[folder.path()][rule_index]

    def get_rule_by_id(self, rule_id: str) -> Rule:
        return self._rules_by_id[rule_id]

    def diff_rules(self, old: Rule | None, new: Rule) -> str:
        """Diff two rules, masking secrets and serializing the rule value to a log-friendly format"""
        if old is None:
            return make_diff_text({}, new.to_log())
        return old.diff_to(new)

    def edit_rule(self, orig_rule: Rule, rule: Rule, *, pending_changes: PendingChanges) -> None:
        folder_rules = self._rules[orig_rule.folder.path()]
        index = folder_rules.index(orig_rule)

        folder_rules[index] = rule

        pending_changes.add(
            Change(
                action_name="edit-rule",
                text=_l(
                    'Changed properties of rule #%(index)d in rule set "%(ruleset)s" in folder "%(folder)s"'
                )
                % {"index": index, "ruleset": self.title(), "folder": rule.folder.alias_path()},
                object_ref=rule.object_ref(),
                diff_text=self.diff_rules(orig_rule, rule),
                domains=[CORE],
            ),
            ChangeScope.sites(rule.folder.all_site_ids()),
        )
        self._on_change()

    def delete_rule(
        self, rule: Rule, *, create_change: bool, pending_changes: PendingChanges
    ) -> None:
        folder_rules = self._rules[rule.folder.path()]
        index = folder_rules.index(rule)

        folder_rules.remove(rule)
        del self._rules_by_id[rule.id]

        if create_change:
            pending_changes.add(
                Change(
                    action_name="edit-rule",
                    text=_l(
                        'Deleted rule #%(index)d in rule set "%(ruleset)s" in folder "%(folder)s"'
                    )
                    % {"index": index, "ruleset": self.title(), "folder": rule.folder.alias_path()},
                    object_ref=rule.object_ref(),
                    domains=[CORE],
                ),
                ChangeScope.sites(rule.folder.all_site_ids()),
            )
        self._on_change()

    def move_rule_to(self, rule: Rule, *, index: int, pending_changes: PendingChanges) -> int:
        rules = self._rules[rule.folder.path()]
        old_index = rules.index(rule)
        index = self.get_index_for_move(rule.folder, rule, index)
        if old_index == index:
            return index

        rules.remove(rule)
        rules.insert(index, rule)
        pending_changes.add(
            Change(
                action_name="edit-ruleset",
                text=_l(
                    'Moved rule %(rule_id)s from position #%(old_index)d to #%(new_index)d in rule set "%(ruleset)s" in folder "%(folder)s"'
                )
                % {
                    "rule_id": rule.id,
                    "old_index": old_index,
                    "new_index": index,
                    "ruleset": self.title(),
                    "folder": rule.folder.alias_path(),
                },
                object_ref=self.object_ref(),
                domains=[CORE],
            ),
            ChangeScope.sites(rule.folder.all_site_ids()),
        )
        return index

    def help(self) -> None | str | HTML:
        try:
            return self.rulespec.help
        except NameError:
            # This prevents the Ruleset page (e.g. 'Service monitoring rules')
            # from crashing if the module cannot be loaded due to missing
            # imports. This can be the case with external packages such as MKPs
            # from the exchange.
            return None

    def title(self) -> str | None:
        return self.rulespec.title

    def item_type(self) -> Literal["service", "item"] | None:
        return self.rulespec.item_type

    def item_name(self) -> str | None:
        return self.rulespec.item_name

    def item_help(self) -> None | str | HTML:
        return self.rulespec.item_help

    def item_enum(self) -> DropdownChoiceEntries | None:
        return self.rulespec.item_enum

    def match_type(self) -> MatchType:
        return self.rulespec.match_type

    def is_deprecated(self) -> bool:
        return self.rulespec.is_deprecated

    def is_optional(self) -> bool:
        return self.rulespec.is_optional

    def _on_change(self) -> None:
        hooks.call("ruleset-changed", self.name)

    def to_base_ruleset(self) -> Sequence[RuleSpec]:
        """The rules in matching order, as cmk.base loads them"""
        return [
            rule.to_config(UseHostFolder.HOST_FOLDER_FOR_BASE)
            for _folder, _rule_index, rule in self.get_rules()
        ]

    def analyse_ruleset(
        self,
        hostname: HostName,
        svc_desc_or_item: str | None,
        svc_desc: str | None,
        service_labels: Labels,
        *,
        service_id: ServiceID | None = None,
        debug: bool,
    ) -> tuple[object, list[tuple[Folder, int, Rule]]]:
        """Match the ruleset against the host or service, see `analyse_matching_rules`

        A service that has an identity passes it, or rules naming identities are
        reported as not matching although the monitoring matches them.
        """
        if self.rulespec.is_for_services:
            matching_rule_ids: Container[str] = {
                rule_id
                for rule_id, matches in analyze_service_rule_matches(
                    hostname,
                    (svc_desc if self.rulespec.item_type == "service" else svc_desc_or_item) or "",
                    service_labels,
                    [r.to_single_base_ruleset() for _f, _i, r in self.get_rules()],
                    service_id=service_id,
                    debug=debug,
                ).results.items()
                if matches
            }
        else:
            matching_rule_ids = matching_host_rules(hostname, [self], debug=debug)[self.name]
        return self.analyse_matching_rules(matching_rule_ids)

    def analyse_matching_rules(
        self, matching_rule_ids: Container[str]
    ) -> tuple[object, list[tuple[Folder, int, Rule]]]:
        """Returns the outcoming value or None and the effective rules

        The effective rules are the matching rules that contribute to the value, as
        triples of rule folder, rule index within that folder and rule.
        """
        resultlist = []
        resultdict: dict[str, Any] = {}
        effectiverules = []

        for folder, rule_index, rule in self.get_rules():
            if rule.is_disabled():
                continue

            if rule.id not in matching_rule_ids:
                continue

            if self.match_type() == "all":
                resultlist.append(rule.value)
                effectiverules.append((folder, rule_index, rule))

            elif self.match_type() == "list":
                assert isinstance(rule.value, list)
                resultlist += rule.value
                effectiverules.append((folder, rule_index, rule))

            elif self.match_type() == "dict":
                # It may happen that a ruleset started with non-dict values. For example
                # a ruleset that has only has a WARN and CRIT threshold in a two element
                # tuple.
                # When we then have to extend the ruleset to hold dict values and change
                # the match type to dict, we normally do this by adding a top-level
                # Transform() valuespec which encapsulates the Dictionary() valuespec.
                # The logic for migrating the parameters is implemented in the forth()
                # method of the transform.
                # Users which already have saved rules using the previous valuespec now
                # have tuples in their ruleset and reach this code with other data
                # structures than dictionaries.
                # We currently have no 100% safe way of automatically fixing this on the
                # fly. The best we can do is print a meaningful error message to the user.
                # Would be better to do these transforms once during site update. The
                # cmk-update-config command would be a good place to do this.
                if not isinstance(rule.value, dict):
                    raise MKGeneralException(
                        _(
                            'Failed to process rule #%(rule_index)d of rule set "%(ruleset)s" '
                            'in folder "%(folder)s". The value of a rule is '
                            "incompatible with the current rule specification. "
                            "You can try to fix this by opening the rule for "
                            "editing and saving the rule again without "
                            "modification."
                        )
                        % {
                            "rule_index": rule_index,
                            "ruleset": self.title(),
                            "folder": folder.title(),
                        }
                    )

                new_result = rule.value.copy()
                new_result.update(resultdict)
                resultdict = new_result
                effectiverules.append((folder, rule_index, rule))

            else:
                return rule.value, [(folder, rule_index, rule)]

        if self.match_type() in ("list", "all"):
            return resultlist, effectiverules

        if self.match_type() == "dict":
            return resultdict, effectiverules

        return None, []  # No match

    @property
    def rules(self) -> dict[FolderPath, list[Rule]]:
        return self._rules


class Rule:
    @classmethod
    def from_ruleset(cls, folder: Folder, ruleset: Ruleset, value: object) -> Rule:
        return Rule(
            gen_id(),
            folder,
            ruleset,
            RuleConditions(folder.path()),
            RuleOptions(
                disabled=False,
                description="",
                comment="",
                docu_url="",
                predefined_condition_id=None,
            ),
            value,
        )

    def __init__(
        self,
        id_: str,
        folder: Folder,
        ruleset: Ruleset,
        conditions: RuleConditions,
        options: RuleOptions,
        value: RuleValue,
        locked_by: GlobalIdent | None = None,
    ) -> None:
        self.ruleset: Ruleset = ruleset
        self.folder: Folder = folder
        self.conditions: RuleConditions = conditions
        self.id: str = id_
        self.rule_options: RuleOptions = options
        self.value: RuleValue = value
        self.locked_by = locked_by
        self._single_base_ruleset_representation: Sequence[RuleSpec] | None = None

    def clone(self, preserve_id: bool = False) -> Rule:
        return Rule(
            self.id if preserve_id else gen_id(),
            self.folder,
            self.ruleset,
            self.conditions.clone(),
            dataclasses.replace(self.rule_options),
            self.value,
            self.locked_by if preserve_id else None,
        )

    @classmethod
    def from_config(
        cls,
        folder: Folder,
        ruleset: Ruleset,
        rule_config: Any,
    ) -> Rule:
        try:
            if isinstance(rule_config, dict):
                return cls._parse_dict_rule(
                    folder,
                    ruleset,
                    rule_config,
                )
            raise NotImplementedError
        except Exception:
            logger.exception("error parsing rule")
            raise InvalidRuleException(
                _("Invalid rule <tt>%(rule_config)s</tt>") % {"rule_config": rule_config}
            )

    @classmethod
    def _parse_dict_rule(
        cls,
        folder: Folder,
        ruleset: Ruleset,
        rule_config: dict[Any, Any],
    ) -> Rule:
        # cmk-update-config uses this to load rules from the config file for rewriting them To make
        # this possible, we need to accept missing "id" fields here. During runtime this is not
        # needed anymore, since cmk-update-config has updated all rules from the user configuration.
        id_ = rule_config["id"] if "id" in rule_config else gen_id()
        assert isinstance(id_, str)

        rule_options = rule_config.get("options", {})
        assert all(isinstance(k, str) for k in rule_options)

        conditions = rule_config["condition"].copy()

        # Is known because of the folder associated with this object. Remove the
        # rendundant information here. It will be added dynamically in to_config()
        # for writing it back
        conditions.pop("host_folder", None)

        return cls(
            id_,
            folder,
            ruleset,
            RuleConditions.from_config(folder.path(), conditions),
            RuleOptions.from_config(rule_options),
            rule_config["value"],
            rule_config.get("locked_by"),
        )

    def value_masked(self) -> RuleValue:
        """Return a copy of the value with all secrets masked"""
        try:
            return get_visitor(
                self.ruleset.rulespec.form_spec,
                VisitorOptions(migrate_values=True, mask_values=True),
            ).to_disk(RawDiskData(self.value))
        except FormSpecNotImplementedError:
            pass

        return self.ruleset.rulespec.valuespec.mask(self.value)

    def diff_to(self, other: Rule) -> str:
        """Diff to another rule, masking secrets"""
        # We cannot mask passwords after diffing because the diff result has no type information.
        # When masking before diffing, however, we won't detect changed passwords, so we have to add
        # that extra info.
        # If masking changes the diff, secrets must have changed.
        if make_diff(self.value, other.value) != make_diff(
            self.value_masked(), other.value_masked()
        ):
            report = _("Redacted secrets changed.")
            if diff := make_diff(self.to_log(), other.to_log()):
                report = diff + "\n" + report
            return report

        return make_diff_text(self.to_log(), other.to_log())

    def to_config(
        self,
        use_host_folder: UseHostFolder = UseHostFolder.MACRO,
    ) -> RuleSpec:
        # Special case: The main folder must not have a host_folder condition, because
        # these rules should also affect non Setup hosts.
        return self._to_config(
            use_host_folder=UseHostFolder.NONE if self.folder.is_root() else use_host_folder,
            value=self.value,
        )

    def to_single_base_ruleset(self) -> Sequence[RuleSpec]:
        """Returns a new ruleset only containing this rule and its conditions"""
        if self._single_base_ruleset_representation is not None:
            return self._single_base_ruleset_representation
        rule_dict = self.to_config(UseHostFolder.HOST_FOLDER_FOR_BASE)
        self._single_base_ruleset_representation = [rule_dict]
        return self._single_base_ruleset_representation

    def to_web_api(self) -> RuleSpec:
        return self._to_config(use_host_folder=UseHostFolder.NONE, value=self.value)

    def to_log(self) -> RuleSpec:
        return self._to_config(use_host_folder=UseHostFolder.NONE, value=self.value_masked())

    def _to_config(
        self,
        *,
        use_host_folder: UseHostFolder,
        value: object,
    ) -> RuleSpec:
        rule_spec = RuleSpec(
            id=self.id,
            value=value,
            condition=self.conditions.to_config(use_host_folder),
        )
        if options := self.rule_options.to_config():
            rule_spec["options"] = options
        if self.locked_by:
            rule_spec["locked_by"] = self.locked_by
        return rule_spec

    def object_ref(self) -> ObjectRef:
        return ObjectRef(
            ObjectRefType.Rule,
            self.id,
            {
                "ruleset": self.ruleset.name,
            },
        )

    def matches_search(
        self,
        search_options: SearchOptions,
        rule_effectiveness: Mapping[str, bool],
    ) -> bool:
        if "rule_folder" in search_options and self.folder.path() not in self._get_search_folders(
            search_options
        ):
            return False

        if (
            "rule_disabled" in search_options
            and search_options["rule_disabled"] != self.is_disabled()
        ):
            return False

        if (
            "rule_predefined_condition" in search_options
            and search_options["rule_predefined_condition"] != self.predefined_condition_id()
        ):
            return False

        if (
            "rule_ineffective" in search_options
            and search_options["rule_ineffective"] is rule_effectiveness[self.id]
        ):
            return False

        if not _match_search_expression(search_options, "rule_description", self.description()):
            return False

        if not _match_search_expression(search_options, "rule_comment", self.comment()):
            return False

        if "rule_host_list" in search_options and not _match_rule_host_list(
            rule=self,
            search_hosts_str=search_options["rule_host_list"],
        ):
            return False

        value_text = (
            self._value_text_for_search()
            if "rule_value" in search_options or "fulltext" in search_options
            else None
        )

        if value_text is not None and not _match_search_expression(
            search_options, "rule_value", value_text
        ):
            return False

        try:
            if self.conditions.item_list and not _match_one_of_search_expression(
                search_options, "rule_item_list", self.conditions.item_list[0]
            ):
                return False

            to_search = (
                [
                    self.comment(),
                    self.description(),
                ]
                + (self.conditions.host_list[0] if self.conditions.host_list else [])
                + (self.conditions.item_list[0] if self.conditions.item_list else [])
            )

            if value_text is not None:
                to_search.append(value_text)

            if not _match_one_of_search_expression(search_options, "fulltext", to_search):
                return False
        except re.error as e:
            logger.warning(
                "Rule '%(rule_id)s' of rule set '%(ruleset)s' in folder '%(folder)s' contains an "
                "invalid regular expression (%(config)r): %(error)s",
                {
                    "rule_id": self.id,
                    "ruleset": self.ruleset.title(),
                    "folder": self.folder.title(),
                    "config": self.to_config(),
                    "error": e,
                },
            )
            ruleset_url = makeuri_contextless(
                request,
                [
                    ("mode", "edit_ruleset"),
                    ("varname", self.ruleset.name),
                    ("folder", self.folder.path()),
                ],
                filename="wato.py",
            )
            rule_url = makeuri_contextless(
                request,
                [
                    ("mode", "edit_rule"),
                    ("varname", self.ruleset.name),
                    ("rule_id", self.id),
                    ("rule_folder", self.folder.path()),
                ],
                filename="wato.py",
            )
            html.show_warning(
                _(
                    'Rule <a href="%(rule_url)s"><tt>%(rule_id)s</tt></a> of rule set <a href="%(ruleset_url)s">%(ruleset)s</a> in folder "%(folder)s" '
                    "contains an invalid regular expression: %(error)s"
                )
                % {
                    "rule_url": rule_url,
                    "rule_id": self.id,
                    "ruleset_url": ruleset_url,
                    "ruleset": self.ruleset.title(),
                    "folder": self.folder.title(),
                    "error": e,
                }
            )
            return False

        if (searching_host_tags := search_options.get("rule_hosttags")) is not None:
            conditions_tag_set = self.conditions.tag_conditions_to_tags_list()

            for search_condition in searching_host_tags.values():
                match search_condition:
                    case {"$or": list() as one_of}:
                        if conditions_tag_set.isdisjoint(set(one_of)):
                            return False
                    case {"$nor": list() as none_of}:
                        if conditions_tag_set.isdisjoint({f"!{i}" for i in none_of}):
                            return False
                    case {"$ne": str() as not_equal}:
                        if f"!{not_equal}" not in conditions_tag_set:
                            return False
                    case str():
                        if search_condition not in conditions_tag_set:
                            return False
                    case _:
                        raise MKGeneralException(f"Unknown search condition: {search_condition}")

        return True

    def _value_text_for_search(self) -> str | None:
        try:
            value_model = self.ruleset.rulespec.value_model
            if isinstance(value_model, FormSpec):
                visitor = get_visitor(
                    value_model,
                    VisitorOptions(migrate_values=True, mask_values=True),
                )
                _spec, data = visitor.to_vue(RawDiskData(self.value))
                return repr(data)
            return str(value_model.value_to_html(self.value))
        except MKAuthException as e:
            html.show_error(
                _("Failed to search rule of rule set '%(ruleset)s': %(error)s")
                % {"ruleset": self.ruleset.title(), "error": e}
            )
        except Exception as e:
            logger.exception(
                "error searching ruleset %(ruleset)s", {"ruleset": self.ruleset.title()}
            )
            html.show_warning(
                _(
                    "Failed to search rule of rule set '%(ruleset)s' in folder '%(folder)s' (%(config)r): %(error)s"
                )
                % {
                    "ruleset": self.ruleset.title(),
                    "folder": self.folder.title(),
                    "config": self.to_config(),
                    "error": e,
                }
            )
        return None

    def _get_search_folders(self, search_options: SearchOptions) -> list[str]:
        current_folder, do_recursion = search_options["rule_folder"]
        current_folder = self.folder.tree.folder(current_folder)
        search_in_folders = [current_folder.path()]
        if do_recursion:
            search_in_folders = [
                x
                for x, _y in current_folder.recursive_subfolder_choices(
                    pretty=True, acting_user=user
                )
            ]
        return search_in_folders

    def index(self) -> int:
        return self.ruleset.get_folder_rules(self.folder).index(self)

    def is_disabled(self) -> bool:
        # TODO consolidate with cmk.ruleset_matcher.matcher.py::_is_disabled
        return bool(self.rule_options.disabled)

    def description(self) -> str:
        return self.rule_options.description

    def comment(self) -> str:
        return self.rule_options.comment

    def predefined_condition_id(self) -> str | None:
        """When a rule refers to a predefined condition return the ID

        The predefined conditions are a pure Setup feature. These are resolved when writing
        the configuration down for Checkmk base. The configured condition ID is preserved
        in the rule options for the moment.
        """
        # TODO: Once we switched the rule format to be dict base, we can move this key to the conditions dict
        return self.rule_options.predefined_condition_id

    def update_conditions(self, conditions: RuleConditions) -> None:
        self.conditions = conditions

    def get_rule_conditions(self) -> RuleConditions:
        return self.conditions

    def is_discovery_rule_of(self, host: Host) -> bool:
        """Whether this is the rule the discovery page keeps for a host

        That page names services by their description, so it must not adopt a rule
        that also names identities: appending a description to it would not disable
        the service, as the conditions are ANDed.  Once the page names services by
        their identity (CMK-32562), the rules it keeps are the ones carrying them
        and this condition inverts.
        """
        return (
            self.conditions.host_name == [host.name()]
            and self.conditions.host_tags == {}
            and self.conditions.has_only_explicit_service_conditions()
            and not self.conditions.names_a_service_id()
            and self.folder.is_transitive_parent_of(host.folder())
        )

    def is_discovery_rule(self) -> bool:
        return bool(
            self.conditions.host_name
            and len(self.conditions.host_name) == 1
            and isinstance(self.conditions.host_name, list)
            and isinstance(self.conditions.host_name[0], str)
            and self.conditions.host_tags == {}
            and self.conditions.has_only_explicit_service_conditions()
        )

    def replace_explicit_host_condition(self, old_name: str, new_name: str) -> bool:
        """Does an in-place(!) replacement of explicit (non regex) hostnames in rules"""
        if self.conditions.host_name is None:
            return False

        did_rename = False
        _negate, host_conditions = ruleset_matcher.parse_negated_condition_list(
            self.conditions.host_name
        )

        for index, condition in enumerate(host_conditions):
            if condition == old_name:
                host_conditions[index] = new_name
                did_rename = True

        return did_rename


def matching_host_rules(
    hostname: HostName, rulesets: Iterable[Ruleset], *, debug: bool
) -> Mapping[RulesetName, Container[str]]:
    """The ids of the rules matching the host, per ruleset, with one automation call for all"""
    base_rulesets = {ruleset.name: ruleset.to_base_ruleset() for ruleset in rulesets}
    if not base_rulesets:
        return {}
    return {
        name: set(rule_ids)
        for name, rule_ids in analyze_host_rulesets(
            hostname, base_rulesets, debug=debug
        ).matching_rules.items()
    }


def host_rule_effectiveness(rulesets: Iterable[Ruleset], *, debug: bool) -> Mapping[str, bool]:
    """Whether each rule of the rulesets matches at least one host, with one automation call

    Like `Ruleset.matches_search_with_rules`, this tries host matching only.
    """
    base_rulesets = {
        ruleset.name: base_ruleset
        for ruleset in rulesets
        if (base_ruleset := ruleset.to_base_ruleset())
    }
    if not base_rulesets:
        return {}
    ineffective_rules = {
        name: frozenset(rule_ids)
        for name, rule_ids in analyze_host_rulesets_ineffective_rules(
            base_rulesets, debug=debug
        ).ineffective_rules.items()
    }
    return {
        rule["id"]: rule["id"] not in ineffective_rules.get(name, frozenset())
        for name, rules in base_rulesets.items()
        for rule in rules
    }


def _match_rule_host_list(rule: Rule, search_hosts_str: str) -> bool:
    def rule_matches(host_name: str) -> bool:
        return bool(
            analyze_host_rulesets(
                HostAddress(host_name),
                {rule.ruleset.name: rule.to_single_base_ruleset()},
                debug=False,
            ).matching_rules[rule.ruleset.name]
        )

    # Regex
    if any(c in ".?*+^$|[](){}\\" for c in search_hosts_str):
        match_regex = re.compile(search_hosts_str)
        rule_host_list = []
        for host_name, _host in rule.folder.tree.all_hosts().items():
            if match_regex.search(host_name):
                rule_host_list.append(host_name)
        if not any(rule_matches(host_name) for host_name in rule_host_list):
            return False
    # Single host or host list
    elif not all(rule_matches(host_name) for host_name in search_hosts_str.split(" ")):
        return False
    return True


def _match_search_expression(
    search_options: SearchOptions, attr_name: str, search_in: str | Callable[[], str]
) -> bool:
    """
    >>> _match_search_expression({"rule_host_list": "foobar123"}, "rule_host_list", "~.*foo.*")
    True
    >>> _match_search_expression({"rule_host_list": "foobar123"}, "rule_host_list", "foobar123")
    True
    """
    if attr_name not in search_options:
        return True  # not searched for this. Matching!

    search_in_text = search_in() if callable(search_in) else search_in

    if search_in_text and search_in_text.startswith("~"):
        return re.search(search_in_text.lstrip("~"), search_options[attr_name], re.I) is not None

    try:
        return bool(
            search_in_text
            and re.search(search_options[attr_name], search_in_text, re.I) is not None
        )
    except re.error as e:
        raise MKUserError("", e.msg) from e


def _match_one_of_search_expression(
    search_options: SearchOptions, attr_name: str, search_in_list: Sequence[str | Callable[[], str]]
) -> bool:
    for search_in in search_in_list:
        if _match_search_expression(search_options, attr_name, search_in):
            return True
    return False


def service_description_to_condition(service_description: str) -> HostOrServiceConditionRegex:
    r"""Packs a service name to be used as explicit match condition

    >>> service_description_to_condition("abc")
    {'$regex': 'abc$'}
    >>> service_description_to_condition("a / b / c \\ d \\ e")
    {'$regex': 'a / b / c \\\\ d \\\\ e$'}
    """
    return {"$regex": "%s$" % escape_regex_chars(service_description)}


def rules_grouped_by_folder(
    rules: list[tuple[Folder, int, Rule]],
    current_folder: Folder,
) -> Generator[tuple[Folder, Iterator[tuple[Folder, int, Rule]]]]:
    """Get ruleset groups in correct sort order. Sort by title_path() to honor
    renamed folders"""
    sorted_rules: list[tuple[Folder, int, Rule]] = sorted(
        rules,
        key=lambda x: (x[0].title_path(), len(rules) - x[1]),
        reverse=True,
    )
    return (
        (folder, folder_rules)  #
        for folder, folder_rules in itertools.groupby(sorted_rules, key=lambda rule: rule[0])
        if folder.is_transitive_parent_of(current_folder)
        or current_folder.is_transitive_parent_of(folder)
    )


class EnabledDisabledServicesEditor:
    def __init__(self, host: Host) -> None:
        self._host = host

    def save_host_service_enable_disable_rules(
        self,
        to_enable: Mapping[ServiceName, ServiceID | None],
        to_disable: Mapping[ServiceName, ServiceID | None],
        *,
        automation_config: LocalAutomationConfig | RemoteAutomationConfig,
        pprint_value: bool,
        debug: bool,
        pending_changes: PendingChanges,
    ) -> None:
        self._save_service_enable_disable_rules(
            to_enable,
            value=False,
            automation_config=automation_config,
            pprint_value=pprint_value,
            debug=debug,
            pending_changes=pending_changes,
        )
        self._save_service_enable_disable_rules(
            to_disable,
            value=True,
            automation_config=automation_config,
            pprint_value=pprint_value,
            debug=debug,
            pending_changes=pending_changes,
        )

    def _save_service_enable_disable_rules(
        self,
        services: Mapping[ServiceName, ServiceID | None],
        *,
        value: bool,
        automation_config: LocalAutomationConfig | RemoteAutomationConfig,
        pprint_value: bool,
        debug: bool,
        pending_changes: PendingChanges,
    ) -> None:
        """
        Load all disabled services rules from the folder, then check whether or not there is a
        rule for that host and check whether or not it currently disabled the services in question.
        if so, remove them and save the rule again.
        Then check whether or not the services are still disabled (by other rules). If so, search
        for an existing host dedicated negative rule that enables services. Modify this or create
        a new rule to override the disabling of other rules.

        Do the same vice versa for disabling services.
        """
        if not services:
            return

        rulesets = AllRulesets.load_all_rulesets(self._host.folder().tree)

        try:
            ruleset = rulesets.get("ignored_services")
        except KeyError:
            ruleset = Ruleset("ignored_services")

        modified_folders = []

        service_patterns = [service_description_to_condition(s) for s in services]
        modified_folders += self._remove_from_rule_of_host(
            ruleset, service_patterns, value=not value, pending_changes=pending_changes
        )

        # Check whether or not the service still needs a host specific setting after removing
        # the host specific setting above and remove all services from the service list
        # that are fine without an additional change.
        services_labels = get_services_labels(
            automation_config, self._host.name(), services, debug=debug
        )
        still_to_change = dict(services)
        for service, service_id in services.items():
            service_labels = services_labels.labels[service]
            value_without_host_rule, _ = ruleset.analyse_ruleset(
                self._host.name(),
                service,
                service,
                service_labels=service_labels,
                service_id=service_id,
                debug=debug,
            )
            if (
                not value and value_without_host_rule in [None, False]
            ) or value == value_without_host_rule:
                del still_to_change[service]

        service_patterns = [service_description_to_condition(s) for s in still_to_change]
        modified_folders += self._update_rule_of_host(
            ruleset, service_patterns, value=value, pending_changes=pending_changes
        )

        for folder in modified_folders:
            rulesets.save_folder(folder, pprint_value=pprint_value, debug=debug)

    def _remove_from_rule_of_host(
        self,
        ruleset: Ruleset,
        service_patterns: Sequence[HostOrServiceConditionRegex],
        value: Any,
        *,
        pending_changes: PendingChanges,
    ) -> list[Folder]:
        other_rule = self._get_rule_of_host(ruleset, value)
        if other_rule and isinstance(other_rule.conditions.service_description, list):
            original_rule = other_rule.clone(preserve_id=True)
            modified = False
            for service_condition in service_patterns:
                if service_condition in other_rule.conditions.service_description:
                    other_rule.conditions.service_description.remove(service_condition)
                    modified = True

            if not other_rule.conditions.service_description:
                ruleset.delete_rule(other_rule, create_change=True, pending_changes=pending_changes)
            elif modified:
                self._log_edit_rule(
                    ruleset, original_rule, other_rule, pending_changes=pending_changes
                )

            return [other_rule.folder]

        return []

    def _update_rule_of_host(
        self,
        ruleset: Ruleset,
        service_patterns: Sequence[HostOrServiceConditionRegex],
        value: Any,
        *,
        pending_changes: PendingChanges,
    ) -> list[Folder]:
        folder = self._host.folder()
        rule = self._get_rule_of_host(ruleset, value)

        if rule and isinstance(rule.conditions.service_description, list):
            original_rule = rule.clone(preserve_id=True)
            rule_service_conditions = cast(
                list[HostOrServiceConditionRegex], rule.conditions.service_description
            )
            modified = False
            for service_condition in service_patterns:
                if service_condition not in rule_service_conditions:
                    rule.conditions.service_description.append(service_condition)
                    modified = True
            if modified:
                self._log_edit_rule(ruleset, original_rule, rule, pending_changes=pending_changes)

        elif service_patterns:
            value_model = ruleset.rulespec.value_model
            rule = Rule.from_ruleset(
                folder,
                ruleset,
                DEFAULT_VALUE if isinstance(value_model, FormSpec) else value_model.default_value(),
            )
            conditions = RuleConditions(
                folder.path(),
                host_name=[self._host.name()],
                # Mypy seems to get the type wrong. Didn't investigate a lot
                service_description=sorted(service_patterns, key=lambda x: x["$regex"]),  # type: ignore[index]
            )
            rule.update_conditions(conditions)

            rule.value = value
            ruleset.prepend_rule(folder, rule)
            index = ruleset.get_folder_rules(folder).index(rule)
            ruleset.add_new_rule_change(index, folder, rule, pending_changes=pending_changes)

        if rule:
            return [rule.folder]
        return []

    @staticmethod
    def _log_edit_rule(
        ruleset: Ruleset, original_rule: Rule, rule: Rule, *, pending_changes: PendingChanges
    ) -> None:
        index = ruleset.get_folder_rules(rule.folder).index(rule)
        pending_changes.add(
            Change(
                action_name="edit-rule",
                text=_l(
                    'Changed properties of rule #%(index)d in rule set "%(ruleset)s" in folder "%(folder)s"'
                )
                % {"index": index, "ruleset": ruleset.title(), "folder": rule.folder.alias_path()},
                object_ref=rule.object_ref(),
                diff_text=ruleset.diff_rules(original_rule, rule),
                domains=[CORE],
            ),
            ChangeScope.sites(rule.folder.all_site_ids()),
        )

    def _get_rule_of_host(self, ruleset: Ruleset, value: Any) -> Rule | None:
        for _folder, _index, rule in ruleset.get_rules():
            if rule.is_disabled():
                continue

            if rule.is_discovery_rule_of(self._host) and rule.value == value:
                return rule
        return None


def find_timeperiod_usage_in_rules(time_period_name: str, config: Config) -> list[TimeperiodUsage]:
    rulesets = AllRulesets.load_all_rulesets(make_folder_tree(config))
    return _timeperiod_usage_in_host_and_service_rules(
        rulesets, time_period_name
    ) + _timeperiod_usage_in_time_specific_parameters(rulesets, time_period_name)


def _timeperiod_usage_in_host_and_service_rules(
    rulesets: AllRulesets, time_period_name: str
) -> list[TimeperiodUsage]:
    used_in: list[TimeperiodUsage] = []
    for varname, ruleset in rulesets.get_rulesets().items():
        if not isinstance(ruleset.rulespec.value_model, TimeperiodValuespec | TimeSpecific):
            continue

        for _folder, _rulenr, rule in ruleset.get_rules():
            if rule.value == time_period_name:
                used_in.append(
                    (
                        "{}: {}".format(_("Rule set"), ruleset.title()),
                        makeuri_contextless(
                            request,
                            [("mode", "edit_ruleset"), ("varname", varname)],
                            filename="wato.py",
                        ),
                    )
                )
                break
    return used_in


def _is_active(value: object) -> bool:
    return isinstance(value, dict) and TIMESPECIFIC_DEFAULT_KEY in value


def _get_used_timeperiods(value: dict[str, Any]) -> set[str]:
    return {tp for tp, _params in value.get(TIMESPECIFIC_VALUES_KEY, [])}


def _timeperiod_usage_in_time_specific_parameters(
    rulesets: AllRulesets, time_period_name: str
) -> list[TimeperiodUsage]:
    used_in: list[TimeperiodUsage] = []
    for ruleset in rulesets.get_rulesets().values():
        if not isinstance(ruleset.rulespec.value_model, TimeperiodValuespec | TimeSpecific):
            continue
        for rule_folder, rule_index, rule in ruleset.get_rules():
            if not _is_active(rule.value):
                continue
            for index, rule_tp_name in enumerate(_get_used_timeperiods(rule.value)):
                if rule_tp_name != time_period_name:
                    continue
                edit_url = makeuri_contextless(
                    request,
                    [
                        ("mode", "edit_rule"),
                        ("back_mode", "timeperiods"),
                        ("varname", ruleset.name),
                        ("rulenr", rule_index),
                        ("rule_folder", rule_folder.path()),
                        ("rule_id", rule.id),
                    ],
                    filename="wato.py",
                )
                used_in.append(
                    (_("Time-specific check parameter #%(nr)d") % {"nr": index + 1}, edit_url)
                )
    return used_in


class RuleConfigFile(WatoConfigFile[Mapping[RulesetName, Any]]):
    """Handles reading and writing rules.mk files"""

    def __init__(self, folder: Folder) -> None:
        super().__init__(
            config_file_path=folder.rules_file_path(), spec_class=Mapping[RulesetName, Any]
        )
        self._folder = folder

    @property
    def folder(self) -> Folder:
        return self._folder

    @override
    def _load_file(self, *, lock: bool) -> Mapping[RulesetName, Any]:
        folder = self.folder
        path = folder.rules_file_path()
        return store.load_mk_file(
            path,
            default={
                **RulesetCollection._context_helpers(folder),  # noqa: SLF001
                **RulesetCollection._prepare_empty_rulesets(),  # noqa: SLF001
            },
            lock=lock,
        )

    def save_rulesets_and_unknown_rulesets(
        self,
        rulesets: Mapping[RulesetName, Ruleset],
        unknown_rulesets: Mapping[str, Mapping[str, Sequence[RuleSpec[object]]]],
        pprint_value: bool,
    ) -> None:
        self._save_and_validate_folder(self.folder, rulesets, unknown_rulesets, pprint_value)

    @override
    def save(self, cfg: Mapping[RulesetName, Any], pprint_value: bool) -> None:
        self._save_and_validate_folder(self.folder, cfg, {}, pprint_value)

    def _save_and_validate_folder(
        self,
        folder: Folder,
        rulesets: Mapping[RulesetName, Ruleset],
        unknown_rulesets: Mapping[str, Mapping[str, Sequence[RuleSpec[object]]]],
        pprint_value: bool,
    ) -> None:
        self._save_content_to_rules_file(
            folder,
            self.get_content_for_rules_file(folder, rulesets, unknown_rulesets, pprint_value),
        )

    @staticmethod
    def get_content_for_rules_file(
        folder: Folder,
        rulesets: Mapping[RulesetName, Ruleset],
        unknown_rulesets: Mapping[str, Mapping[str, Sequence[RuleSpec[object]]]],
        pprint_value: bool,
    ) -> list[str]:
        return [
            *(
                ruleset.to_config(folder, pprint_value)
                for _name, ruleset in sorted(rulesets.items())
                if not ruleset.is_empty_in_folder(folder)
            ),
            *(
                Ruleset.format_raw_value(
                    varname, raw_value, is_optional=False, pprint_value=pprint_value
                )
                for varname, raw_value in sorted(unknown_rulesets.get(folder.path(), {}).items())
            ),
        ]

    @staticmethod
    def _save_content_to_rules_file(folder: Folder, content: list[str]) -> None:
        Path(folder.tree.get_root_dir()).mkdir(mode=0o770, exist_ok=True)
        rules_file_path = folder.rules_file_path()
        try:
            # Remove empty rules files. This prevents needless reads
            if not content:
                rules_file_path.unlink(missing_ok=True)
                return
            store.save_mk_file(
                rules_file_path,
                # Adding this instead of the full path makes it easy to move config
                # files around. The real FOLDER_PATH will be added dynamically while
                # loading the file in cmk.base.config
                "".join(content).replace("'%s'" % _FOLDER_PATH_MACRO, "'/%s/' % FOLDER_PATH"),
            )
        finally:
            folder.tree.cache.folder_updated(folder.filesystem_path())


def service_id_of(service_result: AnalyseServiceResult | None) -> ServiceID | None:
    """The identity to analyse a service ruleset with

    Only discovered and enforced services have an identity.  An active or custom
    check is identified by its name, which is not what identity conditions name.
    """
    if service_result is None:
        return None
    service_info = service_result.service_info
    if service_info.get("origin") not in ("auto", "static"):
        return None
    if (check_plugin_name := service_info.get("checktype")) is None:
        return None
    return (check_plugin_name, service_info.get("item"))


def may_edit_ruleset(varname: str) -> bool:
    if varname == "ignored_services":
        # same effect as disabling via service discovery
        return user.may("wato.rulesets") or (
            user.may("wato.services") and user.may("wato.service_discovery_to_ignored")
        )
    if varname in [
        "custom_checks",
        "datasource_programs",
        RuleGroup.AgentConfig("mrpe"),
        RuleGroup.AgentConfig("agent_paths"),
        RuleGroup.AgentConfig("runas"),
        RuleGroup.AgentConfig("only_from"),
        RuleGroup.AgentConfig("python_plugins"),
        RuleGroup.AgentConfig("lnx_remote_alert_handlers"),
    ]:
        return user.may("wato.rulesets") and user.may("wato.add_or_modify_executables")
    if varname == RuleGroup.AgentConfig("custom_files"):
        return user.may("wato.rulesets") and user.may("wato.agent_deploy_custom_files")
    return user.may("wato.rulesets")


@dataclasses.dataclass(frozen=True, kw_only=True)
class RuleIdentifier:
    id: str | None
    name: str


@dataclasses.dataclass(frozen=True, kw_only=True)
class LockedConditions:
    instance_id: str
    render_link: HTML
    message: str


@dataclasses.dataclass(frozen=True)
class RuleSpecItem:
    name: str
    choices: DropdownChoiceEntries


def _create_rule_properties_catalog_topic(
    *, rule_identifier: RuleIdentifier, locked_conditions: LockedConditions | None
) -> dict[str, Topic]:
    elements = {
        "description": TopicElement(
            parameter_form=StringAPI(
                title=Title("Description"),
                help_text=Help(
                    "This field is intended for a brief description of the rule's purpose. "
                    "This description will be visible on the overview page of this rule set."
                ),
                field_size=FieldSizeAPI.LARGE,
            ),
            required=True,
        ),
        "comment": TopicElement(
            parameter_form=CommentTextArea(
                title=Title("Comment"),
                help_text=Help(
                    "This field is intended for additional information that may help other "
                    "users (and your future self) to understand the rule's purpose and the "
                    "configured attributes. This comment is only visible in this dialog."
                ),
            ),
            required=True,
        ),
        "docu_url": TopicElement(
            parameter_form=StringAPI(
                title=Title("Documentation URL"),
                help_text=Help(
                    "In this field you can add a URL linking to a page with related, useful "
                    "information. You can use:<br><ul><li>an absolute URL starting with the "
                    "protocol (<tt>http(s)://</tt>)</li>"
                    "<li>or a relative URL either starting with a slash (<tt>/something</tt> "
                    "will be resolved to <tt>https://mycheckmkserver/something</tt>) or without "
                    "a slash (<tt>somethingelse</tt> will be resolved to "
                    "<tt>https://mycheckmkserver/mysite/check_mk/somethingelse</tt>)</li>"
                    "</ul>"
                    "The link will be displayed as an icon in the description on the "
                    "overview page of the related rule set."
                ),
                field_size=FieldSizeAPI.LARGE,
            ),
            required=True,
        ),
        "disabled": TopicElement(
            parameter_form=BooleanChoiceAPI(
                title=Title("Rule activation"),
                help_text=Help(
                    "A deactivated rule is not effective. However, it remains "
                    "in place so that it can be reactivated later, for example."
                ),
                label=Label("Do not apply this rule"),
            ),
            required=True,
        ),
        **(
            {}
            if rule_identifier.id is None
            else {
                "id": TopicElement(
                    parameter_form=FixedValueAPI(
                        title=Title("Rule ID"),
                        value=rule_identifier.id,
                    ),
                    required=True,
                )
            }
        ),
        "_name": TopicElement(
            parameter_form=FixedValueAPI(
                title=Title("Rule set name"),
                value=rule_identifier.name,
            ),
            required=True,
        ),
    }
    if locked_conditions:
        elements.update(
            {
                "source": TopicElement(
                    parameter_form=FixedValueAPI(
                        title=Title("Source"),
                        value=locked_conditions.instance_id,
                        label=Label("%(link)s") % {"link": str(locked_conditions.render_link)},
                    ),
                    required=True,
                )
            }
        )
    return {
        "properties": Topic(
            title=Title("Rule properties"),
            elements=elements,
        )
    }


def create_rule_properties_catalog(
    *, rule_identifier: RuleIdentifier, locked_conditions: LockedConditions | None
) -> Catalog:
    return Catalog(
        elements=_create_rule_properties_catalog_topic(
            rule_identifier=rule_identifier, locked_conditions=locked_conditions
        )
    )


def _create_explicit_rule_services_dict(rule_spec_item: RuleSpecItem) -> DictElementAPI:
    value_parameter_form = (
        MultipleChoiceAPI(
            elements=[
                MultipleChoiceElementAPI(name=n, title=Title("%(title)s") % {"title": t})
                for n, t in rule_spec_item.choices
            ],
            custom_validate=[
                not_empty(error_msg=Message("Please add at least one service item.")),
            ],
        )
        if rule_spec_item.choices
        else ListOfStringsAPI(
            string_spec=RegularExpressionAPI(
                predefined_help_text=MatchingScope.PREFIX,
            ),
            custom_validate=[
                not_empty(error_msg=Message("Please add at least one service item.")),
            ],
        )
    )
    return DictElementAPI(
        parameter_form=DictionaryAPI(
            title=Title("%(name)s") % {"name": rule_spec_item.name},
            elements={
                "value": DictElementAPI(parameter_form=value_parameter_form, required=True),
                "negate": DictElementAPI(
                    parameter_form=BooleanChoiceAPI(
                        label=Label("Negate: apply to all except listed entries above")
                    ),
                    required=True,
                ),
            },
        ),
    )


def _check_plugin_choice(
    check_plugin_name: CheckPluginName, info: Mapping[str, object]
) -> SingleChoiceElementExtendedAPI[str]:
    return SingleChoiceElementExtendedAPI(
        name=str(check_plugin_name),
        title=Title("%(title)s") % {"title": f"{check_plugin_name} - {info['title']}"[:60]},
    )


def _make_check_plugin_choices(
    named_identities: ServiceIDConditions | None,
) -> Callable[[], Sequence[SingleChoiceElementExtendedAPI[str]]]:
    """The choices of the check plug-in field, for a rule that names these identities

    A rule has to stay editable when a plug-in it names is not among the installed
    ones, which happens when the automation supplying them fails and when the plug-in
    was removed with its extension package.  The names the rule holds are therefore
    offered beside the installed plug-ins, marked as not installed.
    """
    named = (
        [condition["check_plugin_name"] for condition in parsed]
        if named_identities is not None
        and (parsed := ruleset_matcher.parse_negated_service_id_conditions(named_identities)[1])
        else []
    )

    def choices() -> Sequence[SingleChoiceElementExtendedAPI[str]]:
        installed = _installed_check_plugin_choices()
        offered = {choice.name for choice in installed}
        return [
            *installed,
            *(
                SingleChoiceElementExtendedAPI(
                    name=name,
                    title=Title("%(name)s (not installed on this site)") % {"name": name},
                )
                for name in sorted(set(named) - offered)
            ),
        ]

    return choices


def _installed_check_plugin_choices() -> Sequence[SingleChoiceElementExtendedAPI[str]]:
    """The check plug-ins a service may have been created by

    Discovery derives a management board variant of every plug-in whose sections the
    board provides, and names the autochecks entry by that derived name.  Those names
    are not registered anywhere, so they are derived here as well.
    """
    try:
        checks = get_check_information_cached(debug=active_config.debug)
    except Exception:
        # The rule editor has to stay usable when the automation answering this is not,
        # so the condition is offered without choices rather than not at all.
        logger.exception("Cannot offer the check plug-ins of the service identity condition")
        return []
    return [
        choice
        for check_plugin_name, info in checks.items()
        for choice in (
            [_check_plugin_choice(check_plugin_name, info)]
            if check_plugin_name.is_management_name()
            else [
                _check_plugin_choice(check_plugin_name, info),
                _check_plugin_choice(check_plugin_name.create_management_name(), info),
            ]
        )
    ]


def _create_explicit_rule_service_ids_dict(
    named_identities: ServiceIDConditions | None,
) -> DictElementAPI:
    return DictElementAPI(
        parameter_form=DictionaryAPI(
            title=Title("Service identities"),
            help_text=Help(
                "Select services by the check plug-in that creates them and their item, "
                "instead of by their name. Unlike the service name, which is configurable "
                "and may change, the identity of a service is fixed."
            ),
            elements={
                "value": DictElementAPI(
                    parameter_form=ListAPI(
                        element_template=DictionaryAPI(
                            elements={
                                "check_plugin_name": DictElementAPI(
                                    parameter_form=SingleChoiceExtendedAPI[str](
                                        title=Title("Check plug-in"),
                                        elements=_make_check_plugin_choices(named_identities),
                                        no_elements_text=Message("No check plug-ins available."),
                                        invalid_element_validation=InvalidElementValidator(
                                            mode=InvalidElementMode.KEEP
                                        ),
                                    ),
                                    required=True,
                                ),
                                "item": DictElementAPI(
                                    parameter_form=CascadingSingleChoiceAPI(
                                        title=Title("Item"),
                                        elements=[
                                            CascadingSingleChoiceElementAPI(
                                                name="any",
                                                title=Title("Any item"),
                                                parameter_form=FixedValueAPI(
                                                    value=None,
                                                    label=Label(
                                                        "Every service this check plug-in "
                                                        "creates, including the one it "
                                                        "creates without an item"
                                                    ),
                                                ),
                                            ),
                                            CascadingSingleChoiceElementAPI(
                                                name="exact",
                                                title=Title("This item"),
                                                parameter_form=StringAPI(
                                                    custom_validate=[
                                                        not_empty(
                                                            error_msg=Message(
                                                                "Please specify an item, or "
                                                                "name any item instead."
                                                            )
                                                        )
                                                    ],
                                                ),
                                            ),
                                        ],
                                        prefill=DefaultValueAPI("exact"),
                                    ),
                                    required=True,
                                ),
                            },
                        ),
                        add_element_label=Label("Add service identity"),
                        remove_element_label=Label("Remove this service identity"),
                        no_element_label=Label("No service identities"),
                        editable_order=False,
                        custom_validate=[
                            not_empty(
                                error_msg=Message("Please add at least one service identity.")
                            ),
                        ],
                    ),
                    required=True,
                ),
                "negate": DictElementAPI(
                    parameter_form=BooleanChoiceAPI(
                        label=Label("Negate: apply to all except the identities listed above"),
                    ),
                    required=True,
                ),
            },
        ),
    )


@request_memoize()
def _get_cached_tags() -> Sequence[TagGroup | AuxTag]:
    choices: list[TagGroup | AuxTag] = []
    all_topics = active_config.tags.get_topic_choices()
    tag_groups_by_topic = dict(active_config.tags.get_tag_groups_by_topic())
    aux_tags_by_topic = dict(active_config.tags.get_aux_tags_by_topic())
    for topic_id, _topic_title in all_topics:
        for tag_group in tag_groups_by_topic.get(topic_id, []):
            choices.append(tag_group)

        for aux_tag in aux_tags_by_topic.get(topic_id, []):
            choices.append(aux_tag)

    return choices


def get_host_tags_condition_choices() -> dict[str, ConditionGroup]:
    choices: dict[str, ConditionGroup] = {}
    for tag in _get_cached_tags():
        match tag:
            case TagGroup():
                choices[tag.id] = ConditionGroup(
                    title=tag.choice_title,
                    conditions=[
                        Condition(name=tag_id, title=tag_title)
                        for tag_id, tag_title in tag.get_non_empty_tag_choices()
                    ],
                )
            case AuxTag():
                choices[tag.id] = ConditionGroup(
                    title=tag.choice_title,
                    conditions=[Condition(name=tag.id, title=tag.title)],
                )
            case other:
                assert_never(other)
    return choices


def create_explicit_rule_conditions_dict(
    *,
    tree: FolderTree,
    rule_spec_name: str,
    rule_spec_item: RuleSpecItem | None,
    is_service_rule: bool,
    named_identities: ServiceIDConditions | None = None,
) -> DictionaryAPI:
    """The explicit conditions of a rule, as the rule editor offers them."""
    elements: dict[str, DictElementAPI] = {
        "folder_path": DictElementAPI(
            parameter_form=SingleChoiceExtendedAPI[str](
                title=Title("Folder"),
                help_text=Help("Rule only applies to hosts directly in or below this folder."),
                elements=[
                    SingleChoiceElementExtendedAPI(name=n, title=Title("%(title)s") % {"title": t})
                    for n, t in tree.folder_choices(user)
                ],
                prefill=DefaultValueAPI(""),
            ),
            required=True,
        ),
        "host_tags": DictElementAPI(
            parameter_form=ConditionChoices(
                title=Title("Host tags"),
                add_condition_group_label=Label("Add tag condition"),
                select_condition_group_to_add=Label("Select tag to add"),
                no_more_condition_groups_to_add=Label("No more tags to add"),
                help_text=Help(
                    "Rule only applies to hosts that meet all of the host tag conditions listed here."
                ),
                get_conditions=get_host_tags_condition_choices,
                custom_validate=[
                    not_empty(error_msg=Message("Please add at least one tag condition."))
                ],
            ),
        ),
        **(
            {
                "host_label_groups": DictElementAPI(
                    parameter_form=BinaryConditionChoices(
                        title=Title("Host labels"),
                        help_text=Help("Rule only applies to hosts matching the label conditions."),
                        label=Label("Label"),
                        autocompleter=Autocompleter(
                            data=AutocompleterData(
                                ident="label",
                                params=AutocompleterParams(world="core", object_type="host"),
                            ),
                            fetch_method=FetchMethod.rest_autocomplete,
                        ),
                        custom_validate=[
                            not_empty(error_msg=Message("Please add at least one host label."))
                        ],
                    )
                )
            }
            if allow_host_label_conditions(rule_spec_name)
            else {}
        ),
        "explicit_hosts": DictElementAPI(
            parameter_form=DictionaryAPI(
                title=Title("Explicit hosts"),
                help_text=Help(
                    "Here, you can enter a list of explicit host names that the rule should or should "
                    "not apply to. Leave this option disabled if you want the rule to "
                    "apply for all hosts specified by the given tags. The names that you "
                    "enter here are compared with case sensitive exact matching. Alternatively "
                    "you can use regular expressions if you enter a tilde (<tt>~</tt>) as the first "
                    "character. That regular expression must match the <i>beginning</i> of "
                    "the host names in question."
                ),
                elements={
                    "value": DictElementAPI(
                        parameter_form=ListOfStringsAPI(
                            string_spec=create_config_host_name(),
                            custom_validate=[
                                not_empty(error_msg=Message("Please add at least one host.")),
                                HostAddressList(),
                            ],
                        ),
                        required=True,
                    ),
                    "negate": DictElementAPI(
                        parameter_form=BooleanChoiceAPI(
                            label=Label("Negate: apply to all except listed hosts above"),
                        ),
                        required=True,
                    ),
                },
            ),
        ),
    }
    if rule_spec_item:
        elements["explicit_services"] = _create_explicit_rule_services_dict(rule_spec_item)
    if allow_service_id_conditions(rule_spec_name):
        elements["service_ids"] = _create_explicit_rule_service_ids_dict(named_identities)
    if is_service_rule and allow_service_label_conditions(rule_spec_name):
        elements["service_label_groups"] = DictElementAPI(
            parameter_form=BinaryConditionChoices(
                title=Title("Service labels"),
                help_text=Help(
                    "Use this condition to select services based on the configured service labels."
                ),
                label=Label("Label"),
                autocompleter=Autocompleter(
                    data=AutocompleterData(
                        ident="label",
                        params=AutocompleterParams(world="core", object_type="service"),
                    ),
                    fetch_method=FetchMethod.rest_autocomplete,
                ),
                custom_validate=[
                    not_empty(error_msg=Message("Please add at least one service label."))
                ],
            )
        )
    return DictionaryAPI(elements=elements)


def _create_rule_conditions_catalog_topic(
    *,
    locked_conditions: LockedConditions | None,
    tree: FolderTree,
    rule_spec_name: str,
    rule_spec_item: RuleSpecItem | None,
    is_service_rule: bool,
    named_identities: ServiceIDConditions | None = None,
) -> dict[str, Topic]:
    return {
        "conditions": Topic(
            title=Title("Conditions"),
            elements={
                "type": TopicElement(
                    parameter_form=CascadingSingleChoiceAPI(
                        title=Title("Condition type"),
                        elements=[
                            CascadingSingleChoiceElementAPI(
                                name="explicit",
                                title=Title("Explicit conditions"),
                                parameter_form=create_explicit_rule_conditions_dict(
                                    tree=tree,
                                    rule_spec_name=rule_spec_name,
                                    rule_spec_item=rule_spec_item,
                                    is_service_rule=is_service_rule,
                                    named_identities=named_identities,
                                ),
                            ),
                            CascadingSingleChoiceElementAPI(
                                name="predefined",
                                title=Title("Predefined conditions"),
                                parameter_form=SingleChoiceExtendedAPI[str](
                                    title=Title("Predefined condition"),
                                    elements=[
                                        SingleChoiceElementExtendedAPI(
                                            name=n, title=Title("%(title)s") % {"title": t}
                                        )
                                        for n, t in PredefinedConditionStore().choices()
                                    ],
                                ),
                            ),
                        ],
                        prefill=DefaultValueAPI("explicit"),
                    ),
                    required=True,
                ),
            },
            locked=None if locked_conditions is None else Locked(message=locked_conditions.message),
        )
    }


def create_rule_conditions_catalog(
    *,
    locked_conditions: LockedConditions | None,
    tree: FolderTree,
    rule_spec_name: str,
    rule_spec_item: RuleSpecItem | None,
    is_service_rule: bool,
    named_identities: ServiceIDConditions | None = None,
) -> Catalog:
    return Catalog(
        elements=_create_rule_conditions_catalog_topic(
            locked_conditions=locked_conditions,
            tree=tree,
            rule_spec_name=rule_spec_name,
            rule_spec_item=rule_spec_item,
            is_service_rule=is_service_rule,
            named_identities=named_identities,
        )
    )


def create_rule_catalog(
    *,
    rule_identifier: RuleIdentifier,
    locked_conditions: LockedConditions | None,
    title: str | None,
    value_parameter_form: FormSpec,
    tree: FolderTree,
    rule_spec_name: str,
    rule_spec_item: RuleSpecItem | None,
    is_service_rule: bool,
    named_identities: ServiceIDConditions | None = None,
) -> Catalog:
    return Catalog(
        elements={
            **_create_rule_properties_catalog_topic(
                rule_identifier=rule_identifier, locked_conditions=locked_conditions
            ),
            "value": Topic(
                title=Title("%(title)s") % {"title": title} if title else Title("Value"),
                elements={
                    "value": TopicElement(
                        parameter_form=value_parameter_form,
                        required=True,
                    )
                },
            ),
            **_create_rule_conditions_catalog_topic(
                locked_conditions=locked_conditions,
                tree=tree,
                rule_spec_name=rule_spec_name,
                rule_spec_item=rule_spec_item,
                is_service_rule=is_service_rule,
                named_identities=named_identities,
            ),
        }
    )


def get_rule_options_from_catalog_value(raw_value: object) -> RuleOptions:
    if not isinstance(raw_value, dict):
        raise TypeError(raw_value)

    match raw_value["conditions"]["type"]:
        case ("predefined", str() as predef_id):
            predefined_condition_id: str | None = predef_id
        case ("explicit", dict()):
            predefined_condition_id = None
        case _:
            raise TypeError(raw_value)

    raw_properties = raw_value["properties"]
    return RuleOptions(
        description=raw_properties["description"],
        comment=raw_properties["comment"],
        docu_url=raw_properties["docu_url"],
        disabled=raw_properties["disabled"],
        predefined_condition_id=predefined_condition_id,
    )


def _parse_explicit_hosts_for_conditions(
    raw_value: object,
) -> HostOrServiceConditions | None:
    if raw_value is None:
        return None
    if not isinstance(raw_value, dict):
        raise TypeError(raw_value)
    values: HostOrServiceConditionsSimple = [
        {"$regex": e[1:]} if e.startswith("~") else e for e in raw_value["value"]
    ]
    return {"$nor": values} if raw_value["negate"] else values


def _parse_explicit_services_for_conditions(raw_value: object) -> HostOrServiceConditions | None:
    if raw_value is None:
        return None
    if not isinstance(raw_value, dict):
        raise TypeError(raw_value)
    values: HostOrServiceConditionsSimple = [{"$regex": e} for e in raw_value["value"]]
    return {"$nor": values} if raw_value["negate"] else values


def _parse_service_ids_for_conditions(raw_value: object) -> ServiceIDConditions | None:
    if raw_value is None:
        return None
    if not isinstance(raw_value, dict):
        raise TypeError(raw_value)
    values: ServiceIDConditionsSimple = [
        ServiceIDCondition(check_plugin_name=e["check_plugin_name"], item=e["item"])
        for e in raw_value["value"]
    ]
    return {"$nor": values} if raw_value["negate"] else values


class ExplicitHostsOrServices(TypedDict):
    value: Sequence[str]
    negate: bool


def parse_explicit_hosts_for_vue(value: HostOrServiceConditions) -> ExplicitHostsOrServices:
    if isinstance(value, list):
        return ExplicitHostsOrServices(
            value=[f"~{e['$regex']}" if isinstance(e, dict) else e for e in value],
            negate=False,
        )
    if isinstance(value, dict):
        return ExplicitHostsOrServices(
            value=[f"~{e['$regex']}" if isinstance(e, dict) else e for e in value["$nor"]],
            negate=True,
        )
    raise TypeError(value)


class ExplicitServiceIDs(TypedDict):
    value: Sequence[ServiceIDCondition]
    negate: bool


def parse_service_ids_for_vue(value: ServiceIDConditions | None) -> ExplicitServiceIDs | None:
    """The identity condition as the editor shows it, or None if it names no identity

    An empty list names none, however it is spelled, and is no condition at all: the
    matcher drops such a condition rather than matching nothing with it.
    """
    if value is None:
        return None
    negate, service_ids = ruleset_matcher.parse_negated_service_id_conditions(value)
    return ExplicitServiceIDs(value=service_ids, negate=negate) if service_ids else None


def _parse_explicit_service_entry(entry: HostOrServiceConditionRegex | str) -> str:
    assert isinstance(entry, dict)
    return entry["$regex"]


def parse_explicit_services_for_vue(value: HostOrServiceConditions) -> ExplicitHostsOrServices:
    if isinstance(value, list):
        return ExplicitHostsOrServices(
            value=[_parse_explicit_service_entry(e) for e in value],
            negate=False,
        )
    if isinstance(value, dict):
        return ExplicitHostsOrServices(
            value=[_parse_explicit_service_entry(e) for e in value["$nor"]],
            negate=True,
        )
    raise TypeError(value)


def get_rule_conditions_from_catalog_value(raw_value: object) -> RuleConditions:
    match raw_value:
        case {"conditions": {"type": ("predefined", str() as predef_id)}}:
            pre_store = PredefinedConditionStore()
            store_entries = pre_store.filter_usable_entries(pre_store.load_for_reading(), user)
            return RuleConditions.from_config("", store_entries[predef_id]["conditions"])
        case {"conditions": {"type": ("explicit", dict() as raw_conditions)}}:
            return RuleConditions(
                host_folder=raw_conditions["folder_path"],
                host_tags=raw_conditions.get("host_tags"),
                host_label_groups=raw_conditions.get("host_label_groups"),
                host_name=_parse_explicit_hosts_for_conditions(
                    raw_conditions.get("explicit_hosts")
                ),
                service_description=_parse_explicit_services_for_conditions(
                    raw_conditions.get("explicit_services")
                ),
                service_id=_parse_service_ids_for_conditions(raw_conditions.get("service_ids")),
                service_label_groups=raw_conditions.get("service_label_groups"),
            )
        case _:
            raise TypeError(raw_value)
