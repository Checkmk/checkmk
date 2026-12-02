#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# mypy: disable-error-code="comparison-overlap"
# mypy: disable-error-code="explicit-any"
# mypy: disable-error-code="no-any-return"
# mypy: disable-error-code="type-arg"


import json
import operator
import os
import pickle
import pprint
import shutil
import subprocess
import time
import uuid
from collections import defaultdict
from collections.abc import (
    Awaitable,
    Callable,
    Collection,
    Container,
    Iterable,
    Iterator,
    Mapping,
    Sequence,
)
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from enum import Enum
from functools import cached_property, wraps
from http import HTTPStatus
from pathlib import Path
from typing import (
    Any,
    cast,
    Concatenate,
    Final,
    Literal,
    NamedTuple,
    NotRequired,
    override,
    Protocol,
    Self,
    TypedDict,
)

from redis import ConnectionError as RedisConnectionError
from redis import Redis
from redis import TimeoutError as RedisTimeoutError
from redis.client import Pipeline
from redis.typing import EncodableT, FieldT

import cmk.utils.paths
from cmk.automations.internal import AutomationResult
from cmk.ccc import fileio, store
from cmk.ccc.exceptions import MKGeneralException
from cmk.ccc.hostaddress import HostName, HostNameValidationError
from cmk.ccc.plugin_registry import Registry
from cmk.ccc.regex import regex, WATO_FOLDER_PATH_NAME_CHARS
from cmk.ccc.site import omd_site, SiteId
from cmk.ccc.user import UserId
from cmk.config.host_storage import (
    ABCHostsStorage,
    apply_hosts_file_to_object,
    FolderAttributesForBase,
    get_all_storage_readers,
    get_host_storage_loaders,
    get_hosts_file_variables,
    GroupRuleType,
    HostsData,
    HostsStorageData,
    HostsStorageFieldsGenerator,
    PickleHostsStorage,
    StandardHostsStorage,
    StorageFormat,
)
from cmk.config.paths import BaseConfigurationMKFiles
from cmk.gui import hooks, userdb
from cmk.gui.breadcrumb import Breadcrumb, BreadcrumbItem
from cmk.gui.config import Config
from cmk.gui.exceptions import MKAuthException, MKUserError, RequestTimeout
from cmk.gui.groups import GroupName
from cmk.gui.hooks import request_memoize
from cmk.gui.htmllib.generator import ClickAction, HTMLWriter
from cmk.gui.htmllib.html import html
from cmk.gui.http import Request
from cmk.gui.i18n import _, _l
from cmk.gui.log import logger
from cmk.gui.logged_in import LoggedInSuperUser, LoggedInUser
from cmk.gui.page_menu import confirmed_form_submit_options
from cmk.gui.pages import PageContext
from cmk.gui.site_config import is_distributed_setup_remote_site
from cmk.gui.type_defs import CustomHostAttrSpec, SetOnceDict
from cmk.gui.utils.host_relations import (
    adds_links,
    is_primary_direction,
    referenced_host_names,
    RelationDirection,
    RelationLink,
    relations_or_empty,
    RelationsValue,
    reverse_direction,
    same_links,
)
from cmk.gui.watolib.automations import (
    make_automation_config,
)
from cmk.gui.watolib.config_domain_name import (
    ActivationContextKey,
    DomainSettings,
    generate_hosts_to_update_settings,
)
from cmk.gui.watolib.config_domain_name import CORE as CORE_DOMAIN
from cmk.gui.watolib.configuration_bundle_store import is_locked_by_config_bundle
from cmk.gui.watolib.host_attributes import (
    ABCHostAttribute,
    all_host_attributes,
    collect_attributes,
    host_attribute_matches,
    HostAttributes,
    HostContactGroupSpec,
    LABEL_CLEAR_VALUE,
    mask_attributes,
    MetaData,
    store_relations,
)
from cmk.gui.watolib.host_relations import relation_conflicts, relations_or_user_error
from cmk.gui.watolib.objref import ObjectRef, ObjectRefType
from cmk.gui.watolib.pending_changes import (
    Change,
    ChangeScope,
    PendingChanges,
)
from cmk.gui.watolib.predefined_conditions import PredefinedConditionStore
from cmk.gui.watolib.sidebar_reload import need_sidebar_reload
from cmk.gui.watolib.utils import wato_root_dir
from cmk.livestatus_client import SiteConfiguration, SiteConfigurations
from cmk.ruleset_matcher.labels import Labels
from cmk.ruleset_matcher.tags import TagConfig, TagGroupID, TagID
from cmk.utils.automation_config import LocalAutomationConfig, RemoteAutomationConfig
from cmk.utils.global_ident_type import GlobalIdent
from cmk.utils.object_diff import make_diff, make_diff_text
from cmk.utils.redis import get_redis_client, redis_enabled, redis_server_reachable
from cmk.web.utils import urls
from cmk.web.utils.choices import Choice
from cmk.web.utils.html import HTML
from cmk.web.utils.icons import IconNames, StaticIcon
from cmk.web.utils.urls import HTTPVariable

from .tls_registration_help import remove_tls_registration_help

_ContactgroupName = str

SearchCriteria = Mapping[str, Any]


class FolderTreeConfigSource(Protocol):
    """A config object carrying the values a folder tree is built from.

    Satisfied by the GUI's Config as well as narrowed per-subsystem configs
    like the REST API's ApiConfig."""

    @property
    def wato_hide_folders_without_read_permissions(self) -> bool: ...

    @property
    def wato_host_attrs(self) -> Sequence[CustomHostAttrSpec]: ...

    @property
    def tags(self) -> TagConfig: ...

    @property
    def sites(self) -> SiteConfigurations: ...


@dataclass(frozen=True)
class HostsAndFoldersConfig:
    """Configuration needed by the hosts_and_folders module."""

    wato_hide_folders_without_read_permissions: bool
    wato_host_attrs: Sequence[CustomHostAttrSpec]
    tags: TagConfig
    sites: dict[SiteId, SiteConfiguration]

    @classmethod
    def from_config(cls, config: FolderTreeConfigSource) -> HostsAndFoldersConfig:
        return cls(
            wato_hide_folders_without_read_permissions=config.wato_hide_folders_without_read_permissions,
            wato_host_attrs=config.wato_host_attrs,
            tags=config.tags,
            sites=config.sites,
        )


class CollectedHostAttributes(HostAttributes):
    path: str
    # Seems to be added during runtime in some cases. Clean this up
    edit_url: NotRequired[str]


class WATOFolderInfo(TypedDict, total=False):
    """The dictionary that is saved in the folder's .wato file"""

    __id: str
    title: str
    attributes: HostAttributes
    num_hosts: int
    lock: bool
    lock_subfolders: bool


class FolderMetaData:
    """Stores meta information for one Folder.
    Usually this class is instantiated with data from Redis"""

    def __init__(
        self,
        tree: FolderTree,
        path: PathWithSlash,
        title: str,
        title_path_without_root: str,
        permitted_contact_groups: list[_ContactgroupName],
    ):
        self.tree: Final = tree
        self._path: Final = path
        self._title: Final = title
        self._title_path_without_root: Final[str] = title_path_without_root
        self._permitted_groups: Final[list[_ContactgroupName]] = permitted_contact_groups
        self._num_hosts_recursively: int | None = None

    @property
    def path(self) -> PathWithSlash:
        return self._path

    @property
    def title(self) -> str:
        return self._title

    @property
    def title_path_without_root(self) -> str:
        return self._title_path_without_root

    @property
    def path_titles(self) -> list[str]:
        return self._path.split("/")

    @property
    def permitted_groups(self) -> list[_ContactgroupName]:
        return self._permitted_groups

    def num_hosts_recursively(self, acting_user: LoggedInUser) -> int:
        if self._num_hosts_recursively is None:
            if (
                cached := self.tree.cache.num_hosts_recursively(self._path, acting_user)
            ) is not None:
                self._num_hosts_recursively = cached
            else:
                self._num_hosts_recursively = self.tree.folder(
                    self._path.rstrip("/")
                ).num_hosts_recursively(acting_user)
        return self._num_hosts_recursively


# Terms:
# create, delete   mean actual filesystem operations
# add, remove      mean just modifications in the data structures


class PermissionChecker:
    def __init__(
        self, check_permission: Callable[[Literal["read", "write"], LoggedInUser], None]
    ) -> None:
        self._check_permission = check_permission

    def may(self, how: Literal["read", "write"], acting_user: LoggedInUser) -> bool:
        try:
            self._check_permission(how, acting_user)
            return True
        except MKAuthException:
            return False

    def reason_why_may_not(
        self, how: Literal["read", "write"], acting_user: LoggedInUser
    ) -> str | None:
        try:
            self._check_permission(how, acting_user)
            return None
        except MKAuthException as e:
            return str(e)

    def need_permission(self, how: Literal["read", "write"], acting_user: LoggedInUser) -> None:
        self._check_permission(how, acting_user)


class _ContactGroupsInfo(NamedTuple):
    actual_groups: set[_ContactgroupName]
    configured_groups: list[_ContactgroupName] | None
    apply_to_subfolders: bool


PathWithSlash = str
PathWithoutSlash = str
PermittedGroupsOfFolder = Mapping[PathWithoutSlash, _ContactGroupsInfo]


def _get_permitted_groups_of_all_folders(
    all_folders: Mapping[PathWithoutSlash, Folder],
) -> PermittedGroupsOfFolder:
    def _compute_tokens(folder_path: PathWithoutSlash) -> tuple[PathWithoutSlash, ...]:
        """Create tokens for each folder. The main folder requires some special treatment
        since it is not '/' but just an empty string"""
        if _is_main_folder_path(folder_path):
            return (folder_path,)
        # Some subfolder, prefix root dir
        return tuple([""] + folder_path.split("/"))

    tokenized_folders = sorted(_compute_tokens(x) for x in all_folders)
    effective_groups_per_folder: dict[tuple[str, ...], _ContactGroupsInfo] = {}

    for tokens in tokenized_folders:
        # Compute the groups we get from the parent folders
        # Either directly inherited (nearest parent wins) or enforce inherited through recurse_perms
        parents_all_subfolder_groups: set[_ContactgroupName] = set()
        parents_nearest_configured: list[_ContactgroupName] | None = None
        parent_tokens = tokens[:-1]
        while parent_tokens:
            contact_groups_info = effective_groups_per_folder[parent_tokens]
            if (
                parents_nearest_configured is None
                and contact_groups_info.configured_groups is not None
            ):
                parents_nearest_configured = contact_groups_info.configured_groups
            if contact_groups_info.apply_to_subfolders and contact_groups_info.configured_groups:
                parents_all_subfolder_groups.update(contact_groups_info.configured_groups)

            parent_tokens = parent_tokens[:-1]

        if contactgroups := all_folders["/".join(tokens[1:])].attributes.get("contactgroups"):
            assert isinstance(contactgroups, dict)
            configured_contactgroups = contactgroups.get("groups")
            inherit_groups = contactgroups["recurse_perms"]
        else:
            configured_contactgroups = None
            inherit_groups = False

        actual_groups = set()
        if configured_contactgroups is not None:
            actual_groups.update(configured_contactgroups)
        elif parents_nearest_configured is not None:
            actual_groups.update(parents_nearest_configured)
        actual_groups.update(parents_all_subfolder_groups)

        effective_groups_per_folder[tokens] = _ContactGroupsInfo(
            actual_groups, configured_contactgroups, inherit_groups
        )

    return {
        "/".join(path_tokens[1:]): groups_info
        for path_tokens, groups_info in effective_groups_per_folder.items()
    }


class _WATOFolderScanTimestamps(list):
    pass


class _MoveType(Enum):
    Host = "host"
    Folder = "folder"


class _RedisHelper:
    """
    This class
    - communicates with redis
    - handles the entire redis cache and checks its integrity
    - computes the metadata out of Folder instances and stores it in redis
    - provides functions to compute the number of hosts and fetch the metadata for folders
    """

    def __init__(self, tree: FolderTree, client: Redis) -> None:
        self.tree = tree
        self._client = client
        self._folder_metadata: dict[str, FolderMetaData] = {}

        self._loaded_wato_folders: Mapping[PathWithoutSlash, Folder] | None = None
        self._folder_paths: tuple[PathWithSlash, ...] | None = None

        if self._cache_integrity_ok():
            return

        # Store the fully loaded Setup folders. Maybe some process needs them later on
        latest_timestamp, wato_folders = self._get_latest_timestamp_and_folders()
        self._loaded_wato_folders = wato_folders
        self._folder_paths = tuple(f"{path}/" for path in self._loaded_wato_folders)
        self._create_cache_from_scratch(latest_timestamp, self._loaded_wato_folders)

    def _get_latest_timestamp_and_folders(self) -> tuple[str, Mapping[str, Folder]]:
        # Timestamp has to be determined first, otherwise unobserved changes can slip through
        latest_timestamp = self._get_latest_timestamps_from_disk()[-1]
        wato_folders = _get_fully_loaded_wato_folders(self.tree)
        return latest_timestamp, wato_folders

    @property
    def folder_paths(self) -> Sequence[PathWithSlash]:
        if self._folder_paths is None:
            lst = self._client.smembers("wato:folder_list")
            assert not isinstance(lst, Awaitable)
            # NOTE: We always have decode_responses=True, but redis' typing is too weak to reflect
            # that: It assumes a set[bytes|str] here.
            self._folder_paths = tuple(cast(set[str], lst))
        return self._folder_paths

    def recursive_subfolders_for_path(self, path: PathWithSlash) -> list[PathWithSlash]:
        return [x for x in self.folder_paths if x.startswith(path)]

    @property
    def loaded_wato_folders(self) -> Mapping[str, Folder] | None:
        return self._loaded_wato_folders

    def clear_cached_folders(self) -> None:
        self._loaded_wato_folders = None
        self._folder_paths = None

    def choices_for_moving(
        self,
        path: PathWithoutSlash,
        move_type: _MoveType,
        *,
        may_see_all_folders: bool,
        user_contact_groups: set[str],
    ) -> list[Choice]:
        self._fetch_all_metadata()
        path_to_title = {x.path: x.title_path_without_root for x in self._folder_metadata.values()}

        # Remove self
        del path_to_title[f"{path}/"]

        # Folder sanity checks. A folder cannot be moved into its subfolders
        if move_type == _MoveType.Folder:
            if not _is_main_folder_path(path):
                # Remove move into parent (folder is already there)
                del path_to_title[f"{os.path.dirname(path)}/"]

            # Remove all subfolders (recursively)
            for possible_child_path in list(path_to_title.keys()):
                if possible_child_path.startswith(path):
                    del path_to_title[possible_child_path]

        # Check permissions
        if not may_see_all_folders:
            # Remove folders without permission
            for check_path in list(path_to_title.keys()):
                if (
                    permitted_groups := self._folder_metadata[check_path].permitted_groups
                ) and not user_contact_groups.intersection(set(permitted_groups)):
                    del path_to_title[check_path]

        return [(key.rstrip("/"), value) for key, value in path_to_title.items()]

    def folder_metadata(self, path: PathWithoutSlash) -> FolderMetaData | None:
        path_with_slash = f"{path}/"
        if path_with_slash not in self._folder_metadata:
            raw_results = self._client.hmget(
                f"wato:folders:{path_with_slash}",
                [
                    "title",
                    "title_path_without_root",
                    "permitted_contact_groups",
                ],
            )
            if not raw_results:
                return None
            assert not isinstance(raw_results, Awaitable)
            # NOTE: We always have decode_responses=True, but redis' typing is too weak to reflect
            # that: It assumes a list[bytes|str|None] here.
            results = cast(list[str | None], raw_results)

            # Redis hmget typing states that the field can be None
            # It won't happen if the key is found, adding fallbacks anyway.
            permitted_groups = results[2].split(",") if results[2] is not None else []
            self._folder_metadata[path_with_slash] = FolderMetaData(
                self.tree,
                path_with_slash,
                results[0] or path_with_slash,
                results[1] or path_with_slash,
                permitted_groups,
            )

        return self._folder_metadata.get(path_with_slash)

    def _fetch_all_metadata(self) -> None:
        pipeline = self._client.pipeline()
        all_metadata = self._client.register_script(
            """
            local cursor = 0;
            local values = {}
            repeat
                local result = redis.call("SSCAN", "wato:folder_list", cursor, "COUNT", 100000)
                cursor = tonumber(result[1])
                local data = result[2]
                for i=1, #data do
                    table.insert(values, data[i])
                    for i, v in ipairs(redis.call("HMGET", "wato:folders:" .. data[i], "title", "title_path_without_root", "permitted_contact_groups")) do
                        table.insert(values, v)
                    end
                end
            until cursor == 0;
            return values;
        """
        )
        all_metadata(client=pipeline)

        def pairwise(iterable: Iterable[str]) -> Iterator[tuple[str, str, str, str]]:
            """s -> (s0,s1,s2,s3), (s4,s5,s6,s7), ..."""
            a = iter(iterable)
            return zip(a, a, a, a)

        results = pipeline.execute()
        for (
            folder_path,
            title,
            title_path_without_root,
            permitted_contact_groups,
        ) in pairwise(results[0]):
            self._folder_metadata[folder_path] = FolderMetaData(
                self.tree,
                folder_path,
                title,
                title_path_without_root,
                permitted_contact_groups.split(","),
            )

    def _create_cache_from_scratch(
        self,
        update_timestamp: str,
        all_folders: Mapping[PathWithSlash, Folder],
    ) -> None:
        # Steps:
        #  1) create a log entry, this shouldn't happen to often, helps to track down other effects
        #  2) determine the latest timestamp from disk
        #  3) load folder hierarchy
        #  3) prepare pipeline
        #  4) cleanup redis -> pipeline
        #  5) compute new config -> pipeline
        #  7) execute pipeline
        # Note: Locking? Pipeline is an atomic operation

        logger.info("Creating wato folder cache")
        pipeline = self._client.pipeline()
        self._add_redis_cleanup_to_pipeline(pipeline)
        self._add_all_folder_details_to_pipeline(pipeline, all_folders)
        self._add_last_folder_update_to_pipeline(pipeline, update_timestamp)
        pipeline.execute()

    def _add_redis_cleanup_to_pipeline(self, pipeline: Pipeline) -> None:
        delete_keys = self._client.register_script(
            """
            local cursor = 0;
            redis.call("DEL", "wato:folder_list");
            redis.call("DEL", "wato:folder_list:last_update");
            repeat
                local result = redis.call("SCAN", cursor, "MATCH", "wato:folders:*", "COUNT", 100000);
                cursor = tonumber(result[1]);
                local data = result[2];
                for i=1, #data do
                    redis.call("DEL", data[i]);
                end
            until cursor == 0;
        """
        )
        delete_keys(client=pipeline)

    def _add_all_folder_details_to_pipeline(
        self, pipeline: Pipeline, all_folders: Mapping[PathWithoutSlash, Folder]
    ) -> None:
        folder_groups = _get_permitted_groups_of_all_folders(all_folders)
        folder_list_entries = []
        for folder_path, folder in all_folders.items():
            folder_list_entries.append(f"{folder_path}/")
            self._add_folder_details_to_pipeline(
                pipeline,
                folder_path,
                folder.num_hosts(),
                folder.title(),
                "/".join(str(p) for p in folder.title_path_without_root()),
                folder_groups[folder_path].actual_groups,
            )
        pipeline.sadd("wato:folder_list", *folder_list_entries)

    def _add_folder_details_to_pipeline(
        self,
        pipeline: Pipeline,
        path: PathWithoutSlash,
        num_hosts: int,
        title: str,
        title_path_without_root: str,
        permitted_contact_groups: set[_ContactgroupName],
    ) -> None:
        folder_key = f"wato:folders:{path}/"
        mapping: dict[FieldT, EncodableT] = {
            "num_hosts": num_hosts,
            "title": title,
            "title_path_without_root": title_path_without_root,
            "permitted_contact_groups": ",".join(permitted_contact_groups),
        }
        pipeline.hset(folder_key, mapping=mapping)

    def _add_last_folder_update_to_pipeline(self, pipeline: Pipeline, timestamp: str) -> None:
        pipeline.set("wato:folder_list:last_update", timestamp)

    def num_hosts_recursively_lua(
        self,
        path_with_slash: PathWithSlash,
        *,
        skip_permission_checks: bool,
        user_contact_groups: set[str],
    ) -> int:
        """Returns the number of hosts in subfolder, excluding hosts not visible to the current user"""
        recursive_hosts = self._client.register_script(
            """
            local cursor = 0;
            local values = {}
            repeat
                local result = redis.call("SSCAN", "wato:folder_list", cursor, "MATCH", KEYS[1], "COUNT", 100000)
                cursor = tonumber(result[1])
                local data = result[2]
                for i=1, #data do
                    for i, v in ipairs(redis.call("HMGET", "wato:folders:" .. data[i], ARGV[1], ARGV[2])) do
                        table.insert(values, v)
                    end
                end
            until cursor == 0;
            return values;
        """
        )

        pipeline = self._client.pipeline()
        # For the root folder path_with_slash == "/", yet for first level subfolders path_with_slash
        # does not start with a slash, e.g. "subfolder/", "subfolder/subsubfolder/".
        # To gather all subfolders in case of the root folder we need to set ["*"] as keys here.
        keys = [f"{path_with_slash}*"] if path_with_slash != "/" else ["*"]
        args = ["permitted_contact_groups", "num_hosts"]
        recursive_hosts(keys=keys, args=args, client=pipeline)
        results = pipeline.execute()

        total_hosts = 0
        if not results:
            return total_hosts

        if skip_permission_checks:
            return sum(map(int, results[0][1::2]))

        def pairwise(iterable: Iterable[str]) -> Iterator[tuple[str, str]]:
            """s -> (s0,s1), (s2,s3), (s4, s5), ..."""
            a = iter(iterable)
            return zip(a, a)

        for folder_cgs, num_hosts in pairwise(results[0]):
            cgs = set(folder_cgs.split(","))
            if user_contact_groups.intersection(cgs):
                total_hosts += int(num_hosts)

        return total_hosts

    def _cache_integrity_ok(self) -> bool:
        return self._get_latest_timestamps_from_disk()[-1] == self._get_last_update_from_redis()

    def _partial_data_update_possible(self, allowed_timestamps: list[str]) -> bool:
        """Checks whether a partial update is possible at all
        It is important that the in memory cache does not deviate from the data on disk.
        The fasted way to accomplish this (with a sufficient reliability) is to compare
        the latest changed timestamps from disk with
         - the latest known timestamp of the cache itself
         - the allowed timestamps, which reflect the file timestamps of the latest changed
           host/folder/rule files

        For example. Every time a .wato file is updated, the timestamp of the .wato file and its
        folder updates. To check whether a partial update is possible
        - Determine allowed_timestamps (.wato + folder)
        - Get last_update from redis
        - Get the latest few timestamps from disk and removed the allowed_timestamps from them
        - The remaining newest timestamp must be equal or older than the last update from redis
              If this condition is true, a partial update is possible since there were no
              unobserved changes, again -> with a sufficient reliability.
        """

        remaining_timestamps = [
            x for x in self._get_latest_timestamps_from_disk() if x not in allowed_timestamps
        ]

        return (
            not remaining_timestamps
            or remaining_timestamps[-1] <= self._get_last_update_from_redis()
        )

    def _get_allowed_folder_timestamps(self, folder: Folder) -> list[str]:
        wato_info_path = folder.wato_info_path()
        return sorted(
            [
                self._timestamp_to_fixed_precision_str(os.stat(wato_info_path).st_mtime),
                self._timestamp_to_fixed_precision_str(
                    os.stat(os.path.dirname(wato_info_path)).st_mtime
                ),
            ]
        )

    def folder_updated(self, filesystem_path: str) -> None:
        try:
            folder_timestamp = self._timestamp_to_fixed_precision_str(
                os.stat(filesystem_path).st_mtime
            )
        except FileNotFoundError:
            return

        pipeline = self._client.pipeline()
        self._add_last_folder_update_to_pipeline(pipeline, folder_timestamp)
        pipeline.execute()

    def save_folder_info(
        self,
        folder: Folder,
    ) -> None:
        allowed_timestamps = self._get_allowed_folder_timestamps(folder)
        if not self._partial_data_update_possible(allowed_timestamps):
            # Something unexpected was modified in the meantime, rewrite cache
            self._create_cache_from_scratch(*self._get_latest_timestamp_and_folders())

        pipeline = self._client.pipeline()
        self._add_folder_details_to_pipeline(
            pipeline,
            folder.path(),
            folder.num_hosts(),
            folder.title(),
            "/".join(str(p) for p in folder.title_path_without_root()),
            folder.groups()[0],
        )
        pipeline.sadd("wato:folder_list", f"{folder.path()}/")
        self._add_last_folder_update_to_pipeline(pipeline, allowed_timestamps[-1])
        pipeline.execute()

    def _timestamp_to_fixed_precision_str(self, timestamp: float) -> str:
        return "%.5f" % timestamp

    def _get_latest_timestamps_from_disk(self) -> _WATOFolderScanTimestamps:
        """Note: We are using the find command from the command line since it is considerable
        faster than any python implementation. For example 9k files:
        Path.glob             -> 1.12 seconds
        os.walk               -> 0.34 seconds
        find (+spawn process) -> 0.14 seconds
        """
        result = subprocess.run(  # noqa: S602
            f"find {BaseConfigurationMKFiles.from_omd_root(cmk.utils.paths.omd_root).conf_d / 'wato'} -type d -printf '%T@\n' -o -name .wato -printf '%T@\n' | sort -n | tail -6 | uniq",
            shell=True,
            capture_output=True,
            check=True,
            encoding="utf-8",
        )
        try:
            return _WATOFolderScanTimestamps(
                self._timestamp_to_fixed_precision_str(float(x))
                for x in result.stdout.split("\n")
                if x
            )
        except ValueError:
            fixed_zero = self._timestamp_to_fixed_precision_str(0.0)
            return _WATOFolderScanTimestamps([fixed_zero] * 3)

    def _get_last_update_from_redis(self) -> str:
        try:
            if (value := self._client.get("wato:folder_list:last_update")) is not None:
                assert not isinstance(value, Awaitable)
                # NOTE: We always have decode_responses=True, but redis' typing is too weak to reflect
                # that: It assumes a bytes|str here.
                assert isinstance(value, str)
                return value
        except ValueError:
            pass
        return self._timestamp_to_fixed_precision_str(0.0)


def _get_fully_loaded_wato_folders(
    tree: FolderTree,
) -> Mapping[PathWithoutSlash, Folder]:
    wato_folders: dict[PathWithoutSlash, Folder] = {}
    Folder.load(tree=tree, name="", parent_folder=None).add_to_dictionary(wato_folders)
    return wato_folders


class WATOFolderCache(Protocol):
    """Cache of metadata about the Setup folder hierarchy.

    Which implementation is used is decided once when the FolderTree is
    created (see _make_folder_cache()). Query methods return None when no
    cached answer is available; callers fall back to computing the answer
    from the folder tree on disk.
    """

    @property
    def enabled(self) -> bool:
        """Whether this cache actually caches anything"""

    def all_folders(self) -> Mapping[PathWithoutSlash, Folder] | None: ...

    def folder_metadata(self, path: PathWithoutSlash) -> FolderMetaData | None: ...

    def num_hosts_recursively(
        self, path_with_slash: PathWithSlash, acting_user: LoggedInUser
    ) -> int | None: ...

    def choices_for_moving(
        self, path: PathWithoutSlash, move_type: _MoveType, acting_user: LoggedInUser
    ) -> list[Choice] | None: ...

    def recursive_subfolders_for_path(
        self, path: PathWithSlash
    ) -> Sequence[PathWithSlash] | None: ...

    def folder_updated(self, filesystem_path: str) -> None: ...

    def save_folder_info(self, folder: Folder) -> None: ...

    def invalidate(self) -> None:
        """Drop cached data, e.g. after the folder hierarchy changed"""

    def reset(self) -> None:
        """Drop the entire cache state, including the redis connection"""


class NullFolderCache:
    """Used when redis is not available: all queries miss, all updates are no-ops"""

    enabled = False

    def all_folders(self) -> Mapping[PathWithoutSlash, Folder] | None:
        return None

    def folder_metadata(self, path: PathWithoutSlash) -> FolderMetaData | None:  # noqa: ARG002
        return None

    def num_hosts_recursively(
        self,
        path_with_slash: PathWithSlash,  # noqa: ARG002
        acting_user: LoggedInUser,  # noqa: ARG002
    ) -> int | None:
        return None

    def choices_for_moving(
        self,
        path: PathWithoutSlash,  # noqa: ARG002
        move_type: _MoveType,  # noqa: ARG002
        acting_user: LoggedInUser,  # noqa: ARG002
    ) -> list[Choice] | None:
        return None

    def recursive_subfolders_for_path(self, path: PathWithSlash) -> Sequence[PathWithSlash] | None:  # noqa: ARG002
        return None

    def folder_updated(self, filesystem_path: str) -> None:
        pass

    def save_folder_info(self, folder: Folder) -> None:
        pass

    def invalidate(self) -> None:
        pass

    def reset(self) -> None:
        pass


def _degrade_to_cache_miss[**P, T](
    query: Callable[Concatenate[RedisFolderCache, P], T],
) -> Callable[Concatenate[RedisFolderCache, P], T | None]:
    """Turn an unusable redis into a cache miss

    We observed the following failures in the system level test environments:

    1. Redis being restarted while the site is running. Two cases observed:
        a) "omd reload" does not execute a graceful reload of redis but stop/start
        b) MKP changes reload redis, the ui-job-scheduler and the automation helper concurrently

    2. Redis is up but does not answer within the five second socket timeout
        redis-py defaults to, because another client keeps the single threaded
        server busy.

    Since the Redis cache is mainly used to improve the performance, answer the query like
    NullFolderCache does and let the caller compute the answer from disk.

    This silent fallback behaves the same as if redis was not available at the start of the
    request handling (_make_folder_cache). So this seems to be fine for now.

    However, such a silent fallback is a bit dangerous, because it can hide problems with the redis
    server and lead to a degraded performance. So we log a warning to make the problem visible.

    The helper is dropped so that the next query reconnects and, if redis is
    usable again, repopulates the cache.
    """

    @wraps(query)
    def wrapper(self: RedisFolderCache, /, *args: P.args, **kwargs: P.kwargs) -> T | None:
        try:
            return query(self, *args, **kwargs)
        except (RedisConnectionError, RedisTimeoutError) as e:
            logger.warning(
                "Redis is not usable (%(error)s). Computing folder information from disk",
                {"error": e},
            )
            self.reset()
            return None

    return wrapper


class RedisFolderCache:
    """Answers folder hierarchy queries from the redis cache

    The redis state itself is managed by _RedisHelper, which is created on
    first use since constructing it may build the whole cache from disk.
    """

    enabled = True

    def __init__(self, tree: FolderTree, client: Redis) -> None:
        self._tree = tree
        self._client = client
        self._helper: _RedisHelper | None = None

    @property
    def _redis(self) -> _RedisHelper:
        if self._helper is None:
            self._helper = _RedisHelper(self._tree, self._client)
        return self._helper

    @_degrade_to_cache_miss
    def all_folders(self) -> Mapping[PathWithoutSlash, Folder] | None:
        if (loaded_folders := self._redis.loaded_wato_folders) is not None:
            # Folders were already completely loaded during cache generation -> use these
            return loaded_folders
        # Provide a dict where the values are generated on demand
        return WATOFoldersOnDemand(
            self._tree, {x.rstrip("/"): None for x in self._redis.folder_paths}
        )

    @_degrade_to_cache_miss
    def folder_metadata(self, path: PathWithoutSlash) -> FolderMetaData | None:
        return self._redis.folder_metadata(path)

    @_degrade_to_cache_miss
    def num_hosts_recursively(
        self, path_with_slash: PathWithSlash, acting_user: LoggedInUser
    ) -> int | None:
        return self._redis.num_hosts_recursively_lua(
            path_with_slash,
            skip_permission_checks=(
                acting_user.may("wato.see_all_folders")
                or not self._tree.config.wato_hide_folders_without_read_permissions
            ),
            user_contact_groups=self._contact_groups_of(acting_user),
        )

    @_degrade_to_cache_miss
    def choices_for_moving(
        self, path: PathWithoutSlash, move_type: _MoveType, acting_user: LoggedInUser
    ) -> list[Choice] | None:
        return self._redis.choices_for_moving(
            path,
            move_type,
            may_see_all_folders=acting_user.may("wato.all_folders"),
            user_contact_groups=self._contact_groups_of(acting_user),
        )

    @staticmethod
    def _contact_groups_of(acting_user: LoggedInUser) -> set[str]:
        if acting_user.id is None:
            return set()
        return set(userdb.contactgroups_of_user(acting_user.id))

    @_degrade_to_cache_miss
    def recursive_subfolders_for_path(self, path: PathWithSlash) -> Sequence[PathWithSlash] | None:
        return self._redis.recursive_subfolders_for_path(path)

    @_degrade_to_cache_miss
    def folder_updated(self, filesystem_path: str) -> None:
        self._redis.folder_updated(filesystem_path)

    @_degrade_to_cache_miss
    def save_folder_info(self, folder: Folder) -> None:
        self._redis.save_folder_info(folder)

    def invalidate(self) -> None:
        if self._helper is not None:
            self._helper.clear_cached_folders()

    def reset(self) -> None:
        self._helper = None


def _make_folder_cache(tree: FolderTree) -> WATOFolderCache:
    """Decide once per FolderTree whether the redis cache can be used

    Redis can't be used in certain scenarios, e.g. when the redis server is
    not running during cmk_update_config.py. In these cases all cache queries
    miss and the callers compute their answers from disk.

    This is only a fast path for a redis that is already known to be down. A
    redis dying later on is handled per query, see _degrade_to_cache_miss().
    """
    if not redis_enabled():
        return NullFolderCache()
    client = get_redis_client()
    if not redis_server_reachable(client):
        return NullFolderCache()
    return RedisFolderCache(tree, client)


class ABCWATOInfoStorage:
    def read(self, file_path: Path) -> WATOFolderInfo | None:
        raise NotImplementedError

    def write(self, file_path: Path, data: WATOFolderInfo) -> None:
        raise NotImplementedError


class StandardWATOInfoStorage(ABCWATOInfoStorage):
    @override
    def read(self, file_path: Path) -> WATOFolderInfo:
        return store.load_object_from_file(file_path, default={}, debug=False)

    @override
    def write(self, file_path: Path, data: WATOFolderInfo) -> None:
        store.save_object_to_file(file_path, data)


class _PickleWATOInfoStorage(ABCWATOInfoStorage):
    @override
    def read(self, file_path: Path) -> WATOFolderInfo | None:
        pickle_path = self._add_suffix(file_path)
        if not self._file_valid(pickle_path, file_path):
            return None
        return fileio.ObjectStore(
            pickle_path, serializer=fileio.PickleSerializer[WATOFolderInfo]()
        ).read_obj(default={}, debug=False)

    def _file_valid(self, pickle_path: Path, file_path: Path) -> bool:
        # The experimental file must not be older than the corresponding .wato
        # The file is also invalid if it or the matching .wato file does not exist. The folder
        # may be deleted concurrently, so do not check for existence before calling stat().
        try:
            return file_path.stat().st_mtime <= pickle_path.stat().st_mtime
        except FileNotFoundError:
            return False

    @override
    def write(self, file_path: Path, data: WATOFolderInfo) -> None:
        pickle_store = fileio.ObjectStore(
            self._add_suffix(file_path),
            serializer=fileio.PickleSerializer[WATOFolderInfo](),
        )
        with pickle_store.locked():
            pickle_store.write_obj(data)

    def _add_suffix(self, path: Path) -> Path:
        return path.with_suffix(StorageFormat.PICKLE.extension())


class _WATOInfoStorageManager:
    """Handles read/write operations for the .wato file"""

    def __init__(self) -> None:
        self._write_storages = [StandardWATOInfoStorage(), _PickleWATOInfoStorage()]
        self._read_storages = list(reversed(self._write_storages))

    @property
    def write_storages(self) -> list[ABCWATOInfoStorage]:
        return self._write_storages

    def read(self, store_file: Path) -> WATOFolderInfo:
        for storage in self._read_storages:
            if (storage_data := storage.read(store_file)) is not None:
                return storage_data
        return {}

    def write(self, store_file: Path, data: WATOFolderInfo) -> None:
        for storage in self._write_storages:
            storage.write(store_file, data)


class EffectiveAttributes:
    """A memoized access to the effective attributes of hosts and folders"""

    def __init__(self, compute_attributes: Callable[[], HostAttributes]) -> None:
        self._compute_attributes = compute_attributes
        self._effective_attributes: HostAttributes | None = None

    # Built this way to stay compatible with the former API.
    # Might be cleaned up in a follow up action.
    def __call__(self) -> HostAttributes:
        if self._effective_attributes is None:
            self._effective_attributes = self._compute_attributes()
        # Would be nice if we could avoid the copies here. But we would need stricter typing to be
        # sure the cached data is not modified by the call sites.
        return self._effective_attributes.copy()

    def drop_caches(self) -> None:
        self._effective_attributes = None


def rename_host_in_list(thelist: list[str], oldname: str, newname: str) -> bool:
    """Replace occurrences of *oldname* with *newname* (also for negated entries).

    Returns True if at least one replacement was made."""
    did_rename = False
    for nr, element in enumerate(thelist):
        if element == oldname:
            thelist[nr] = newname
            did_rename = True
        elif element == f"!{oldname}":
            thelist[nr] = f"!{newname}"
            did_rename = True
    return did_rename


def find_available_folder_name(candidate: str, parent: Folder) -> str:
    basename = _normalize_folder_name(candidate)
    c = 1
    name = basename
    while True:
        if parent.subfolder(name) is None:
            break
        c += 1
        name = "%s-%d" % (basename, c)
    return name


def _normalize_folder_name(name: str) -> str:
    """Transform the `name` to a filesystem friendly one.

    >>> _normalize_folder_name("abc")
    'abc'
    >>> _normalize_folder_name("Äbc")
    'aebc'
    >>> _normalize_folder_name("../Äbc")
    '___aebc'
    """
    converted = ""
    for c in name.lower():
        if c == "ä":
            converted += "ae"
        elif c == "ö":
            converted += "oe"
        elif c == "ü":
            converted += "ue"
        elif c == "ß":
            converted += "ss"
        elif c in "abcdefghijklmnopqrstuvwxyz0123456789-_":
            converted += c
        else:
            converted += "_"
    return converted


def _folder_breadcrumb(folder: Folder | SearchFolder) -> Breadcrumb:
    breadcrumb = Breadcrumb()

    for this_folder in parent_folder_chain(folder) + [folder]:
        breadcrumb.append(
            BreadcrumbItem(
                title=this_folder.title(),
                url=this_folder.url(),
                id=this_folder.id() if isinstance(this_folder, Folder) else None,
            )
        )

    return breadcrumb


def update_metadata(
    attributes: HostAttributes,
    created_by: UserId | None = None,
) -> HostAttributes:
    """Update meta_data timestamps and set created_by if provided.

    Args:
        attributes: The attributes dictionary
        created_by: The user or script which created this object.

    Returns:
        The updated 'attributes' dictionary.

    Examples:

        >>> res = update_metadata(HostAttributes(meta_data=MetaData(updated_at=123)), created_by=UserId('Dog'))
        >>> assert res['meta_data']['created_by'] == 'Dog'
        >>> assert res['meta_data']['created_at'] == 123
        >>> assert 123 < res['meta_data']['updated_at'] <= time.time()

    Notes:

        New in 1.6:
            'meta_data' struct added.
        New in 1.7:
            Key 'updated_at' in 'meta_data' added for use in the REST API.

    """
    attributes = attributes.copy()
    meta_data = attributes.setdefault("meta_data", MetaData())
    now_ = time.time()
    meta_data.setdefault("created_at", meta_data.get("updated_at", now_))
    # NOTE: Something here is screwed up regarding None... :-/
    # if created_by is not None:
    meta_data.setdefault("created_by", created_by)
    meta_data["updated_at"] = now_
    return attributes


class WATOHosts(TypedDict):
    locked: bool
    host_attributes: Mapping[HostName, HostAttributes]
    all_hosts: list[HostName]
    clusters: dict[HostName, list[HostName]]


def _wato_folders_factory(tree: FolderTree) -> Mapping[PathWithoutSlash, Folder]:
    if (cached_folders := tree.cache.all_folders()) is not None:
        return cached_folders
    return _get_fully_loaded_wato_folders(tree)


def _core_settings_hosts_to_update(hostnames: Sequence[HostName]) -> DomainSettings:
    return {CORE_DOMAIN: generate_hosts_to_update_settings(hostnames)}


# A relation is stored on both hosts: each of the two holds a row naming the other. Every path
# that writes one therefore writes two hosts, and the helpers below are what those paths share -
# plan what the counterparts have to say, refuse it before anything is touched, apply it, and
# drop the other half again when a host goes away. The counterpart may well live on a remote
# site: relations are resolved across all sites centrally at activation time (see
# cmk.gui.watolib.host_relations_export), so it has to be activated along with the host that was
# edited, or the reverse relation only appears once it happens to get activated itself.


def _relation_counterpart_hosts(tree: FolderTree, *relations_values: object) -> list[Host]:
    """Existing hosts referenced by the given manual-relations attribute values.

    Several values may be passed (e.g. the attribute before and after an edit) to collect their
    union, so that a removed link still refreshes its former counterpart.
    """
    referenced: set[HostName] = set()
    for value in relations_values:
        referenced |= referenced_host_names(relations_or_empty(value))
    return [host for name in referenced if (host := tree.host(name)) is not None]


class MirrorEntry(NamedTuple):
    """Exactly the rows a counterpart must hold about the host being saved.

    An empty ``links`` means it must hold none - the relation is gone. ``changed`` says whether
    this save changes the pair or only re-states it.
    """

    links: Sequence[RelationLink]
    changed: bool

    @property
    def from_primary(self) -> bool:
        """Whether the host being saved holds the primary half of every link of the pair.

        Only then does a save that leaves the pair alone settle the counterpart: a copy must not
        write back the half it was copied from (see :func:`is_primary_direction`). A pair holding
        both ends of different kinds is settled from neither side, only by changing it.
        """
        return all(
            is_primary_direction(reverse_direction(link["direction"])) for link in self.links
        )


RelationMirror = Mapping[HostName, MirrorEntry]


def plan_relation_mirror(
    host_name: HostName, before: Sequence[RelationLink], after: Sequence[RelationLink]
) -> RelationMirror:
    """What the counterparts of ``host_name`` have to say about it, given it now stores ``after``.

    Stated per counterpart as the full truth about that pair, not as a diff: whatever a
    counterpart held about this host is replaced by what this save says. That is what makes a
    flipped direction one write instead of an added second row, and what makes two people editing the
    same relation converge - the later save re-states the whole pair, so the last writer decides
    what it says and both halves agree.

    Every pair the host names is planned, also the ones this save leaves alone: a save of the
    host holding the primary half is what settles a half that went missing or contradicts it.
    Whether a counterpart may stand
    between the user and saving the host depends on whether the save changes that pair, see
    :func:`_need_relation_mirror`.

    A link naming the host itself is no pair at all - mirroring it would edit the host a second
    time, from inside its own save.
    """
    stored = _links_per_counterpart(before, host_name)
    wanted = _links_per_counterpart(after, host_name)
    return {
        other: MirrorEntry(
            links=[
                {"kind": kind_id, "direction": reverse_direction(direction), "host": host_name}
                for kind_id, direction in wanted.get(other, ())
            ],
            changed=stored.get(other) != wanted.get(other),
        )
        for other in {**stored, **wanted}
    }


def _links_per_counterpart(
    links: Sequence[RelationLink], owner: HostName
) -> dict[HostName, list[tuple[str, RelationDirection]]]:
    """What ``owner`` says about each host it links to, comparable between two values."""
    grouped: dict[HostName, list[tuple[str, RelationDirection]]] = {}
    for link in links:
        if link["host"] != owner:
            grouped.setdefault(link["host"], []).append((link["kind"], link["direction"]))
    return {other: sorted(ends) for other, ends in grouped.items()}


def need_writable_folders(folders: Iterable[Folder], *, acting_user: LoggedInUser) -> None:
    """Refuse before the first write if any folder would refuse during it.

    ``Folder.save_hosts()`` re-checks the folder's own write permission and host lock, and a
    folder's contact groups are not a host's. Without this, a counterpart can pass every check of
    ``Host.apply_edit()`` and still raise halfway through the loop - with the host being edited
    already on disk and its counterpart not.

    Ask before mutating, not only before saving: ``Host.set_relations_about()`` edits the host in
    memory, and a folder refusing the write afterwards leaves it without a row that its
    "hosts.mk" still has - to be written by whoever saves that folder next in the same request.
    """
    for folder in folders:
        folder.need_unlocked_hosts()
        folder.permissions.need_permission("write", acting_user)


def relation_mirror_folders(
    hosts: Iterable[Host], *, acting_user: LoggedInUser
) -> Mapping[PathWithoutSlash, Folder]:
    """The "hosts.mk" files a mirror has to be written to, refused now if one would refuse later.

    One entry per file: a host and its counterpart may share a folder. Keying by path is only
    safe because every host here was resolved through :func:`counterpart_resolver`, which hands
    out one instance per folder - see the note there on what two instances of the same folder do
    to a write.
    """
    folders = {host.folder().path(): host.folder() for host in hosts}
    need_writable_folders(folders.values(), acting_user=acting_user)
    return folders


def counterpart_resolver(folder: Folder) -> Callable[[HostName], Host | None]:
    """Look a counterpart up through ``folder`` first, then through the whole tree.

    Not just ``FolderTree.host()``: that resolves through the tree's folder cache, which can hold
    a *different instance* of the very folder the caller is about to save (see the note in
    ``FolderTree.invalidate_caches()``). Mutating the counterpart on that other instance and then
    saving this one silently drops the write.
    """

    def resolve(host_name: HostName) -> Host | None:
        if (own := folder.host(host_name)) is not None:
            return own
        return folder.tree.host(host_name)

    return resolve


def host_url_resolver(tree: FolderTree, user: LoggedInUser) -> Callable[[HostName], str | None]:
    """Look a host named elsewhere up and say where its properties are, or ``None``.

    Resolved through the lookup cache alone: a caller naming hosts once per row of a folder must
    not risk a recursive scan of the whole tree per name. A name the cache has not caught up with
    stays unlinked rather than holding the page up.
    """

    def url(host_name: HostName) -> str | None:
        if (host := tree.host_cached(host_name)) is None:
            return None
        return host.edit_url() if host.permissions.may("read", user) else None

    return url


@contextmanager
def _refusal_of(
    counterpart: HostName,
    about: HostName,
    *,
    optional: bool = False,
    dropping: bool = False,
    visible: bool = True,
) -> Iterator[None]:
    """Say a counterpart's refusal in terms of the host the user is actually saving.

    An ``optional`` write is one whose counterpart may keep its row: the save only settles a pair
    it does not change (see :func:`_need_relation_mirror`), or the row names a host that is being
    deleted (see :func:`_drop_relations_to`). Such a refusal is only logged.

    ``dropping`` says the write would have removed the counterpart's row rather than set it, and
    only picks what the refusal tells the user to do about it.

    A counterpart the user may not see is refused without the reason, which names its folder and
    contact groups. Only dropping a relation gets that far: establishing one is refused before.
    """
    try:
        yield
    except (MKAuthException, MKUserError) as exc:
        if optional:
            logger.warning(
                "Left the relations of host %(host)r to %(about)r unchanged: %(reason)s",
                {"host": counterpart, "about": about, "reason": exc},
            )
            return
        if not visible:
            message = _(
                "The relation concerns '%(host)s' as well, which you cannot edit. "
                "Keep the relation to save this host."
            )
        elif isinstance(exc, MKAuthException):
            message = (
                _(
                    "The relation concerns '%(host)s' as well, which you cannot edit: "
                    "%(reason)s Keep the relation to save this host."
                )
                if dropping
                else _(
                    "The relation concerns '%(host)s' as well, which you cannot edit: "
                    "%(reason)s Leave the relation out to save this host."
                )
            )
        else:
            message = (
                _("The relation cannot be removed from '%(host)s': %(reason)s")
                if dropping
                else _("The relation cannot be stored on '%(host)s': %(reason)s")
            )
        raise MKUserError(None, message % {"host": counterpart, "reason": exc}) from exc


def need_relatable(site_id: SiteId, counterpart: Host) -> None:
    """Let the ``host_relation`` validators refuse a relation between the hosts of these two
    sites."""
    folder = counterpart.folder()
    for validate in folder.validators.host_relation:
        validate(site_id, counterpart.site_id(), SiteConfigurations(folder.tree.config.sites))


def _need_edit_accepted(host: Host, attributes: HostAttributes) -> None:
    """Let the ``edit_host`` validators refuse ``host`` being edited to ``attributes``."""
    folder = host.folder()
    for validate in folder.validators.edit_host:
        validate(
            folder.site_id(), host.name(), attributes, SiteConfigurations(folder.tree.config.sites)
        )


def _need_relatable_from(
    site_id: SiteId, hosts: Iterable[Host], resolve_host: Callable[[HostName], Host | None]
) -> set[SiteId]:
    """Let the ``host_relation`` validators refuse a relation ``hosts`` keep once they are
    monitored on ``site_id``.

    A counterpart among ``hosts`` moves along, so that relation stays on one site.

    Returns the sites of the counterparts that stay behind: the exported relation names the site
    of the related host, so theirs have to be activated along with the hosts that change it.
    """
    hosts = list(hosts)
    moving = {host.name() for host in hosts}
    counterpart_sites: set[SiteId] = set()
    for host in hosts:
        counterpart_sites |= _need_links_relatable(
            site_id,
            relations_or_empty(host.attributes.get("relations", [])),
            resolve_host,
            moving=moving,
        )
    return counterpart_sites


def _need_links_relatable(
    site_id: SiteId,
    links: Sequence[RelationLink],
    resolve_host: Callable[[HostName], Host | None],
    *,
    moving: Container[HostName] = (),
) -> set[SiteId]:
    """Let the ``host_relation`` validators refuse the relations ``links`` name once their host
    is monitored on ``site_id``. Counterparts in ``moving`` move along and are skipped.

    Returns the sites of the counterparts asked about.
    """
    counterpart_sites: set[SiteId] = set()
    for other in referenced_host_names(links):
        if other not in moving and (counterpart := resolve_host(other)) is not None:
            need_relatable(site_id, counterpart)
            counterpart_sites.add(counterpart.site_id())
    return counterpart_sites


def _inheriting_hosts_below(folder: Folder) -> Iterator[Host]:
    """The hosts that follow ``folder`` to another site: those naming no site on their way up."""
    yield from (host for host in folder.hosts().values() if not host.attributes.get("site"))
    for subfolder in folder.subfolders():
        if "site" not in subfolder.attributes:
            yield from _inheriting_hosts_below(subfolder)


class _MirrorWrite(NamedTuple):
    counterpart: Host
    links: Sequence[RelationLink]
    visible: bool
    optional: bool


def _need_relation_mirror(
    resolve_host: Callable[[HostName], Host | None],
    host_name: HostName,
    mirror: RelationMirror,
    *,
    site_id: SiteId,
    acting_user: LoggedInUser,
) -> Sequence[_MirrorWrite]:
    """Refuse ``mirror`` now if any counterpart would refuse it, and say what is to be written.

    Resolving a counterpart and asking whether it already agrees does not edit it, so the folders
    that would have to be written are refused before the first host is mutated - the ordering
    :func:`need_writable_folders` explains. A counterpart that already says it is left alone, so
    re-stating a relation never needs write access to its folder.

    Dropping a relation is refused just like establishing one when the counterpart cannot be
    written. Removing only this host's half would not get rid of it: the counterpart keeps its
    own, and where that is the primary half the monitoring keeps showing the relation and its
    next save writes it back onto this one. A deleted host is the one case where
    a half may stay behind (see :func:`_drop_relations_to`) - it names a host that is gone, which
    every reader of the relations drops anyway.

    Establishing a pair needs a counterpart the user may see; a missing and a hidden one get the
    same refusal, so it does not tell which hosts exist.

    A pair the save does not change is settled on a best effort basis only: its counterpart may
    be locked, unwritable for this user or gone, and none of that may stand between the user and
    saving the host in front of them. Such a refusal is logged, and
    :func:`cmk.gui.watolib.builtin_attributes.validate_host_relations` keeps reporting the pair.
    The edition is not asked whether such a pair may exist - the host stores it already, and only
    a change of its site asks again (see :func:`_need_relatable_from`). Only the host holding the
    primary half settles such a pair (see :attr:`MirrorEntry.from_primary`).
    """
    pending: list[_MirrorWrite] = []
    for name, entry in mirror.items():
        links, changed = entry.links, entry.changed
        optional = not changed
        if optional and not entry.from_primary:
            continue
        counterpart = resolve_host(name)
        visible = counterpart is not None and counterpart.permissions.may("read", acting_user)
        if optional and not visible:
            continue
        if links and not visible:
            raise MKUserError(
                None,
                _("The related host '%(host)s' does not exist or you are not permitted to see it.")
                % {"host": name},
            )
        if counterpart is None:
            # The pair is dropped, and the host it named is gone: nothing to mirror onto.
            continue
        if links and changed:
            need_relatable(site_id, counterpart)
        if counterpart.stores_relations_about(host_name, links):
            continue
        with _refusal_of(
            counterpart.name(),
            host_name,
            optional=optional,
            dropping=not links,
            visible=visible,
        ):
            counterpart.writable_relations(links)
            counterpart.permissions.need_permission("write", acting_user)
            need_writable_folders([counterpart.folder()], acting_user=acting_user)
            # The edit_host validators do not look at relations, so the stored attributes stand
            # for the edit.
            _need_edit_accepted(counterpart, counterpart.attributes)
            pending.append(_MirrorWrite(counterpart, links, visible, optional))
    return pending


def _write_relation_mirror(
    host_name: HostName, pending: Sequence[_MirrorWrite], *, acting_user: LoggedInUser
) -> Sequence[tuple[Host, HostEditResult]]:
    applied: list[tuple[Host, HostEditResult]] = []
    for counterpart, links, visible, optional in pending:
        with _refusal_of(
            counterpart.name(), host_name, optional=optional, dropping=not links, visible=visible
        ):
            if (
                mirrored := counterpart.set_relations_about(
                    host_name, links, acting_user=acting_user
                )
            ) is not None:
                applied.append((counterpart, mirrored))
    return applied


def apply_relation_mirror(
    resolve_host: Callable[[HostName], Host | None],
    host_name: HostName,
    mirror: RelationMirror,
    *,
    site_id: SiteId,
    acting_user: LoggedInUser,
) -> Sequence[tuple[Host, HostEditResult]]:
    """Make every counterpart say what ``mirror`` says about ``host_name``, monitored on ``site_id``.

    Everything is refused before the first counterpart is edited, see :func:`_need_relation_mirror`.
    """
    return _write_relation_mirror(
        host_name,
        _need_relation_mirror(
            resolve_host, host_name, mirror, site_id=site_id, acting_user=acting_user
        ),
        acting_user=acting_user,
    )


class RelationMirrorBatch:
    """The other halves of the relations of several hosts of ``folder`` saved in one go.

    Each host is refused on its own before a counterpart is mutated for it, so a caller can leave
    a refused host out and save the rest. Counterparts are looked up among the hosts that exist
    at that point: a host created in the same batch is not one of them, so a relation to it is
    refused like one to any other host that is missing.
    """

    def __init__(self, folder: Folder, *, acting_user: LoggedInUser) -> None:
        self._folder = folder
        self._resolve_host = counterpart_resolver(folder)
        self._acting_user = acting_user
        self._pending: list[tuple[HostName, Sequence[_MirrorWrite]]] = []
        self._written: list[tuple[Host, HostEditResult, HostName]] = []
        self._folders: dict[PathWithoutSlash, Folder] = {}

    def need_created(self, host_name: HostName, attributes: HostAttributes) -> None:
        """Refuse now if a counterpart of a host about to be created would refuse."""
        self._need(
            host_name,
            (),
            relations_or_empty(attributes.get("relations", [])),
            site_id=attributes.get("site") or self._folder.site_id(),
        )

    def need_edit(self, host: Host, attributes: HostAttributes) -> None:
        """Refuse now if a counterpart would refuse ``host`` being edited to ``attributes``."""
        stored = host.attributes.get("relations", [])
        before = relations_or_empty(stored)
        after = _relations_to_store(host.name(), attributes.get("relations", []), stored)
        site_id = attributes.get("site") or host.folder().site_id()
        # What apply_edit() refuses of the host itself, so a bulk caller can fail it alone.
        if adds_links(before, after):
            host.need_relations_writable()
        if site_id != host.site_id():
            _need_links_relatable(site_id, after, self._resolve_host, moving=(host.name(),))
        self._need(host.name(), before, after, site_id=site_id)

    def _need(
        self,
        host_name: HostName,
        before: Sequence[RelationLink],
        after: Sequence[RelationLink],
        *,
        site_id: SiteId,
    ) -> None:
        self._pending.append(
            (
                host_name,
                _need_relation_mirror(
                    self._resolve_host,
                    host_name,
                    plan_relation_mirror(host_name, before, after),
                    site_id=site_id,
                    acting_user=self._acting_user,
                ),
            )
        )

    def write(self) -> None:
        """Mutate the counterparts of every host needed so far, in memory."""
        written = [
            (counterpart, mirrored, host_name)
            for host_name, pending in self._pending
            for counterpart, mirrored in _write_relation_mirror(
                host_name, pending, acting_user=self._acting_user
            )
        ]
        self._pending.clear()
        self._folders.update(
            relation_mirror_folders(
                [host for host, _mirrored, _related_to in written], acting_user=self._acting_user
            )
        )
        self._written.extend(written)

    def save(self, *, pprint_value: bool, pending_changes: PendingChanges) -> None:
        """Write the counterpart folders, once ``folder`` itself is saved.

        Every one of them has agreed to the write already. What is left is the disk saying no
        halfway through - the hosts of ``folder`` are saved by then and one counterpart may be
        written and the next not. Nothing can be rolled back here, and validate_host_relations()
        reports the halves that end up missing.
        """
        for path, folder in self._folders.items():
            if path != self._folder.path():
                folder.save_hosts(pprint_value=pprint_value, acting_user=self._acting_user)
        for counterpart, mirrored, related_to in self._written:
            counterpart.add_relation_mirror_change(
                mirrored, related_to, pending_changes=pending_changes
            )


class CheckedHostCreation:
    """Hosts of ``folder`` that Folder.check_create_hosts() accepted, created by create()."""

    def __init__(
        self,
        folder: Folder,
        validated: Sequence[tuple[HostName, HostAttributes, Sequence[HostName] | None]],
        mirror: RelationMirrorBatch,
        *,
        acting_user: LoggedInUser,
    ) -> None:
        self._folder = folder
        self._validated = validated
        self._mirror = mirror
        self._acting_user = acting_user

    def create(self, *, pprint_value: bool, pending_changes: PendingChanges) -> None:
        # create_validated_hosts() must stay a phase that cannot fail, because the configuration
        # bundles rely on that.
        self._mirror.write()
        self._folder.create_validated_hosts(
            self._validated,
            pprint_value=pprint_value,
            pending_changes=pending_changes,
            acting_user=self._acting_user,
        )
        self._mirror.save(pprint_value=pprint_value, pending_changes=pending_changes)


def _drop_relations_to(
    resolve_host: Callable[[HostName], Host | None],
    gone: Mapping[HostName, Host],
    *,
    pprint_value: bool,
    pending_changes: PendingChanges,
    skip_folder_paths: Container[PathWithoutSlash] = (),
) -> Mapping[HostName, Sequence[Host]]:
    """Remove the other half of every relation of the hosts that are going away.

    A host's own links name every host that has to be told. Unlike :func:`apply_relation_mirror`,
    this does not ask whether the user may edit the counterpart: deleting a host must neither
    fail over a relation - least of all once the host's files are already gone - nor leave a row
    naming a host that no longer exists. The cleanup therefore acts as the system, which is what
    makes a user able to delete their own host while its counterpart sits where they may not
    write.

    A lock is still a lock: a counterpart in a locked folder keeps its row - in memory as well
    as on disk - which :func:`cmk.gui.watolib.builtin_attributes.validate_host_relations` reports
    and the export drops. One held by Quick setup loses its row like any other: that stores
    nothing on it.

    Returns the counterparts of each host that exist, whether or not their row could be removed:
    the relation is gone from this side either way, so their cores have to be refreshed.

    Counterparts that are going away themselves are left alone: their row dies with their file
    and nothing has to be logged or activated about them. Each folder is written once, after all
    rows are removed - many hosts deleted at once may name hosts of the same big folder. Folders
    in ``skip_folder_paths`` are mutated but not written; the caller saves them.

    Keying the folders by path relies on :func:`counterpart_resolver`, see
    :func:`relation_mirror_folders`.
    """
    # Not the user deleting the host: they are allowed to do that, so the row naming what they
    # deleted has to go even where they could not have written it themselves.
    cleanup_user = LoggedInSuperUser()
    counterparts: dict[HostName, list[Host]] = {}
    to_save: dict[PathWithoutSlash, Folder] = {}
    edited: list[tuple[Host, HostEditResult, HostName]] = []
    for gone_host, host in gone.items():
        found: list[Host] = []
        counterparts[gone_host] = found
        links = relations_or_empty(host.attributes.get("relations", []))
        for name in dict.fromkeys(link["host"] for link in links):
            if name in gone:
                continue
            if (counterpart := resolve_host(name)) is None:
                continue
            found.append(counterpart)
            if counterpart.stores_relations_about(gone_host, ()):
                continue
            with _refusal_of(name, gone_host, optional=True):
                folder = counterpart.folder()
                writes_folder = folder.path() not in skip_folder_paths
                if writes_folder and folder.path() not in to_save:
                    need_writable_folders([folder], acting_user=cleanup_user)
                if (
                    edit := counterpart.set_relations_about(gone_host, (), acting_user=cleanup_user)
                ) is None:
                    continue
                if writes_folder:
                    to_save[folder.path()] = folder
                edited.append((counterpart, edit, gone_host))
    for folder in to_save.values():
        folder.save_hosts(pprint_value=pprint_value, acting_user=cleanup_user)
    for counterpart, edit, gone_host in edited:
        counterpart.add_relation_mirror_change(edit, gone_host, pending_changes=pending_changes)
    return counterparts


def _relations_to_store(
    owner: HostName, relations_value: object, stored_value: object = ()
) -> Sequence[RelationLink]:
    """The links to store on ``owner``, refusing a value that cannot hold.

    Checked here rather than in the attribute's ``validate_input``, which the REST API does not
    call at all: creating and editing a host are the two seams every writer passes. The
    ``validate-host`` hook is no alternative either - it only ever reports, never blocks a save.
    Returning the parsed links is what keeps creating and editing from normalizing the attribute
    differently.

    Only what the edit *introduces* is refused, against the ``stored_value`` it replaces: a
    mirrored relation re-states everything its counterpart already stores (see
    :meth:`Host.set_relations_about`), and a contradiction somebody left on that counterpart must
    not make the host the user is actually saving unsavable.
    """
    links = relations_or_user_error(relations_value)
    if conflicts := relation_conflicts(links, owner):
        stored = relation_conflicts(relations_or_empty(stored_value), owner)
        if introduced := [conflict for conflict in conflicts if conflict not in stored]:
            raise MKUserError(None, introduced[0].message())
    return links


class FolderTree:
    """Folder tree for organizing hosts in Setup"""

    def __init__(self, root_dir: str | None = None, *, config: HostsAndFoldersConfig) -> None:
        self._root_dir = _ensure_trailing_slash(root_dir if root_dir else str(wato_root_dir()))
        self.config = config
        self._all_host_attributes: dict[str, ABCHostAttribute] | None = None
        self._attribute_default_values: Mapping[str, Any] | None = None
        self.cache: WATOFolderCache = _make_folder_cache(self)
        self._folders: Mapping[PathWithoutSlash, Folder] | None = None
        self._folder_choices: Sequence[tuple[str, str]] | None = None
        self._folder_choices_fulltitle: Sequence[tuple[str, str]] | None = None

    @contextmanager
    def cache_disabled(self) -> Iterator[None]:
        """Temporarily bypass the folder cache

        Used for bulk operations which would otherwise update redis several
        thousand times instead of once; redis catches up on the next request.
        """
        saved_cache = self.cache
        self.cache = NullFolderCache()
        try:
            yield
        finally:
            self.cache = saved_cache

    @cached_property
    def wato_info_storage_manager(self) -> _WATOInfoStorageManager:
        return _WATOInfoStorageManager()

    @cached_property
    def folder_lookup_cache(self) -> FolderLookupCache:
        return FolderLookupCache(self)

    def host(self, host_name: HostName) -> Host | None:
        """Look up a host by name, falling back to a recursive scan on cache miss."""
        return self.folder_lookup_cache.get(host_name)

    def host_cached(self, host_name: HostName) -> Host | None:
        """Look up a host by name from the cache only; return None on miss."""
        return self.folder_lookup_cache.get_cached(host_name)

    def host_exists(self, host_name: HostName) -> bool:
        return self.host(host_name) is not None

    def all_hosts(self) -> dict[HostName, Host]:
        return self.root_folder().all_hosts_recursively()

    def load_host(self, host_name: HostName) -> Host:
        host = self.host(host_name)
        if host is None:
            raise MKUserError(None, "Host could not be found.", status=HTTPStatus.NOT_FOUND)
        return host

    def all_folders(self) -> Mapping[PathWithoutSlash, Folder]:
        if self._folders is None:
            self._folders = _wato_folders_factory(self)
        return self._folders

    def folder_choices(self, acting_user: LoggedInUser) -> Sequence[tuple[str, str]]:
        if self._folder_choices is None:
            self._folder_choices = self.root_folder().recursive_subfolder_choices(
                pretty=True, acting_user=acting_user
            )
        return self._folder_choices

    def folder_choices_fulltitle(self, acting_user: LoggedInUser) -> Sequence[tuple[str, str]]:
        if self._folder_choices_fulltitle is None:
            self._folder_choices_fulltitle = self.root_folder().recursive_subfolder_choices(
                pretty=False, acting_user=acting_user
            )
        return self._folder_choices_fulltitle

    def folder(self, folder_path: PathWithoutSlash) -> Folder:
        if folder_path in (folders := self.all_folders()):
            return folders[folder_path]
        raise MKGeneralException("No Setup folder %s." % folder_path)

    def create_missing_folders(
        self,
        folder_path: PathWithoutSlash,
        *,
        pprint_value: bool,
        pending_changes: PendingChanges,
        acting_user: LoggedInUser,
    ) -> None:
        folder = self.root_folder()
        for subfolder_name in FolderTree._split_folder_path(folder_path):
            if (existing_folder := folder.subfolder(subfolder_name)) is None:
                folder = folder.create_subfolder(
                    subfolder_name,
                    subfolder_name,
                    {},
                    pprint_value=pprint_value,
                    pending_changes=pending_changes,
                    acting_user=acting_user,
                )
            else:
                folder = existing_folder

    @staticmethod
    def _split_folder_path(folder_path: PathWithoutSlash) -> Iterable[str]:
        if not folder_path:
            return []
        return folder_path.split("/")

    def folder_exists(self, folder_path: str) -> bool:
        # We need the slash '/' here
        if regex(r"^[%s/]*$" % WATO_FOLDER_PATH_NAME_CHARS).match(folder_path) is None:
            raise MKUserError("folder", "Folder name is not valid.")
        return os.path.exists(self._root_dir + folder_path)

    def root_folder(self) -> Folder:
        return self.folder("")

    def invalidate_caches(self) -> None:
        # Attention: This will not invalidate all folder caches. (CMK-19211)
        # You might have some references in your code which are not part of the
        # root_folder() hierarchy since the root folder python object is
        # regenerated after calling this method (since we are dropping
        # "wato_folders"), losing all references to its subfolders. This leads
        # to the recursive .drop_caches missing them them.
        self.root_folder().drop_caches()
        self.cache.invalidate()
        self._folders = None
        self._folder_choices = None
        self._folder_choices_fulltitle = None
        self._all_host_attributes = None
        self._attribute_default_values = None
        with suppress(AttributeError):
            del self.folder_lookup_cache

    def reset_cache(self) -> None:
        self.cache.reset()

    def all_host_attributes(self) -> dict[str, ABCHostAttribute]:
        if self._all_host_attributes is None:
            self._all_host_attributes = all_host_attributes(
                self.config.wato_host_attrs, self.config.tags.get_tag_groups_by_topic()
            )
        return self._all_host_attributes

    def attribute_default_values(self) -> Mapping[str, Any]:
        """Defaults filled in for unset attributes when computing effective attributes"""
        if self._attribute_default_values is None:
            sites = SiteConfigurations(self.config.sites)
            self._attribute_default_values = {
                name: attribute.effective_default_value(sites)
                for name, attribute in self.all_host_attributes().items()
            }
        return self._attribute_default_values

    def _by_id(self, identifier: str) -> Folder:
        """Return the Folder instance of this particular identifier.

        WARNING: This is very slow, don't use it in client code.

        Args:
            identifier (str): The unique key.

        Returns:
            The Folder-instance
        """
        folders = self._mapped_by_id()
        if identifier not in folders:
            raise MKUserError(
                None, _("Folder %(identifier)s not found.") % {"identifier": identifier}
            )
        return folders[identifier]

    def _mapped_by_id(self) -> dict[str, Folder]:
        """Map all reachable folders via their uuid.uuid4() id.

        This will essentially flatten all Folders into one dictionary, yet uniquely identifiable via
        their respective ids.
        """

        def _update_mapping(_folder: Folder, _mapping: dict[str, Folder]) -> None:
            if not _folder.is_root():
                _mapping[_folder.id()] = _folder
            for _sub_folder in _folder.subfolders():
                _update_mapping(_sub_folder, _mapping)

        mapping: dict[str, Folder] = SetOnceDict()
        _update_mapping(self.root_folder(), mapping)
        return mapping

    def get_root_dir(self) -> PathWithSlash:
        return self._root_dir

    # Dangerous operation! Only use this if you have a good knowledge of the internas
    def set_root_dir(self, root_dir: str) -> None:
        self._root_dir = _ensure_trailing_slash(root_dir)


# The tree of the activation, for the config domains it activates.
ACTIVATION_FOLDER_TREE = ActivationContextKey("folder tree", FolderTree)


def make_folder_tree(config: FolderTreeConfigSource) -> FolderTree:
    return FolderTree(config=HostsAndFoldersConfig.from_config(config))


def folder_from_request(
    tree: FolderTree, var_folder: str | None = None, host_name: str | None = None
) -> Folder:
    """
    Return `Folder` that is specified by the current URL

    Optional you can specify the fetched var via calling this function.
    This is currently needed for the search that results in
    ModeEditHost._init_host() were the actual request is available (and not already was cached)
    """
    if var_folder is not None:
        try:
            folder = tree.folder(var_folder)
        except MKGeneralException as e:
            raise MKUserError("folder", "%s" % e)
    else:
        folder = tree.root_folder()
        if host_name is not None:  # find host with full scan. Expensive operation
            try:
                valid_host_name = HostName(host_name)
            except HostNameValidationError:
                return folder
            host = tree.host(valid_host_name)
            if host:
                folder = host.folder()

    return folder


def disk_or_search_folder_from_request(
    tree: FolderTree,
    var_folder: str | None = None,
    host_name: str | None = None,
    *,
    acting_user: LoggedInUser,
    request: Request,
) -> Folder | SearchFolder:
    """Return `Folder` that is specified by the current URL

    This is either by a folder
    path in the variable "folder" or by a host name in the variable "host". In the
    latter case we need to load all hosts in all folders and actively search the host.
    Another case is the host search which has the "host_search" variable set. To handle
    the later case we call search_folder_from_request() to let it decide whether
    this is a host search. This method has to return a folder in all cases.
    """
    search_folder = _search_folder_from_request(tree, acting_user, request)
    if search_folder:
        return search_folder

    return folder_from_request(tree, var_folder, host_name)


def _search_folder_from_request(
    tree: FolderTree, acting_user: LoggedInUser, request: Request
) -> SearchFolder | None:
    if request.has_var("host_search"):
        base_folder = tree.folder(request.get_str_input_mandatory("folder", ""))
        search_criteria = {
            ".name": request.var("host_search_host"),
            **collect_attributes(
                tree.all_host_attributes(),
                "host_search",
                new=False,
                validation_config=None,
                varprefix="host_search_",
            ),
        }
        return SearchFolder(
            tree,
            base_folder,
            search_criteria,
            acting_user,
            search_vars=[
                (varname, value)
                for varname, value in request.itervars()
                if varname.startswith(("host_search_", "_change"))
            ],
        )
    return None


def disk_or_search_base_folder_from_request(
    tree: FolderTree,
    var_folder: str | None = None,
    host_name: str | None = None,
    *,
    acting_user: LoggedInUser,
    request: Request,
) -> Folder:
    disk_or_search_folder = disk_or_search_folder_from_request(
        tree, var_folder, host_name, acting_user=acting_user, request=request
    )
    if isinstance(disk_or_search_folder, Folder):
        return disk_or_search_folder

    folder = disk_or_search_folder.parent()
    assert isinstance(folder, Folder)
    return folder


def _makeuri_to_wato(vars_: Sequence[HTTPVariable]) -> str:
    """Build a "wato.py" URL without depending on the request global proxy.

    This is equivalent to ``urls.makeuri_contextless(request, vars_, filename="wato.py")``,
    but does not need the request because the target file name is always known here.
    """
    if vars_:
        return "wato.py?" + urls.urlencode_vars(vars_)
    return "wato.py"


class Folder:
    """This class represents a Setup folder that contains other folders and hosts."""

    @classmethod
    def new(
        cls,
        *,
        tree: FolderTree,
        name: str,
        parent_folder: Folder,
        title: str | None = None,
        attributes: HostAttributes | None = None,
    ) -> Folder:
        return cls(
            tree=tree,
            name=name,
            parent_folder=parent_folder,
            validators=folder_validator_registry,
            folder_id=uuid.uuid4().hex,
            folder_path=(folder_path := os.path.join(parent_folder.path(), name)),
            title=title or _fallback_title(folder_path),
            attributes=update_metadata(attributes or HostAttributes()),
            locked=False,
            locked_subfolders=False,
            num_hosts=0,
            hosts={},
        )

    @classmethod
    def load(
        cls,
        *,
        tree: FolderTree,
        name: str,
        parent_folder: Folder | None,
    ) -> Folder:
        folder_path = os.path.join(parent_folder.path(), name) if parent_folder else name
        serialized = tree.wato_info_storage_manager.read(
            Path(_folder_wato_info_path(_folder_filesystem_path(tree.get_root_dir(), folder_path)))
        )

        return cls(
            tree=tree,
            name=name,
            parent_folder=parent_folder,
            validators=folder_validator_registry,
            # Cleanup this compatibility code by adding a cmk-update-config action
            folder_id=serialized["__id"] if "__id" in serialized else uuid.uuid4().hex,
            folder_path=folder_path,
            title=serialized.get("title", _fallback_title(folder_path)),
            # Need to add parsing to get rid of this suppression
            attributes=HostAttributes(serialized.get("attributes", {})),  # type: ignore[misc]
            # Can either be set to True or a string (which will be used as host lock message)
            locked=serialized.get("lock", False),
            # Can either be set to True or a string (which will be used as host lock message)
            locked_subfolders=serialized.get("lock_subfolders", False),
            num_hosts=serialized.get("num_hosts", 0),
            # Collection of loaded hosts or None (load on demand)
            hosts=None,
        )

    def __init__(
        self,
        *,
        tree: FolderTree,
        name: str,
        folder_id: str,
        folder_path: str,
        parent_folder: Folder | None,
        validators: FolderValidatorRegistry,
        title: str,
        attributes: HostAttributes,
        locked: bool,
        locked_subfolders: bool,
        num_hosts: int,
        hosts: dict[HostName, Host] | None,
    ):
        super().__init__()
        self.effective_attributes = EffectiveAttributes(self._compute_effective_attributes)
        self.permissions = PermissionChecker(self._user_needs_permission)
        self.validators = validators
        self.tree = tree
        self._name = name
        self._id = folder_id
        self._path = folder_path
        self._title = title
        self.attributes = attributes
        self._locked = locked
        self._locked_subfolders = locked_subfolders
        self._locked_hosts = False
        self._parent = parent_folder
        self._num_hosts = num_hosts
        self._hosts = hosts

        self._loaded_subfolders: dict[PathWithoutSlash, Folder] | None = None
        self._choices_for_moving_host: list[Choice] | None = None

    @property
    def _subfolders(self) -> dict[PathWithoutSlash, Folder]:
        if self._loaded_subfolders is None:
            self._loaded_subfolders = self._load_subfolders()
        return self._loaded_subfolders

    @override
    def __repr__(self) -> str:
        return f"Folder({self.path()!r}, {self._title!r})"

    def breadcrumb(self) -> Breadcrumb:
        return _folder_breadcrumb(self)

    def parent(self) -> Folder | None:
        return self._parent

    def is_transitive_parent_of(self, maybe_child: Folder) -> bool:
        if self.is_same_as(maybe_child):
            return True

        if not maybe_child.has_parent():
            return False

        if parent := maybe_child.parent():
            return self.is_transitive_parent_of(parent)

        return False

    def is_root(self) -> bool:
        return not self.has_parent()

    def _load_hosts_on_demand(self) -> None:
        if self._hosts is None:
            self._load_hosts()

    def _load_hosts(self) -> None:
        self._locked_hosts = False

        self._hosts = {}
        if (wato_hosts := self._load_wato_hosts()) is None:
            return

        # Can either be set to True or a string (which will be used as host lock message)
        self._locked_hosts = wato_hosts["locked"]

        # Build list of individual hosts
        for host_name in wato_hosts["host_attributes"]:
            # typing: Conversion to HostName shouldn't be necessary.
            host_name = HostName(host_name)
            host = self._create_host_from_variables(host_name, wato_hosts)
            self._hosts[host_name] = host

    def _create_host_from_variables(self, host_name: HostName, wato_hosts: WATOHosts) -> Host:
        cluster_nodes = wato_hosts["clusters"].get(host_name)
        return Host(self, host_name, wato_hosts["host_attributes"][host_name], cluster_nodes)

    def _load_hosts_file(self) -> HostsData | None:
        variables = get_hosts_file_variables()
        apply_hosts_file_to_object(
            Path(self.hosts_file_path_without_extension()),
            get_host_storage_loaders(StorageFormat.PICKLE),
            variables,
        )
        return variables

    def _load_wato_hosts(self) -> WATOHosts | None:
        if (variables := self._load_hosts_file()) is None:
            return None
        return WATOHosts(
            locked=variables["_lock"],
            host_attributes=variables["host_attributes"],
            all_hosts=variables["all_hosts"],
            clusters=variables["clusters"],
        )

    def save_hosts(self, *, pprint_value: bool, acting_user: LoggedInUser) -> None:
        self.need_unlocked_hosts()
        self.permissions.need_permission("write", acting_user)
        if self._hosts is not None:
            # Clean up caches of all hosts in this folder, just to be sure. We could also
            # check out all call sites of save_hosts() and partially drop the caches of
            # individual hosts to optimize this.
            for host in self._hosts.values():
                host.drop_caches()

            self._save_hosts_file(
                storage_list=self.get_storage_formatters(),
                pprint_value=pprint_value,
                acting_user_id=acting_user.id,
            )
            # Inform the cache that the modified-timestamp of the folder has been updated.
            self.tree.cache.folder_updated(self.filesystem_path())

        call_hook_hosts_changed(self)

    def _save_hosts_file(
        self,
        *,
        storage_list: Sequence[ABCHostsStorage],
        pprint_value: bool,
        acting_user_id: UserId | None,
    ) -> None:
        Path(self.filesystem_path()).mkdir(mode=0o770, parents=True, exist_ok=True)
        exposed_folder_attributes_for_base = self._folder_attributes_for_base_config()
        if not self.has_hosts() and not exposed_folder_attributes_for_base:
            for storage in get_all_storage_readers():
                storage.remove(Path(self.hosts_file_path_without_extension()))
            return

        all_hosts: list[HostName] = []
        clusters: dict[HostName, Sequence[HostName]] = {}
        # collect value for attributes that are to be present in Nagios
        custom_macros: dict[str, dict[HostName, str]] = {}
        # collect value for attributes that are explicitly set for one host
        explicit_host_conf: dict[str, dict[HostName, str]] = {}
        cleaned_hosts = {}
        host_tags: dict[HostName, Mapping[str, str]] = {}
        host_labels = {}
        group_rules_list: list[tuple[list[GroupRuleType], bool]] = []

        attribute_mappings: Sequence[tuple[str, str, dict[str, Any]]] = [
            # host attr, cmk.base variable name, value
            ("ipaddress", "ipaddresses", {}),
            ("ipv6address", "ipv6addresses", {}),
            ("snmp_community", "explicit_snmp_communities", {}),
            ("management_snmp_community", "management_snmp_credentials", {}),
            ("management_ipmi_credentials", "management_ipmi_credentials", {}),
            ("management_protocol", "management_protocol", {}),
        ]

        host_attributes = self.tree.all_host_attributes()
        for hostname, host in sorted(self.hosts().items()):
            effective = host.effective_attributes()
            cleaned_hosts[hostname] = update_metadata(host.attributes, created_by=acting_user_id)
            host_labels[hostname] = effective["labels"]

            tag_groups = host.tag_groups()
            if tag_groups:
                host_tags[hostname] = {
                    str(group_id): str(tag_id) for group_id, tag_id in tag_groups.items()
                }

            if host.is_cluster():
                nodes = host.cluster_nodes()
                assert nodes is not None
                clusters[hostname] = nodes
            else:
                all_hosts.append(hostname)

            # Save the effective attributes of a host to the related attribute maps.
            # These maps are saved directly in the hosts.mk to transport the effective
            # attributes to Checkmk base.
            for (
                attribute_name,
                _cmk_var_name,
                dictionary,
            ) in attribute_mappings:
                value = effective.get(attribute_name)
                if value:
                    dictionary[hostname] = value

            # Create contact group rule entries for hosts with explicitly set
            # values Note: since the type if this entry is a list, not a single
            # contact group, all other list entries coming after this one will
            # be ignored. That way the host-entries have precedence over the
            # folder entries.
            #
            # LM: This comment is wrong. The folders create list entries,
            # but the hosts create string entries. This makes the hosts add
            # their contact groups in addition to the effective folder contact
            # groups I went back to ~2015 and it seems it was always working
            # this way. I won't change it now and leave the comment here for
            # reference.
            if "contactgroups" in host.attributes:
                cgconfig = host.attributes["contactgroups"]
                cgs = cgconfig["groups"]
                if cgs and cgconfig["use"]:
                    group_rules: list[GroupRuleType] = []
                    for cg in cgs:
                        group_rules.append(
                            {
                                "value": cg,
                                "condition": {"host_name": [hostname]},
                            }
                        )
                    group_rules_list.append((group_rules, cgconfig["use_for_services"]))

            for attrname, attr in host_attributes.items():
                if attrname in effective:
                    custom_varname = attr.nagios_name()
                    if custom_varname:
                        value = effective.get(attrname)
                        nagstring = attr.to_nagios(value)
                        if nagstring is not None:
                            if attr.is_explicit():
                                explicit_host_conf.setdefault(custom_varname, {})
                                explicit_host_conf[custom_varname][hostname] = nagstring
                            else:
                                custom_macros.setdefault(custom_varname, {})
                                custom_macros[custom_varname][hostname] = nagstring

        data = HostsStorageData(
            locked_hosts=False,
            all_hosts=all_hosts,
            clusters=clusters,
            attributes={
                cmk_var_name: values
                for _attribute_name, cmk_var_name, values in attribute_mappings
                if values
            },
            custom_macros=HostsStorageFieldsGenerator.custom_macros(custom_macros),
            host_tags=host_tags,
            host_labels=host_labels,
            contact_groups=HostsStorageFieldsGenerator.contact_groups(
                host_service_group_rules=group_rules_list,
                folder_host_service_group_rules=self.groups(),
                folder_path=self.path_for_rule_matching(),
            ),
            explicit_host_conf=explicit_host_conf,
            host_attributes=cleaned_hosts,
            folder_attributes=exposed_folder_attributes_for_base,
        )

        formatter = pprint.pformat if pprint_value else repr
        for storage_module in storage_list:
            storage_module.write(
                Path(self.hosts_file_path_without_extension()),
                data,
                formatter,
            )

    def get_storage_formatters(self) -> list[ABCHostsStorage]:
        return [
            StandardHostsStorage(),
            PickleHostsStorage(),
        ]

    def _folder_attributes_for_base_config(self) -> dict[str, FolderAttributesForBase]:
        # TODO:
        # At this time, this is the only attribute there is, and it only exists in PRO.
        # This functionality should be moved to PRO specific code!
        if "bake_agent_package" in self.attributes:
            return {
                self.path_for_rule_matching(): {
                    "bake_agent_package": bool(self.attributes["bake_agent_package"]),
                },
            }
        return {}

    def save(self, *, pprint_value: bool, acting_user: LoggedInUser) -> None:
        self.save_folder_attributes()
        self.tree.invalidate_caches()
        self.save_hosts(pprint_value=pprint_value, acting_user=acting_user)

    def serialize(self) -> WATOFolderInfo:
        return {
            "__id": self._id,
            "title": self._title,
            "attributes": self.attributes,
            "num_hosts": self._num_hosts,
            "lock": self._locked,
            "lock_subfolders": self._locked_subfolders,
        }

    def _load_subfolders(self) -> dict[PathWithoutSlash, Folder]:
        loaded_subfolders: dict[str, Folder] = {}

        root_dir = self.tree.get_root_dir()
        dir_path = root_dir + self.path()
        try:
            entries = os.listdir(dir_path)
        except FileNotFoundError:
            return loaded_subfolders

        for entry in entries:
            subfolder_dir = os.path.join(dir_path, entry)
            if os.path.isdir(subfolder_dir):
                loaded_subfolders[entry] = Folder.load(
                    tree=self.tree,
                    name=entry,
                    parent_folder=self,
                )

        return loaded_subfolders

    def wato_info_path(self) -> str:
        return _folder_wato_info_path(self.filesystem_path())

    def hosts_file_path(self) -> str:
        return self.hosts_file_path_without_extension() + ".mk"

    def hosts_file_path_without_extension(self) -> str:
        return self.filesystem_path() + "/hosts"

    def rules_file_path(self) -> Path:
        return Path(self.filesystem_path()) / "rules.mk"

    def add_to_dictionary(self, dictionary: dict[PathWithoutSlash, Folder]) -> None:
        dictionary[self.path()] = self
        for subfolder in self._subfolders.values():
            subfolder.add_to_dictionary(dictionary)

    def drop_caches(self) -> None:
        self.effective_attributes.drop_caches()
        self._choices_for_moving_host = None

        if self._hosts is not None:
            for host in self._hosts.values():
                host.drop_caches()

        if self._loaded_subfolders is None:
            return

        for subfolder in self._loaded_subfolders.values():
            subfolder.drop_caches()

    def id(self) -> str:
        """The unique identifier of this particular instance.

        Returns:
            The id.
        """
        # TODO: Improve the API + the typing, this is horrible...
        if self._id is None:
            raise ValueError("unique identifier not set")
        return self._id

    def save_folder_attributes(self) -> None:
        """Save the current state of the instance to a file."""
        self.attributes = update_metadata(self.attributes)
        self._save_folder_attributes(
            storage_list=self.tree.wato_info_storage_manager.write_storages,
        )
        self.tree.cache.save_folder_info(self)

    def _save_folder_attributes(self, *, storage_list: Sequence[ABCWATOInfoStorage]) -> None:
        Path(self.wato_info_path()).parent.mkdir(mode=0o770, parents=True, exist_ok=True)
        for storage in storage_list:
            storage.write(Path(self.wato_info_path()), self.serialize())

    def has_rules(self) -> bool:
        return self.rules_file_path().exists()

    def is_empty(self) -> bool:
        return not (self.has_hosts() or self.has_subfolders() or self.has_rules())

    def is_referenced(self) -> bool:
        conditions = PredefinedConditionStore().filter_by_path(self.path())
        return len(conditions) > 0

    # .-----------------------------------------------------------------------.
    # | ELEMENT ACCESS                                                        |
    # '-----------------------------------------------------------------------'

    def name(self) -> str:
        return self._name

    def title(self) -> str:
        return self._title

    def filesystem_path(self) -> PathWithoutSlash:
        return _folder_filesystem_path(self.tree.get_root_dir(), self.path())

    def ident(self) -> str:
        return self.path()

    def path(self) -> str:
        if self.tree.cache.enabled and self._path is not None:
            return self._path

        if (parent := self.parent()) and not parent.is_root() and not self.is_root():
            return _ensure_trailing_slash(parent.path()) + self.name()

        return self.name()

    def path_for_gui_rule_matching(self) -> PathWithSlash:
        if self.is_root():
            return "/"
        return "/wato/%s/" % self.path()

    def path_for_rule_matching(self) -> PathWithSlash:
        return self.make_path_for_rule_matching_from_path(self.path())

    # I'm adding these two static methods in self-defense.
    # Ít seems we have three ways to refer to a folder; all typed as strings.
    # What could possibly go wrong?
    @staticmethod
    def make_path_for_rule_matching_from_path(path: str) -> str:
        if path.startswith("/wato/"):
            raise ValueError(path)
        return f"/wato/{path}/" if path else "/wato/"

    @staticmethod
    def make_path_from_path_for_rule_matching(path_for_rule_matching: str) -> str:
        if not path_for_rule_matching.startswith("/wato/"):
            raise ValueError(path_for_rule_matching)
        return path_for_rule_matching[len("/wato/") :].rstrip("/")

    @classmethod
    def from_path_for_rule_matching(cls, tree: FolderTree, path_for_rule_matching: str) -> Folder:
        return tree.folder(cls.make_path_from_path_for_rule_matching(path_for_rule_matching))

    def object_ref(self) -> ObjectRef:
        return ObjectRef(ObjectRefType.Folder, self.path())

    def host_names(self) -> Sequence[HostName]:
        return list(self.hosts().keys())

    def load_host(self, host_name: HostName) -> Host:
        try:
            return self.hosts()[host_name]
        except KeyError:
            raise MKUserError(None, f"The host {host_name} could not be found.")

    def host(self, host_name: HostName) -> Host | None:
        return self.hosts().get(host_name)

    def has_host(self, host_name: HostName) -> bool:
        return host_name in self.hosts()

    def has_hosts(self) -> bool:
        return len(self.hosts()) != 0

    def host_validation_errors(self) -> dict[HostName, list[str]]:
        return validate_all_hosts(self.tree, self.host_names())

    def has_parent(self) -> bool:
        return self.parent() is not None

    def is_same_as(self, folder: Folder | None) -> bool:
        if folder is None:
            return False
        return self == folder or self.path() == folder.path()

    @override
    def __eq__(self, other: object) -> bool:
        return id(self) == id(other) or (isinstance(other, Folder) and self.path() == other.path())

    def __lt__(self, other: object) -> bool:
        if not isinstance(other, Folder):
            return NotImplemented

        return self.path() < other.path()

    @override
    def __hash__(self) -> int:
        return id(self)

    def hosts(self) -> Mapping[HostName, Host]:
        self._load_hosts_on_demand()
        assert self._hosts is not None
        return self._hosts

    def num_hosts(self) -> int:
        # Do *not* load hosts here! This method must kept cheap
        return self._num_hosts

    def num_hosts_recursively(self, acting_user: LoggedInUser) -> int:
        if self.tree.cache.enabled:
            if folder_metadata := self.tree.cache.folder_metadata(self.path()):
                return folder_metadata.num_hosts_recursively(acting_user)
            return 0

        num = self.num_hosts()
        for subfolder in self.subfolders(only_visible=True, acting_user=acting_user):
            num += subfolder.num_hosts_recursively(acting_user)
        return num

    def all_hosts_recursively(self) -> dict[HostName, Host]:
        hosts: dict[HostName, Host] = {}
        hosts.update(self.hosts())
        for subfolder in self.subfolders():
            hosts.update(subfolder.all_hosts_recursively())
        return hosts

    def subfolders_recursively(
        self, only_visible: bool = False, *, acting_user: LoggedInUser | None = None
    ) -> list[Folder]:
        def _add_folders(folder: Folder, collection: list[Folder]) -> None:
            collection.append(folder)
            for sub_folder in folder.subfolders(only_visible=only_visible, acting_user=acting_user):
                _add_folders(sub_folder, collection)

        folders: list[Folder] = []
        _add_folders(self, folders)
        return folders

    def subfolders(
        self, only_visible: bool = False, *, acting_user: LoggedInUser | None = None
    ) -> list[Folder]:
        """Filter subfolder collection by various means.

        Args:
            only_visible:
                Only show visible folders. Default is to show all folders.
            acting_user:
                The user the visibility is evaluated for. Required when
                only_visible is set, ignored otherwise.

        Returns:
            A dict with the keys being the relative subfolder-name, and the value
            being the Folder instance.
        """
        subfolders = list(self._subfolders.values())

        if only_visible:
            assert acting_user is not None
            return [
                folder
                for folder in subfolders
                if folder.folder_should_be_shown("read", acting_user)
            ]

        return subfolders

    def subfolder(self, name: str) -> Folder | None:
        """Find a Folder by its name-part.

        Args:
            name (str): The basename of this Folder, not its path.

        Returns:
            The found Folder-instance or None.
        """
        with suppress(KeyError):
            return self._subfolders[name]
        return None

    def subfolder_by_title(self, title: str) -> Folder | None:
        """Find a Folder by its title.

        Args:
            title (str): The `title()` of the folder to retrieve.

        Returns:
            The found Folder-instance or None.

        """
        return next((f for f in self.subfolders() if f.title() == title), None)

    def has_subfolder(self, name: str) -> bool:
        return name in self._subfolders

    def has_subfolders(self) -> bool:
        return len(self._subfolders) > 0

    def _prefixed_title(self, current_depth: int, pretty: bool) -> str:
        if not pretty:
            return "/".join(str(p) for p in self.title_path_without_root())

        title_prefix = ("\u00a0" * 6 * current_depth) + "\u2514\u2500 " if current_depth else ""
        return title_prefix + self.title()

    def _walk_tree(
        self,
        results: list[tuple[str, str]],
        *,
        current_depth: int,
        pretty: bool,
        acting_user: LoggedInUser,
    ) -> bool:
        visible_subfolders = False
        for subfolder in sorted(
            self._subfolders.values(), key=operator.methodcaller("title"), reverse=True
        ):
            visible_subfolders = (
                subfolder._walk_tree(  # noqa: SLF001
                    results, current_depth=current_depth + 1, pretty=pretty, acting_user=acting_user
                )
                or visible_subfolders
            )

        if (
            visible_subfolders
            or self.permissions.may("read", acting_user)
            or self.is_root()
            or not self.tree.config.wato_hide_folders_without_read_permissions
        ):
            results.append((self.path(), self._prefixed_title(current_depth, pretty)))
            return True

        return False

    def recursive_subfolder_choices(
        self, *, pretty: bool, acting_user: LoggedInUser
    ) -> Sequence[tuple[str, str]]:
        result: list[tuple[str, str]] = []
        self._walk_tree(result, current_depth=0, pretty=pretty, acting_user=acting_user)
        result.reverse()
        return result

    def choices_for_moving_folder(self, acting_user: LoggedInUser) -> list[Choice]:
        return self._choices_for_moving("folder", acting_user)

    def choices_for_moving_host(self, acting_user: LoggedInUser) -> list[Choice]:
        if self._choices_for_moving_host is not None:
            return self._choices_for_moving_host  # Cached

        self._choices_for_moving_host = self._choices_for_moving("host", acting_user)
        return self._choices_for_moving_host

    def folder_should_be_shown(
        self, how: Literal["read", "write"], acting_user: LoggedInUser
    ) -> bool:
        if not self.tree.config.wato_hide_folders_without_read_permissions:
            return True

        has_permission = self.permissions.may(how, acting_user)
        for subfolder in self.subfolders():
            if has_permission:
                break
            has_permission = subfolder.folder_should_be_shown(how, acting_user)

        return has_permission

    def _choices_for_moving(self, what: str, acting_user: LoggedInUser) -> list[Choice]:
        choices: list[Choice] = []

        if (
            cached_choices := self.tree.cache.choices_for_moving(
                self.path(), _MoveType(what), acting_user
            )
        ) is not None:
            return self._get_sorted_choices(list(cached_choices))

        for folder in self.tree.all_folders().values():
            if not folder.permissions.may("write", acting_user):
                continue
            if folder.is_same_as(self):
                continue  # do not move into itself

            if what == "folder":
                if folder.is_same_as(self.parent()):
                    continue  # We are already in that folder
                if folder in folder.subfolders():
                    continue  # naming conflict
                if self.is_transitive_parent_of(folder):
                    continue  # we cannot be moved in our child folder

            choices.append(folder.as_choice_for_moving())

        return self._get_sorted_choices(choices)

    def _get_sorted_choices(self, choices: Sequence[Choice]) -> list[Choice]:
        return sorted(choices, key=lambda x: x[1].lower())

    def site_id(self) -> SiteId:
        """Returns the ID of the site that responsible for hosts in this folder

        - Use explicitly set site attribute
        - Go down the folder hierarchy to find a folder with set site attribute
        - Remote sites: Use "" -> Assigned to central site
        - Standalone and central sites: Use the ID of the local site
        """
        if "site" in self.attributes:
            return self.attributes["site"]
        return self._inherited_site_id()

    def _inherited_site_id(self) -> SiteId:
        """The site of this folder's hosts if the folder named none itself."""
        if self.has_parent():
            parent = self.parent()
            assert parent is not None
            return parent.site_id()
        if not is_distributed_setup_remote_site(SiteConfigurations(self.tree.config.sites)):
            return omd_site()

        # Placeholder for "central site". This is only relevant when using Setup on a remote site
        # and a host / folder has no site set.
        return SiteId("")

    def all_site_ids(self) -> list[SiteId]:
        site_ids: set[SiteId] = set()
        self._add_all_sites_to_set(site_ids)
        return list(site_ids)

    def title_path_with_links(self) -> list[HTML]:
        return [
            HTMLWriter.render_a(
                folder.title(),
                href=_makeuri_to_wato([("mode", "folder"), ("folder", folder.path())]),
            )
            for folder in parent_folder_chain(self) + [self]
        ]

    def title_path(self) -> list[str]:
        return [folder.title() for folder in parent_folder_chain(self) + [self]]

    def title_path_without_root(self) -> list[str]:
        if self.is_root():
            return [self.title()]
        return self.title_path()[1:]

    def alias_path(self, show_main: bool = True) -> str:
        tp = self.title_path() if show_main else self.title_path_without_root()
        return " / ".join(str(p) for p in tp)

    def as_choice_for_moving(self) -> tuple[str, str]:
        return self.path(), "/".join(str(p) for p in self.title_path_without_root())

    def _compute_effective_attributes(self) -> HostAttributes:
        effective = HostAttributes()
        for folder in parent_folder_chain(self):
            effective.update(folder.attributes)
        effective.update(self.attributes)

        # now add default values of attributes for all missing values
        for attrname, default_value in self.tree.attribute_default_values().items():
            if attrname not in effective:
                # Mypy can not help here with the dynamic key
                effective.setdefault(attrname, default_value)  # type: ignore[misc]

        return effective

    def groups(
        self, host: Host | None = None
    ) -> tuple[set[_ContactgroupName], set[_ContactgroupName], bool]:
        # CLEANUP: this method is also used for determining host permission
        # in behalv of Host::groups(). Not nice but was done for avoiding
        # code duplication
        permitted_groups = set()
        host_contact_groups = set()
        if host:
            effective_folder_attributes = host.effective_attributes()
        else:
            effective_folder_attributes = self.effective_attributes()
        cgconf = _get_cgconf_from_attributes(effective_folder_attributes)

        # First set explicit groups
        permitted_groups.update(cgconf["groups"])
        if cgconf["use"]:
            host_contact_groups.update(cgconf["groups"])

        parent: Folder | None
        parent = self if host else self.parent()

        while parent:
            effective_folder_attributes = parent.effective_attributes()
            parconf = _get_cgconf_from_attributes(effective_folder_attributes)
            (
                parent_permitted_groups,
                parent_host_contact_groups,
                _parent_use_for_services,
            ) = parent.groups()

            if parconf["recurse_perms"]:  # Parent gives us its permissions
                permitted_groups.update(parent_permitted_groups)

            if parconf["recurse_use"]:  # Parent give us its contact groups
                host_contact_groups.update(parent_host_contact_groups)

            parent = parent.parent()

        return (
            permitted_groups,
            host_contact_groups,
            cgconf.get("use_for_services", False),
        )

    def find_host_recursively(self, host_name: HostName) -> Host | None:
        host: Host | None = self.host(host_name)
        if host:
            return host

        for subfolder in self.subfolders():
            host = subfolder.find_host_recursively(host_name)
            if host:
                return host
        return None

    def _user_needs_permission(
        self, how: Literal["read", "write"], acting_user: LoggedInUser
    ) -> None:
        if how == "write" and acting_user.may("wato.all_folders"):
            return

        if how == "read" and acting_user.may("wato.see_all_folders"):
            return

        if self.is_contact(acting_user):
            return

        permitted_groups, _folder_contactgroups, _use_for_services = self.groups()

        reason = _("Sorry, you have no permissions to the folder <b>%(folder)s</b>.") % {
            "folder": self.alias_path()
        }
        if not permitted_groups:
            reason += " " + _("The folder is not permitted for any contact group.")
        else:
            reason += " " + _(
                "The folder's permitted contact groups are <b>%(contact_groups)s</b>."
            ) % {"contact_groups": ", ".join(permitted_groups)}
            if user_contactgroups := acting_user.contact_groups:
                reason += " " + _("Your contact groups are <b>%(contact_groups)s</b>.") % {
                    "contact_groups": ", ".join(user_contactgroups)
                }
            else:
                reason += " " + _("But you are not a member of any contact group.")
        reason += " " + _(
            "You may enter the folder as you might have permission on a subfolder, though."
        )
        raise MKAuthException(reason)

    def is_contact(self, user_: LoggedInUser) -> bool:
        permitted_groups, _host_contact_groups, _use_for_services = self.groups()
        return any(group in permitted_groups for group in user_.contact_groups)

    def need_recursive_permission(
        self, how: Literal["read", "write"], acting_user: LoggedInUser
    ) -> None:
        self.permissions.need_permission(how, acting_user)
        if how == "write":
            self.need_unlocked()
            self.need_unlocked_subfolders()
            self.need_unlocked_hosts()

        for subfolder in self.subfolders():
            subfolder.need_recursive_permission(how, acting_user)

    def need_unlocked(self) -> None:
        if self.locked():
            raise MKAuthException(
                _("Sorry, you cannot edit the folder %(folder)s. It is locked.")
                % {"folder": self.title()}
            )

    def need_unlocked_hosts(self) -> None:
        if self.locked_hosts():
            raise MKAuthException(
                _("Sorry, the hosts in the folder %(folder)s are locked.")
                % {"folder": self.title()}
            )

    def need_unlocked_subfolders(self) -> None:
        if self.locked_subfolders():
            raise MKAuthException(
                _("Sorry, the sub folders in the folder %(folder)s are locked.")
                % {"folder": self.title()}
            )

    def url(self, add_vars: Sequence[HTTPVariable] | None = None) -> str:
        if add_vars is None:
            add_vars = []

        url_vars: list[HTTPVariable] = [("folder", self.path())]
        have_mode = False
        for varname, _value in add_vars:
            if varname == "mode":
                have_mode = True
                break
        if not have_mode:
            url_vars.append(("mode", "folder"))
        url_vars += add_vars
        return _makeuri_to_wato(url_vars)

    def edit_url(self, backfolder: Folder | None = None) -> str:
        if backfolder is None:
            if self.has_parent():
                parent = self.parent()
                assert parent is not None
                backfolder = parent
            else:
                backfolder = self
        return _makeuri_to_wato(
            [
                ("mode", "editfolder"),
                ("folder", self.path()),
                ("backfolder", backfolder.path()),
            ]
        )

    def locked(self) -> bool | str:
        return self._locked

    def locked_subfolders(self) -> bool | str:
        return self._locked_subfolders

    def locked_hosts(self) -> bool | str:
        self._load_hosts_on_demand()
        return self._locked_hosts

    # Returns:
    #  None:      No network scan is enabled.
    #  timestamp: Next planned run according to config.
    def next_network_scan_at(self) -> float | None:
        if "network_scan" not in self.attributes:
            return None

        interval = self.attributes["network_scan"]["scan_interval"]
        last_end = self.attributes.get("network_scan_result", {}).get("end", None)
        next_time = time.time() if last_end is None else last_end + interval

        time_allowed = self.attributes["network_scan"].get("time_allowed")
        if time_allowed is None:
            return next_time  # type: ignore[unreachable]  # No time frame limit

        # Transform pre 1.6 single time window to list of time windows
        times_allowed = [time_allowed] if isinstance(time_allowed, tuple) else time_allowed

        # Compute "next time" with all time windows individually and use earliest time
        next_allowed_times = []
        for time_allowed in times_allowed:
            # First transform the time given by the user to UTC time
            brokentime = time.localtime(next_time)
            start_tm_hour, start_tm_min = time_allowed[0]
            start_time = time.mktime(
                (
                    brokentime.tm_year,
                    brokentime.tm_mon,
                    brokentime.tm_mday,
                    start_tm_hour,
                    start_tm_min,
                    brokentime.tm_sec,
                    brokentime.tm_wday,
                    brokentime.tm_yday,
                    brokentime.tm_isdst,
                )
            )

            end_tm_hour, end_tm_min = time_allowed[1]
            end_time = time.mktime(
                (
                    brokentime.tm_year,
                    brokentime.tm_mon,
                    brokentime.tm_mday,
                    end_tm_hour,
                    end_tm_min,
                    brokentime.tm_sec,
                    brokentime.tm_wday,
                    brokentime.tm_yday,
                    brokentime.tm_isdst,
                )
            )

            # In case the next time is earlier than the allowed time frame at a day set
            # the time to the time frame start.
            # In case the next time is in the time frame leave it at it's value.
            # In case the next time is later then advance one day to the start of the
            # time frame.
            if next_time < start_time:
                next_allowed_times.append(start_time)
            elif next_time > end_time:
                next_allowed_times.append(start_time + 86400)
            else:
                next_allowed_times.append(next_time)

        return min(next_allowed_times)

    # .-----------------------------------------------------------------------.
    # | MODIFICATIONS                                                         |
    # |                                                                       |
    # | These methods are for being called by actual Setup modules when they  |
    # | want to modify folders and hosts. They all check permissions and      |
    # | locking. They may raise MKAuthException or MKUserError.               |
    # |                                                                       |
    # | Folder permissions: Creation and deletion of subfolders needs write   |
    # | permissions in the parent folder (like in Linux).                     |
    # |                                                                       |
    # | Locking: these methods also check locking. Locking is for preventing  |
    # | changes in files that are created by third party applications.        |
    # | A folder has three lock attributes:                                   |
    # |                                                                       |
    # | - locked_hosts() -> hosts.mk file in the folder must not be modified  |
    # | - locked()       -> .wato file in the folder must not be modified     |
    # | - locked_subfolders() -> No subfolders may be created/deleted         |
    # |                                                                       |
    # | Sidebar: some sidebar snap-ins show the Setup folder tree. Everytime  |
    # | the tree changes the sidebar needs to be reloaded. This is done here. |
    # |                                                                       |
    # | Validation: these methods do *not* validate the parameters for syntax.|
    # | This is the task of the actual Setup modes or the API.                |
    # '-----------------------------------------------------------------------'

    def create_subfolder(
        self,
        name: str,
        title: str,
        attributes: HostAttributes,
        *,
        pprint_value: bool,
        pending_changes: PendingChanges,
        acting_user: LoggedInUser,
    ) -> Folder:
        """Create a subfolder of the current folder"""
        # 1. Check preconditions
        acting_user.need_permission("wato.manage_folders")
        self.permissions.need_permission("write", acting_user)
        self.need_unlocked_subfolders()
        for validate in self.validators.create_subfolder:
            validate(self, attributes, SiteConfigurations(self.tree.config.sites))
        _must_be_in_contactgroups(_get_cgconf_from_attributes(attributes)["groups"], acting_user)

        attributes = update_metadata(attributes, created_by=acting_user.id)

        # 2. Actual modification
        new_subfolder = Folder.new(
            tree=self.tree,
            name=name,
            parent_folder=self,
            title=title,
            attributes=attributes,
        )
        self._subfolders[name] = new_subfolder
        new_subfolder.save(pprint_value=pprint_value, acting_user=acting_user)
        pending_changes.add(
            Change(
                action_name="new-folder",
                text=_l("Created new folder %(folder)s") % {"folder": new_subfolder.alias_path()},
                object_ref=new_subfolder.object_ref(),
                diff_text=diff_attributes({}, None, new_subfolder.attributes, None),
                domains=[CORE_DOMAIN],
            ),
            ChangeScope.sites([new_subfolder.site_id()]),
        )
        hooks.call("folder-created", new_subfolder)
        need_sidebar_reload()
        return new_subfolder

    def delete_subfolder(
        self,
        name: str,
        *,
        pprint_value: bool,
        pending_changes: PendingChanges,
        acting_user: LoggedInUser,
    ) -> None:
        # 1. Check preconditions
        acting_user.need_permission("wato.manage_folders")
        self.permissions.need_permission("write", acting_user)
        self.need_unlocked_subfolders()

        subfolder = self.subfolder(name)
        if subfolder is None:
            return

        # 2. Check if hosts can be deleted
        subtree = subfolder.all_hosts_recursively()
        self._validate_delete_hosts(subtree.keys())

        # 3. Actual modification
        hooks.call("folder-deleted", subfolder)

        # Every host in here takes the other half of its relations with it - including halves
        # stored outside this subtree. Best effort, see _drop_relations_to(), and after the hook
        # for the reason delete_hosts() does it after removing the files: a refusal must not leave
        # outside hosts stripped of relations to hosts that are still there.
        counterparts_of = _drop_relations_to(
            # Not through self: every counterpart outside the subtree is found through the tree,
            # the same instance its relations were mirrored onto.
            counterpart_resolver(subfolder),
            subtree,
            pprint_value=pprint_value,
            pending_changes=pending_changes,
        )
        counterparts = [host for found in counterparts_of.values() for host in found]

        pending_changes.add(
            Change(
                action_name="delete-folder",
                text=_l("Deleted folder %(folder)s") % {"folder": subfolder.alias_path()},
                object_ref=self.object_ref(),
                domains=[CORE_DOMAIN],
            ),
            # A counterpart outside the subtree loses this relation too, and it may live on a site
            # that has nothing else to do with this folder. No "hosts_to_update": deleting a
            # folder is more than deleting its hosts, so the sites in here rebuild everything.
            ChangeScope.sites(
                [*subfolder.all_site_ids(), *(host.site_id() for host in counterparts)]
            ),
        )
        del self._subfolders[name]
        shutil.rmtree(subfolder.filesystem_path())
        self.tree.invalidate_caches()
        need_sidebar_reload()
        self.tree.folder_lookup_cache.delete()

    def move_subfolder_to(
        self,
        subfolder: Folder,
        target_folder: Folder,
        *,
        pprint_value: bool,
        pending_changes: PendingChanges,
        acting_user: LoggedInUser,
    ) -> None:
        # 1. Check preconditions
        acting_user.need_permission("wato.manage_folders")
        self.permissions.need_permission("write", acting_user)
        self.need_unlocked_subfolders()
        target_folder.permissions.need_permission("write", acting_user)
        target_folder.need_unlocked_subfolders()
        subfolder.need_recursive_permission("write", acting_user)  # Inheritance is changed
        for validate in self.validators.move_subfolder_to:
            validate(subfolder, target_folder, SiteConfigurations(self.tree.config.sites))
        if os.path.exists(target_folder.filesystem_path() + "/" + subfolder.name()):
            raise MKUserError(
                None,
                _(
                    "Cannot move folder: A folder with this name already exists in the target folder."
                ),
            )

        if subfolder.path() == target_folder.path():
            raise MKUserError(
                None,
                _("Cannot move folder: A folder cannot be moved into itself."),
            )

        if self.path() == target_folder.path():
            raise MKUserError(
                None,
                _("Cannot move folder: A folder cannot be moved to its own parent folder."),
            )

        if subfolder in parent_folder_chain(target_folder):
            raise MKUserError(
                None,
                _("Cannot move folder: A folder cannot be moved into a folder within itself."),
            )

        target_site = target_folder.site_id()
        counterpart_sites = (
            _need_relatable_from(
                target_site, _inheriting_hosts_below(subfolder), counterpart_resolver(subfolder)
            )
            if "site" not in subfolder.attributes and target_site != subfolder.site_id()
            else set()
        )

        original_alias_path = subfolder.alias_path()

        # 2. Actual modification
        affected_sites = subfolder.all_site_ids() + list(counterpart_sites)
        old_filesystem_path = subfolder.filesystem_path()
        shutil.move(old_filesystem_path, target_folder.filesystem_path())

        self.tree.invalidate_caches()

        # Since redis only updates on the next request, we can no longer use it here
        # We COULD enforce a redis update here, but this would take too much time
        # After the move action, the request is finished anyway.
        with self.tree.cache_disabled():
            # Reload folder at new location and rewrite host files
            # Again, some special handling because of the missing slash in the main folder
            if not target_folder.is_root():
                moved_subfolder = self.tree.folder(f"{target_folder.path()}/{subfolder.name()}")
            else:
                moved_subfolder = self.tree.folder(subfolder.name())

            # Do not update redis while rewriting a plethora of host files
            # Redis automatically updates on the next request
            moved_subfolder.recursively_save_hosts(
                pprint_value=pprint_value, acting_user=acting_user
            )  # fixes changed inheritance

        affected_sites = list(set(affected_sites + moved_subfolder.all_site_ids()))
        pending_changes.add(
            Change(
                action_name="move-folder",
                text=_l("Moved folder %(folder)s to %(target_folder)s")
                % {
                    "folder": original_alias_path,
                    "target_folder": target_folder.alias_path(),
                },
                object_ref=moved_subfolder.object_ref(),
                domains=[CORE_DOMAIN],
            ),
            ChangeScope.sites(affected_sites),
        )
        need_sidebar_reload()
        self.tree.folder_lookup_cache.delete()

    def edit(
        self,
        new_title: str,
        new_attributes: HostAttributes,
        *,
        pprint_value: bool,
        pending_changes: PendingChanges,
        acting_user: LoggedInUser,
    ) -> None:
        # 1. Check preconditions
        acting_user.need_permission("wato.edit_folders")
        self.permissions.need_permission("write", acting_user)
        self.need_unlocked()
        for validate in self.validators.edit_folder:
            validate(self, new_attributes, SiteConfigurations(self.tree.config.sites))
        new_site_id = (
            new_attributes["site"] if "site" in new_attributes else self._inherited_site_id()
        )
        counterpart_sites = (
            _need_relatable_from(
                new_site_id, _inheriting_hosts_below(self), counterpart_resolver(self)
            )
            if new_site_id != self.site_id()
            else set()
        )

        # For changing contact groups user needs write permission on parent folder
        new_cgconf = _get_cgconf_from_attributes(new_attributes)
        old_cgconf = _get_cgconf_from_attributes(self.attributes)
        if new_cgconf != old_cgconf:
            _validate_contact_group_modification(
                old_cgconf["groups"], new_cgconf["groups"], acting_user
            )

            if self.has_parent():
                parent = self.parent()
                assert parent is not None
                if not parent.permissions.may("write", acting_user):
                    raise MKAuthException(
                        _(
                            "Sorry. In order to change the permissions of a folder you need write "
                            "access to the parent folder."
                        )
                    )

        # 2. Actual modification

        # Due to a change in the attribute "site" a host can move from
        # one site to another. In that case both sites need to be marked
        # dirty. Therefore we first mark dirty according to the current
        # host->site mapping and after the change we mark again according
        # to the new mapping.
        affected_sites = self.all_site_ids() + list(counterpart_sites)

        diff = diff_attributes(self.attributes, None, new_attributes, None)

        self._title = new_title
        self.attributes = new_attributes

        # Due to changes in folder/file attributes, host files
        # might need to be rewritten in order to reflect Changes
        # in Nagios-relevant attributes.
        self.save_folder_attributes()
        self.tree.invalidate_caches()
        self.recursively_save_hosts(pprint_value=pprint_value, acting_user=acting_user)

        affected_sites = list(set(affected_sites + self.all_site_ids()))
        pending_changes.add(
            Change(
                action_name="edit-folder",
                text=_l("Edited properties of folder %(folder)s") % {"folder": self.title()},
                object_ref=self.object_ref(),
                diff_text=diff,
                domains=[CORE_DOMAIN],
            ),
            ChangeScope.sites(affected_sites),
        )

    def prepare_create_hosts(self, *, acting_user: LoggedInUser) -> None:
        acting_user.need_permission("wato.manage_hosts")
        self.need_unlocked_hosts()
        self.permissions.need_permission("write", acting_user)

    def create_hosts(
        self,
        entries: Sequence[tuple[HostName, HostAttributes, Sequence[HostName] | None]],
        *,
        pprint_value: bool,
        pending_changes: PendingChanges,
        acting_user: LoggedInUser,
    ) -> None:
        """Create many hosts at once.

        Below are the expected Exceptions this function will throw (indirectly). Any other
        Exception is due to an error.

        Raises:
            - MKAuthException: When the user doesn't have the rights to see a (or any) host.
            - MKAuthException: When the user isn't in the contact group specified.
            - MKUserError: When the host is already there.
            - MKGeneralException: When something happened during permission check.

        """
        self.check_create_hosts(entries, acting_user=acting_user).create(
            pprint_value=pprint_value, pending_changes=pending_changes
        )

    def check_create_hosts(
        self,
        entries: Sequence[tuple[HostName, HostAttributes, Sequence[HostName] | None]],
        *,
        acting_user: LoggedInUser,
    ) -> CheckedHostCreation:
        """Refuse the hosts as create_hosts() does, without writing anything.

        Raises the same exceptions as create_hosts(). Creating the checked hosts later on cannot
        be refused anymore, so a caller can check them before it writes anything else.
        """
        self.prepare_create_hosts(acting_user=acting_user)
        for validate in self.validators.create_hosts:
            validate(entries, self.site_id(), SiteConfigurations(self.tree.config.sites))

        validated = [
            (
                host_name,
                self.verify_and_update_host_details(
                    host_name,
                    attributes,
                    acting_user=acting_user,
                ),
                _cluster_nodes,
            )
            for host_name, attributes, _cluster_nodes in entries
        ]

        mirror = RelationMirrorBatch(self, acting_user=acting_user)
        for host_name, attributes, _cluster_nodes in validated:
            mirror.need_created(host_name, attributes)
        return CheckedHostCreation(self, validated, mirror, acting_user=acting_user)

    def create_validated_hosts(
        self,
        entries: Collection[tuple[HostName, HostAttributes, Sequence[HostName] | None]],
        *,
        pprint_value: bool,
        pending_changes: PendingChanges,
        acting_user: LoggedInUser,
    ) -> None:
        # 2. Actual modification
        self._load_hosts_on_demand()
        for host_name, attributes, cluster_nodes in entries:
            self._propagate_hosts_changes(
                host_name, attributes, cluster_nodes, pending_changes=pending_changes
            )

        self.save(pprint_value=pprint_value, acting_user=acting_user)  # num_hosts has changed

        folder_path = self.path()
        self.tree.folder_lookup_cache.add_hosts([(x[0], folder_path) for x in entries])

    def verify_and_update_host_details(
        self, name: HostName, attributes: HostAttributes, *, acting_user: LoggedInUser
    ) -> HostAttributes:
        # MKAuthException, MKUserError
        _must_be_in_contactgroups(_get_cgconf_from_attributes(attributes)["groups"], acting_user)
        validate_host_uniqueness(self.tree, "host", name)
        links = _relations_to_store(name, attributes.get("relations", []))
        attributes = update_metadata(attributes, created_by=acting_user.id)
        store_relations(attributes, links)
        return attributes

    def _propagate_hosts_changes(
        self,
        host_name: HostName,
        attributes: HostAttributes,
        cluster_nodes: Sequence[HostName] | None,
        pending_changes: PendingChanges,
    ) -> None:
        host = Host(self, host_name, attributes, cluster_nodes)
        assert self._hosts is not None
        self._hosts[host_name] = host
        self._num_hosts = len(self._hosts)

        counterparts = _relation_counterpart_hosts(self.tree, attributes.get("relations", []))
        pending_changes.add(
            Change(
                action_name="create-host",
                text=_l("Created new host %(host_name)s.") % {"host_name": host_name},
                object_ref=host.object_ref(),
                diff_text=diff_attributes({}, None, host.attributes, host.cluster_nodes()),
                domains=[CORE_DOMAIN],
                domain_settings=_core_settings_hosts_to_update(
                    [host_name, *(c.name() for c in counterparts)]
                ),
            ),
            ChangeScope.sites([host.site_id(), *(c.site_id() for c in counterparts)]),
        )

    def user_may_delete_hosts(
        self,
        host_names: Sequence[HostName],
        *,
        allow_locked_deletion: bool = False,
        acting_user: LoggedInUser,
    ) -> None:
        # Check preconditions
        acting_user.need_permission("wato.manage_hosts")
        self.need_unlocked_hosts()
        self.permissions.need_permission("write", acting_user)

        # Check if hosts can be deleted
        self._validate_delete_hosts(host_names, allow_locked_deletion)

    def delete_hosts(
        self,
        host_names: Sequence[HostName],
        *,
        automation: Callable[
            [LocalAutomationConfig | RemoteAutomationConfig, Sequence[HostName], bool],
            AutomationResult,
        ],
        pprint_value: bool,
        debug: bool,
        pending_changes: PendingChanges,
        allow_locked_deletion: bool = False,
        acting_user: LoggedInUser,
    ) -> None:
        # 1. Check preconditions and whether hosts can be deleted
        self.user_may_delete_hosts(
            host_names, allow_locked_deletion=allow_locked_deletion, acting_user=acting_user
        )

        # 2. Delete host specific files (caches, tempfiles, ...)
        self._delete_host_files(
            host_names,
            automation=automation,
            debug=debug,
        )

        # 3. Actual modification
        assert self._hosts is not None
        # A deleted host takes the other half of its relations with it, whether or not the user
        # may write where the counterpart lives - see _drop_relations_to().
        counterparts_of = _drop_relations_to(
            counterpart_resolver(self),
            {host_name: self.hosts()[host_name] for host_name in host_names},
            pprint_value=pprint_value,
            pending_changes=pending_changes,
            # Written below, after every host is gone.
            skip_folder_paths={self.path()},
        )
        for host_name in host_names:
            host = self.hosts()[host_name]
            counterparts = counterparts_of[host_name]
            del self._hosts[host_name]
            self._num_hosts = len(self._hosts)
            pending_changes.add(
                Change(
                    action_name="delete-host",
                    text=_l("Deleted host %(host_name)s") % {"host_name": host_name},
                    object_ref=host.object_ref(),
                    domains=[CORE_DOMAIN],
                    domain_settings=_core_settings_hosts_to_update(
                        [host.name(), *(c.name() for c in counterparts)]
                    ),
                ),
                ChangeScope.sites([host.site_id(), *(c.site_id() for c in counterparts)]),
            )

        self.save_folder_attributes()  # num_hosts has changed
        self.save_hosts(pprint_value=pprint_value, acting_user=acting_user)
        self.tree.folder_lookup_cache.delete_hosts(host_names)

    def _validate_delete_hosts(
        self, host_names: Collection[HostName], allow_locked_deletion: bool = False
    ) -> None:
        # 1. check if hosts are locked by quick setup
        errors: list[str] = []
        if not allow_locked_deletion and (
            hosts := self._get_hosts_locked_by_quick_setup(host_names)
        ):
            errors.extend(
                _("%(host_name)s is locked by Quick Setup.") % {"host_name": host_name}
                for host_name in hosts
            )

        # 2. check if hosts have parents
        if hosts_with_children := self._get_parents_of_hosts(self.tree, host_names):
            errors.extend(
                _("%(parent)s is parent of %(children)s.")
                % {"parent": parent, "children": ", ".join(children)}
                for parent, children in sorted(hosts_with_children.items())
            )

        if errors:
            raise MKUserError(
                "delete_host",
                _("You cannot delete these hosts: %(errors)s") % {"errors": ", ".join(errors)},
            )

    def _get_hosts_locked_by_quick_setup(
        self,
        host_names: Collection[HostName],
    ) -> list[HostName]:
        return [
            host_name
            for host_name in host_names
            if is_locked_by_config_bundle(self.tree.load_host(host_name).locked_by())
        ]

    @staticmethod
    def _get_parents_of_hosts(
        tree: FolderTree, host_names: Collection[HostName]
    ) -> dict[HostName, list[HostName]]:
        # Note: Deletion of chosen hosts which are parents
        # is possible if and only if all children are chosen, too.
        hosts_with_children: dict[HostName, list[HostName]] = {}
        for child_key, child in tree.root_folder().all_hosts_recursively().items():
            for host_name in host_names:
                if host_name in child.parents():
                    hosts_with_children.setdefault(host_name, [])
                    hosts_with_children[host_name].append(child_key)

        result: dict[HostName, list[HostName]] = {}
        for parent, children in hosts_with_children.items():
            if not set(children) < set(host_names):
                result.setdefault(parent, children)
        return result

    # Group the given host names by their site and delete their files
    def _delete_host_files(
        self,
        host_names: Sequence[HostName],
        *,
        automation: Callable[
            [LocalAutomationConfig | RemoteAutomationConfig, Sequence[HostName], bool],
            AutomationResult,
        ],
        debug: bool,
    ) -> None:
        for site_id, site_host_names in self.get_hosts_by_site(host_names).items():
            automation(
                make_automation_config(self.tree.config.sites[site_id]),
                site_host_names,
                debug,
            )

    def get_hosts_by_site(
        self, host_names: Sequence[HostName]
    ) -> Mapping[SiteId, Sequence[HostName]]:
        hosts_by_site: dict[SiteId, list[HostName]] = {}
        hosts = self.hosts()
        for host_name in host_names:
            host = hosts[host_name]
            hosts_by_site.setdefault(host.site_id(), []).append(host_name)
        return hosts_by_site

    def move_hosts(
        self,
        host_names: Collection[HostName],
        target_folder: Folder,
        *,
        pprint_value: bool,
        pending_changes: PendingChanges,
        acting_user: LoggedInUser,
    ) -> None:
        # 1. Check preconditions
        acting_user.need_permission("wato.manage_hosts")
        acting_user.need_permission("wato.edit_hosts")
        acting_user.need_permission("wato.move_hosts")
        self.permissions.need_permission("write", acting_user)
        self.need_unlocked_hosts()
        target_folder.permissions.need_permission("write", acting_user)
        target_folder.need_unlocked_hosts()
        for validate in self.validators.move_hosts:
            validate(self, host_names, target_folder, SiteConfigurations(self.tree.config.sites))
        target_site = target_folder.site_id()
        counterpart_sites = (
            _need_relatable_from(
                target_site,
                (
                    host
                    for host_name in host_names
                    if not (host := self.load_host(host_name)).attributes.get("site")
                ),
                counterpart_resolver(self),
            )
            if target_site != self.site_id()
            else set()
        )

        # 2. Actual modification
        for host_name in host_names:
            host = self.load_host(host_name)

            affected_sites = {host.site_id()}
            if not host.attributes.get("site"):
                affected_sites |= counterpart_sites

            self._remove_host(host)
            target_folder._add_host(host)

            affected_sites.add(host.site_id())
            old_folder_text = self.path() or self.tree.root_folder().title()
            new_folder_text = target_folder.path() or self.tree.root_folder().title()
            pending_changes.add(
                Change(
                    action_name="move-host",
                    text=_l(
                        'Moved host from "%(old_folder)s" (ID: %(old_id)s) '
                        'to "%(new_folder)s" (ID: %(new_id)s)'
                    )
                    % {
                        "old_folder": old_folder_text,
                        "old_id": self._id,
                        "new_folder": new_folder_text,
                        "new_id": target_folder._id,
                    },
                    object_ref=host.object_ref(),
                    domains=[CORE_DOMAIN],
                ),
                ChangeScope.sites(affected_sites),
            )

        self.save_folder_attributes()  # num_hosts has changed
        self.save_hosts(pprint_value=pprint_value, acting_user=acting_user)

        target_folder.save_folder_attributes()
        target_folder.save_hosts(pprint_value=pprint_value, acting_user=acting_user)

        folder_path = target_folder.path()
        self.tree.folder_lookup_cache.add_hosts([(x, folder_path) for x in host_names])

    def rename_host(
        self,
        oldname: HostName,
        newname: HostName,
        *,
        pprint_value: bool,
        pending_changes: PendingChanges,
        acting_user: LoggedInUser,
    ) -> None:
        # 1. Check preconditions
        acting_user.need_permission("wato.manage_hosts")
        acting_user.need_permission("wato.edit_hosts")
        self.need_unlocked_hosts()
        host = self.hosts()[oldname]
        host.permissions.need_permission("write", acting_user)

        if is_locked_by_config_bundle(host.locked_by()):
            raise MKUserError(
                "rename-host",
                _('You cannot rename host "%(oldname)s", because it is managed by Quick Setup.')
                % {"oldname": oldname},
            )

        # 2. Actual modification
        host.rename(newname, pending_changes=pending_changes)
        assert self._hosts is not None
        del self._hosts[oldname]
        self._hosts[newname] = host

        self.tree.folder_lookup_cache.delete_hosts([oldname])
        self.tree.folder_lookup_cache.add_hosts([(newname, self.path())])

        self.save_hosts(pprint_value=pprint_value, acting_user=acting_user)

    def rename_parent(
        self,
        oldname: HostName,
        newname: HostName,
        *,
        pprint_value: bool,
        pending_changes: PendingChanges,
        acting_user: LoggedInUser,
    ) -> bool:
        # Must not fail because of auth problems. Auth is check at the
        # actually renamed host.
        new_parents = [str(p) for p in self.attributes["parents"]]
        changed = rename_host_in_list(new_parents, oldname, newname)
        if not changed:
            return False

        self.attributes["parents"] = [HostName(h) for h in new_parents]
        pending_changes.add(
            Change(
                action_name="rename-parent",
                text=_l('Renamed parent from %(oldname)s to %(newname)s in folder "%(folder)s"')
                % {
                    "oldname": oldname,
                    "newname": newname,
                    "folder": self.alias_path(),
                },
                object_ref=self.object_ref(),
                domains=[CORE_DOMAIN],
            ),
            ChangeScope.sites(self.all_site_ids()),
        )
        self.save(pprint_value=pprint_value, acting_user=acting_user)
        return True

    def recursively_save_hosts(self, pprint_value: bool, *, acting_user: LoggedInUser) -> None:
        self._load_hosts_on_demand()
        self.save_hosts(pprint_value=pprint_value, acting_user=acting_user)
        for subfolder in self.subfolders():
            subfolder.recursively_save_hosts(pprint_value=pprint_value, acting_user=acting_user)

    def _add_host(self, host: Host) -> None:
        self._load_hosts_on_demand()
        assert self._hosts is not None
        self._hosts[host.name()] = host
        host._folder = self  # noqa: SLF001
        self._num_hosts = len(self._hosts)

    def _remove_host(self, host: Host) -> None:
        self._load_hosts_on_demand()
        assert self._hosts is not None
        del self._hosts[host.name()]
        # host._folder = None
        self._num_hosts = len(self._hosts)

    def _add_all_sites_to_set(self, site_ids: set[SiteId]) -> None:
        site_ids.add(self.site_id())
        for host in self.hosts().values():
            site_ids.add(host.site_id())
        for subfolder in self.subfolders():
            subfolder._add_all_sites_to_set(site_ids)  # noqa: SLF001

    # .-----------------------------------------------------------------------.
    # | HTML Generation                                                       |
    # '-----------------------------------------------------------------------'

    def show_locking_information(self) -> None:
        self._load_hosts_on_demand()
        lock_messages: list[str] = []

        # Locked hosts
        if self._locked_hosts is True:
            lock_messages.append(
                _(
                    "Host attributes are locked (you cannot create, edit or delete hosts in this folder)"
                )
            )
        elif isinstance(self._locked_hosts, str) and self._locked_hosts:  # type: ignore[unreachable]
            lock_messages.append(self._locked_hosts)  # type: ignore[unreachable]

        # Locked folder attributes
        if self._locked is True:
            lock_messages.append(
                _("Folder attributes are locked (you cannot edit the attributes of this folder)")
            )
        elif isinstance(self._locked, str) and self._locked:  # type: ignore[unreachable]
            lock_messages.append(self._locked)  # type: ignore[unreachable]

        # Also subfolders are locked
        if self._locked_subfolders:
            lock_messages.append(
                _("Subfolders are locked (you cannot create or remove folders in this folder)")
            )
        elif isinstance(self._locked_subfolders, str) and self._locked_subfolders:  # type: ignore[unreachable]
            lock_messages.append(self._locked_subfolders)  # type: ignore[unreachable]

        if lock_messages:
            if len(lock_messages) == 1:
                lock_message = lock_messages[0]
            else:
                li_elements = "".join(["<li>%s</li>" % m for m in lock_messages])
                lock_message = "<ul>" + li_elements + "</ul>"
            html.show_message(lock_message)


def _is_main_folder_path(folder_path: str) -> bool:
    return folder_path == ""


def _fallback_title(folder_path: str) -> str:
    if _is_main_folder_path(folder_path):
        return _("Main")
    return os.path.basename(folder_path)


def _folder_wato_info_path(base_dir: str) -> str:
    return base_dir + "/.wato"


def _folder_filesystem_path(root_dir: str, folder_path: str) -> PathWithoutSlash:
    return (root_dir + folder_path).rstrip("/")


class FolderLookupCache:
    """Helps to find hosts faster in the folder hierarchy"""

    def __init__(self, tree: FolderTree) -> None:
        self._folder_tree = tree

    def _path(self) -> Path:
        return cmk.utils.paths.tmp_dir / "wato/wato_host_folder_lookup.cache"

    @cached_property
    def _cache(self) -> dict[HostName, str]:
        """Host name to folder path map, lazily loaded once per instance from disk"""
        return self._load_from_disk()

    def get(self, host_name: HostName) -> Host | None:
        """Look up a host by name, falling back to a recursive scan on cache miss.

        On a successful recursive scan, the cache is updated with the new entry.
        """

        try:
            if (host_instance := self.get_cached(host_name)) is not None:
                return host_instance

            # The hostname was not found in the lookup cache
            # Use find_host_recursively to search this host in the configuration
            host_instance = self._folder_tree.root_folder().find_host_recursively(host_name)
            if not host_instance:
                return None

            # Save newly found host instance to cache
            cache = self._cache
            cache[host_name] = host_instance.folder().path()
            self._save(cache)
            return host_instance
        except RequestTimeout:
            raise
        except Exception:
            logger.warning(
                "Unexpected exception in FolderLookupCache.get. Falling back to recursive host lookup",
                exc_info=True,
            )
            return self._folder_tree.root_folder().find_host_recursively(host_name)

    def get_cached(self, host_name: HostName) -> Host | None:
        """Look up a host by name from the cache only; return None on miss.

        Unlike `get()`, this never falls back to a recursive scan of the folder
        tree. Use this in code paths that iterate over many host names and
        cannot afford the full-tree load on a miss (e.g. rule-condition
        rendering).
        """
        cache = self._cache
        folder_hint = cache.get(host_name)
        if folder_hint is None or not self._folder_tree.folder_exists(folder_hint):
            return None
        return self._folder_tree.folder(folder_hint).host(host_name)

    def _load_from_disk(self) -> dict[HostName, str]:
        cache_path = self._path()
        if not cache_path.exists() or cache_path.stat().st_size == 0:
            self.build()
        try:
            return store.load_object_from_pickle_file(cache_path, default={})
        except (TypeError, pickle.UnpicklingError) as e:
            logger.warning(
                "Unable to read folder_lookup_cache from disk: %(error)s", {"error": str(e)}
            )
            return {}

    def rebuild_outdated(self, max_age: int) -> None:
        cache_path = self._path()
        if cache_path.exists() and time.time() - cache_path.stat().st_mtime < max_age:
            return

        # Touch the file. The cronjob interval might be faster than the file creation
        # Note: If this takes longer than the RequestTimeout -> Problem
        #       On very big configurations, e.g. 300MB this might take 30-50 seconds
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.touch()
        self.build()

    def build(self) -> None:
        fileio.acquire_lock(self._path())
        folder_lookup = {}
        for host_name, host in self._folder_tree.root_folder().all_hosts_recursively().items():
            folder_lookup[host_name] = host.folder().path()
        self._save(folder_lookup)

    def _save(self, folder_lookup: Mapping[HostName, str]) -> None:
        store.save_bytes_to_file(self._path(), pickle.dumps(folder_lookup))

    def delete(self) -> None:
        self._path().unlink(missing_ok=True)

    def add_hosts(self, host2path_list: Iterable[tuple[HostName, str]]) -> None:
        cache = self._cache
        for hostname, folder_path in host2path_list:
            cache[hostname] = folder_path
        self._save(cache)

    def delete_hosts(self, hostnames: Iterable[HostName]) -> None:
        cache = self._cache
        for hostname in hostnames:
            with suppress(KeyError):
                del cache[hostname]
        self._save(cache)


class WATOFoldersOnDemand(Mapping[PathWithoutSlash, Folder]):
    def __init__(self, tree: FolderTree, values: dict[PathWithoutSlash, Folder | None]) -> None:
        self.tree = tree
        self._raw_dict: dict[PathWithoutSlash, Folder | None] = values

    @override
    def __getitem__(self, path_without_slash: PathWithoutSlash) -> Folder:
        item: Folder | None = self._raw_dict[path_without_slash]
        if item is None:
            item = self._create_folder(path_without_slash)
            self._raw_dict.__setitem__(path_without_slash, item)
        return item

    @override
    def __iter__(self) -> Iterator[PathWithoutSlash]:
        return iter(self._raw_dict)

    @override
    def __len__(self) -> int:
        return len(self._raw_dict)

    def _create_folder(self, folder_path: PathWithoutSlash) -> Folder:
        parent_folder = None
        if not _is_main_folder_path(folder_path):
            parent_folder = self[str(Path(folder_path).parent).lstrip(".")]

        return Folder.load(
            tree=self.tree,
            name=os.path.basename(folder_path),
            parent_folder=parent_folder,
        )


def validate_host_uniqueness(tree: FolderTree, varname: str, host_name: HostName) -> None:
    host = tree.host(host_name)
    if host:
        raise MKUserError(
            varname,
            _(
                "A host with the name <b><tt>%(host_name)s</tt></b> already "
                'exists in the folder <a href="%(url)s">%(folder)s</a>.'
            )
            % {
                "host_name": host_name,
                "url": _makeuri_to_wato([("mode", "folder"), ("folder", host.folder().path())]),
                "folder": host.folder().alias_path(),
            },
        )


def _get_cgconf_from_attributes(attributes: HostAttributes) -> HostContactGroupSpec:
    return attributes.get(
        "contactgroups",
        HostContactGroupSpec(
            groups=[],
            recurse_perms=False,
            use=False,
            use_for_services=False,
            recurse_use=False,
        ),
    )


class SearchFolder:
    """A virtual folder representing the result of a search."""

    def __init__(
        self,
        tree: FolderTree,
        base_folder: Folder,
        criteria: SearchCriteria,
        acting_user: LoggedInUser,
        search_vars: Sequence[HTTPVariable],
    ) -> None:
        super().__init__()
        self.attributes: dict[str, Any] = {"meta_data": {}}
        self.effective_attributes = EffectiveAttributes(lambda: {})  # noqa: PIE807
        self.permissions = PermissionChecker(lambda _how, _acting_user: None)
        self.tree = tree
        self._criteria = criteria
        self._base_folder = base_folder
        self._acting_user = acting_user
        self._search_vars = search_vars
        self._found_hosts: dict[HostName, Host] | None = None
        self._name = None

    @override
    def __repr__(self) -> str:
        return f"SearchFolder({self.tree!r}, {self._base_folder.path()!r}, {self._name})"

    def parent(self) -> Folder:
        return self._base_folder

    def title(self) -> str:
        return _("Search results for folder %(folder)s") % {"folder": self._base_folder.title()}

    def breadcrumb(self) -> Breadcrumb:
        return _folder_breadcrumb(self)

    def hosts(self) -> Mapping[HostName, Host]:
        if self._found_hosts is None:
            self._found_hosts = self._search_hosts_recursively(self._base_folder)
        return self._found_hosts

    def host_validation_errors(self) -> dict[HostName, list[str]]:
        return validate_all_hosts(self.tree, list(self.hosts().keys()))

    def load_host(self, host_name: HostName) -> Host:
        try:
            return self.hosts()[host_name]
        except KeyError:
            raise MKUserError(None, f"The host {host_name} could not be found.")

    def has_host(self, host_name: HostName) -> bool:
        return host_name in self.hosts()

    def has_hosts(self) -> bool:
        return bool(self.hosts())

    def locked_hosts(self) -> bool:
        return False

    def locked_subfolders(self) -> bool:
        return False

    def show_locking_information(self) -> None:
        pass

    def has_subfolder(self, name: str) -> bool:  # noqa: ARG002
        return False

    def has_subfolders(self) -> bool:
        return False

    def choices_for_moving_host(self) -> Sequence[tuple[str, str]]:
        return self.tree.folder_choices(self._acting_user)

    def path(self) -> str:
        if self._name:
            return self._base_folder.path() + "//search:" + self._name  # type: ignore[unreachable]
        return self._base_folder.path() + "//search"

    def url(self, add_vars: Sequence[HTTPVariable] | None = None) -> str:
        if add_vars is None:
            add_vars = []

        return self.parent().url([("host_search", "1"), *add_vars, *self._search_vars])

    def delete_hosts(
        self,
        host_names: Sequence[HostName],
        *,
        automation: Callable[
            [LocalAutomationConfig | RemoteAutomationConfig, Sequence[HostName], bool],
            AutomationResult,
        ],
        pprint_value: bool,
        debug: bool,
        pending_changes: PendingChanges,
        acting_user: LoggedInUser,
    ) -> None:
        auth_errors = []
        for folder, these_host_names in self._group_hostnames_by_folder(host_names):
            try:
                folder.delete_hosts(
                    these_host_names,
                    automation=automation,
                    pprint_value=pprint_value,
                    debug=debug,
                    pending_changes=pending_changes,
                    acting_user=acting_user,
                )
            except MKAuthException as e:
                auth_errors.append(
                    _("<li>Cannot delete hosts in folder %(folder)s: %(error)s</li>")
                    % {"folder": folder.alias_path(), "error": e}
                )
        self._invalidate_search()
        if auth_errors:
            raise MKAuthException(
                _("Some hosts could not be deleted:<ul>%(errors)s</ul>")
                % {"errors": "".join(auth_errors)}
            )

    def move_hosts(
        self,
        host_names: Sequence[HostName],
        target_folder: Folder,
        *,
        pprint_value: bool,
        pending_changes: PendingChanges,
        acting_user: LoggedInUser,
    ) -> None:
        auth_errors = []
        for folder, host_names1 in self._group_hostnames_by_folder(host_names):
            try:
                # FIXME: this is not transaction safe, might get partially finished...
                folder.move_hosts(
                    host_names1,
                    target_folder,
                    pprint_value=pprint_value,
                    pending_changes=pending_changes,
                    acting_user=acting_user,
                )
            except MKAuthException as e:
                auth_errors.append(
                    _("<li>Cannot move hosts from folder %(folder)s: %(error)s</li>")
                    % {"folder": folder.alias_path(), "error": e}
                )
        self._invalidate_search()
        if auth_errors:
            raise MKAuthException(
                _("Some hosts could not be moved:<ul>%(errors)s</ul>")
                % {"errors": "".join(auth_errors)}
            )

    def _group_hostnames_by_folder(
        self, host_names: Sequence[HostName]
    ) -> list[tuple[Folder, list[HostName]]]:
        by_folder: dict[str, list[Host]] = {}
        for host_name in host_names:
            host = self.load_host(host_name)
            by_folder.setdefault(host.folder().path(), []).append(host)

        return [
            (hosts[0].folder(), [_host.name() for _host in hosts]) for hosts in by_folder.values()
        ]

    def _search_hosts_recursively(self, in_folder: Folder) -> dict[HostName, Host]:
        hosts = self._search_hosts(in_folder)
        for subfolder in in_folder.subfolders():
            hosts.update(self._search_hosts_recursively(subfolder))
        return hosts

    def _search_hosts(self, in_folder: Folder) -> dict[HostName, Host]:
        if not in_folder.permissions.may("read", self._acting_user):
            return {}

        found = {}
        host_attributes = self.tree.all_host_attributes()
        for host_name, host in in_folder.hosts().items():
            if self._criteria[".name"] and not host_attribute_matches(
                self._criteria[".name"], host_name
            ):
                continue

            # Compute inheritance
            effective = host.effective_attributes()

            # Check attributes
            dont_match = False
            for attrname, attr in host_attributes.items():
                if attrname in self._criteria and not attr.filter_matches(
                    self._criteria[attrname], effective.get(attrname), host_name
                ):
                    dont_match = True
                    break

            if not dont_match:
                found[host_name] = host

        return found

    def _invalidate_search(self) -> None:
        self._found_hosts = None


def parent_folder_chain(origin: SearchFolder | Folder) -> list[Folder]:
    folders = []
    folder = origin.parent()
    while folder:
        folders.append(folder)
        folder = folder.parent()
    return folders[::-1]


@dataclass(frozen=True)
class HostEditResult:
    """What editing a host changed, as far as the change log has to know.

    ``counterpart_hosts`` are the hosts whose relations change as a side effect of the edit (see
    :func:`_relation_counterpart_hosts`); their core configuration has to be updated with it.
    """

    diff: str
    affected_sites: Sequence[SiteId]
    counterpart_hosts: Sequence[HostName]


class Host:
    """Class representing one host that is managed via Setup. Hosts are contained in Folders."""

    def __init__(
        self,
        folder: Folder,
        host_name: HostName,
        attributes: HostAttributes,
        cluster_nodes: Sequence[HostName] | None,
    ) -> None:
        super().__init__()
        self.effective_attributes = EffectiveAttributes(self._compute_effective_attributes)
        self.permissions = PermissionChecker(self._user_needs_permission)
        self._folder = folder
        self._name = host_name
        self.attributes = attributes
        self._cluster_nodes = cluster_nodes
        self._cached_host_tags: None | dict[TagGroupID, TagID] = None

    @override
    def __repr__(self) -> str:
        return "Host(%r)" % (self._name)

    def drop_caches(self) -> None:
        self.effective_attributes.drop_caches()
        self._cached_host_tags = None

    # .--------------------------------------------------------------------.
    # | ELEMENT ACCESS                                                     |
    # '--------------------------------------------------------------------'

    def id(self) -> HostName:
        return self.name()

    def ident(self) -> str:
        return self.name()

    def name(self) -> HostName:
        return self._name

    def alias(self) -> str | None:
        # Alias cannot be inherited, so no need to use effective_attributes()
        return self.attributes.get("alias")

    def folder(self) -> Folder:
        return self._folder

    def object_ref(self) -> ObjectRef:
        return ObjectRef(ObjectRefType.Host, self.name())

    def locked(self) -> bool | str:
        return self.folder().locked_hosts()

    def need_unlocked(self) -> None:
        self.folder().need_unlocked_hosts()

    def is_cluster(self) -> bool:
        return self._cluster_nodes is not None

    def cluster_nodes(self) -> Sequence[HostName] | None:
        return self._cluster_nodes

    def is_offline(self) -> bool:
        return self.tag(TagGroupID("criticality")) == "offline"

    def site_id(self) -> SiteId:
        return self.attributes.get("site") or self.folder().site_id()

    def parents(self) -> Sequence[HostName]:
        return self.effective_attributes().get("parents", [])

    def locked_by(self) -> GlobalIdent | None:
        # locked_by cannot be inherited, so no need to use effective_attributes()
        locked = self.attributes.get("locked_by")
        if locked and len(locked) == 3:
            # convert list/tuple to dict structure
            return GlobalIdent(
                site_id=locked[0],
                program_id=locked[1],
                instance_id=locked[2],
            )
        return None

    def tag_groups(self) -> Mapping[TagGroupID, TagID]:
        """Compute tags from host attributes
        Each tag attribute may set multiple tags.  can set tags (e.g. the SiteAttribute)
        """

        if self._cached_host_tags is not None:
            return self._cached_host_tags  # Cached :-)

        tag_groups: dict[TagGroupID, TagID] = {}
        effective = self.effective_attributes()
        for attr in self._folder.tree.all_host_attributes().values():
            value = effective.get(attr.name())
            tag_groups.update(attr.get_tag_groups(value))

        # When a host as been configured not to use the agent and not to use
        # SNMP, it needs to get the ping tag assigned.
        # Because we need information from multiple attributes to get this
        # information, we need to add this decision here.
        # Skip this in case no-ip is configured: A ping check is useless in this case
        if (
            tag_groups[TagGroupID("snmp_ds")] == TagID("no-snmp")
            and tag_groups[TagGroupID("agent")] == TagID("no-agent")
            and tag_groups[TagGroupID("address_family")] != TagID("no-ip")
        ):
            tag_groups[TagGroupID("ping")] = TagID("ping")

        self._cached_host_tags = tag_groups
        return tag_groups

    # TODO: Can we remove this?
    def tags(self) -> set[TagID]:
        # The pre 1.6 tags contained only the tag group values (-> chosen tag id),
        # but there was a single tag group added with it's leading tag group id. This
        # was the internal "site" tag that is created by HostAttributeSite.
        tags = {v for k, v in self.tag_groups().items() if k != TagGroupID("site")}
        tags.add(TagID("site:%s" % self.tag_groups()[TagGroupID("site")]))
        return tags

    def is_ping_host(self) -> bool:
        return self.tag_groups().get(TagGroupID("ping")) == TagID("ping")

    def tag(self, taggroup_name: TagGroupID) -> TagID | None:
        effective = self.effective_attributes()
        attribute_name = "tag_" + taggroup_name
        value = effective.get(attribute_name)
        if isinstance(value, str):
            return TagID(value)
        return None

    def discovery_failed(self) -> bool:
        return self.attributes.get("inventory_failed", False)

    def is_waiting_for_discovery(self) -> bool:
        return self.attributes.get("waiting_for_discovery", False)

    def validation_errors(self) -> list[str]:
        if hooks.registered("validate-host"):
            errors = []
            for hook in hooks.get("validate-host"):
                try:
                    hook.handler(self)
                except MKUserError as e:
                    errors.append("%s" % e)
            return errors
        return []

    def _compute_effective_attributes(self) -> HostAttributes:
        effective = self.folder().effective_attributes()
        effective.update(self.attributes)
        effective["labels"] = self.labels()
        return effective

    def labels(self) -> Labels:
        """Returns the aggregated labels for the current host

        The labels of all parent folders and the host are added together. When multiple
        objects define the same tag group, the nearest to the host wins."""
        labels: dict[str, str] = {}

        all_attributes = self._folder.tree.all_host_attributes()

        def set_attribute_labels(
            labels: dict[str, str],
            object_attributes: HostAttributes,
            all_attributes: Mapping[str, ABCHostAttribute],
        ) -> None:
            for name, value in object_attributes.items():
                attr = all_attributes.get(name)
                if attr and (attr_labels := attr.labels(value)):
                    labels.update(attr_labels)

        for obj in parent_folder_chain(self.folder()) + [self.folder()]:
            labels.update(obj.attributes.get("labels", {}).items())
            set_attribute_labels(labels, obj.attributes, all_attributes)

        labels.update(self.attributes.get("labels", {}).items())
        set_attribute_labels(labels, self.attributes, all_attributes)

        return {key: value for key, value in labels.items() if value != LABEL_CLEAR_VALUE}

    def groups(self) -> tuple[set[_ContactgroupName], set[_ContactgroupName], bool]:
        return self.folder().groups(self)

    def _user_needs_permission(
        self, how: Literal["read", "write"], acting_user: LoggedInUser
    ) -> None:
        if how == "write" and acting_user.may("wato.all_folders"):
            return

        if how == "read" and acting_user.may("wato.see_all_folders"):
            return

        if how == "write":
            acting_user.need_permission("wato.edit_hosts")

        if self.is_contact(acting_user):
            return

        if len(self.groups()[0]) > 0:
            group_sentence = _(
                "To get access, ensure your user is in a contact "
                "group specified in the host's permissions: <b>%(contact_groups)s</b>."
            ) % {"contact_groups": ", ".join(self.groups()[0])}
        else:
            group_sentence = _(
                "Access is restricted, but no contact groups are assigned in the host's permissions."
            )

        raise MKAuthException(
            _("You cannot edit the configuration for host '<b>%(host)s</b>'. %(group_sentence)s")
            % {"host": self.name(), "group_sentence": group_sentence}
        )

    def is_contact(self, user_: LoggedInUser) -> bool:
        permitted_groups, _host_contact_groups, _use_for_services = self.groups()
        return any(group in permitted_groups for group in user_.contact_groups)

    def edit_url(self) -> str:
        return _makeuri_to_wato(
            [
                ("mode", "edit_host"),
                ("folder", self.folder().path()),
                ("host", self.name()),
            ]
        )

    def params_url(self) -> str:
        return _makeuri_to_wato(
            [
                ("mode", "object_parameters"),
                ("folder", self.folder().path()),
                ("host", self.name()),
            ]
        )

    def services_url(self) -> str:
        return _makeuri_to_wato(
            [
                ("mode", "inventory"),
                ("folder", self.folder().path()),
                ("host", self.name()),
            ]
        )

    def clone_url(self) -> str:
        return _makeuri_to_wato(
            [
                ("mode", "newcluster" if self.is_cluster() else "newhost"),
                ("folder", self.folder().path()),
                ("clone", self.name()),
            ]
        )

    def clone_attributes(self) -> HostAttributes:
        attributes = self.attributes.copy()
        # The clone's counterparts were never told about these relations, so carrying the rows
        # over would leave every one of them one-sided.
        attributes.pop("relations", None)
        if is_locked_by_config_bundle(self.locked_by()):
            attributes.pop("locked_by", None)
            attributes.pop("locked_attributes", None)
        return attributes

    # .--------------------------------------------------------------------.
    # | MODIFICATIONS                                                      |
    # |                                                                    |
    # | These methods are for being called by actual Setup modules when they|
    # | want to modify hosts. See details at the comment header in Folder. |
    # '--------------------------------------------------------------------'

    def apply_edit(
        self,
        attributes: HostAttributes,
        cluster_nodes: Sequence[HostName] | None,
        *,
        acting_user: LoggedInUser,
    ) -> HostEditResult:
        """Apply the changes to the host. This method does not save the changes to file!

        The result is what :meth:`add_edit_host_change` needs to log the change.
        """
        # 1. Check preconditions
        if attributes.get("contactgroups") != self.attributes.get("contactgroups"):
            self._need_folder_write_permissions(acting_user)
        self.permissions.need_permission("write", acting_user)
        self.need_unlocked()

        folder = self.folder()
        _need_edit_accepted(self, attributes)
        _validate_contact_group_modification(
            _get_cgconf_from_attributes(self.attributes)["groups"],
            _get_cgconf_from_attributes(attributes)["groups"],
            acting_user,
        )
        stored_relations = self.attributes.get("relations", [])
        links = _relations_to_store(self.name(), attributes.get("relations", []), stored_relations)
        # Only a new link is refused: a host taken over by Quick setup keeps saving what it
        # stores, and dropping a relation stores nothing on it.
        if adds_links(relations_or_empty(stored_relations), links):
            self.need_relations_writable()

        # Normalize the way the mirror is planned from it - an empty list is no attribute at all,
        # not a stored empty one - and leave the caller's dictionary alone while doing so.
        attributes = attributes.copy()
        store_relations(attributes, links)

        diff = diff_attributes(self.attributes, self._cluster_nodes, attributes, cluster_nodes)

        counterparts = _relation_counterpart_hosts(folder.tree, stored_relations, links)

        # 2. Actual modification
        stored_site = self.site_id()
        self.attributes = attributes
        self._cluster_nodes = cluster_nodes
        if self.site_id() != stored_site:
            # Judged on the relations the host keeps, which it only has once they are applied.
            _need_relatable_from(self.site_id(), [self], counterpart_resolver(folder))
        affected_sites = list(
            {self.site_id(), stored_site, *(host.site_id() for host in counterparts)}
        )

        return HostEditResult(
            diff=diff,
            affected_sites=affected_sites,
            counterpart_hosts=[host.name() for host in counterparts],
        )

    def add_edit_host_change(
        self, edit: HostEditResult, *, pending_changes: PendingChanges
    ) -> None:
        pending_changes.add(
            Change(
                action_name="edit-host",
                text=_l("Modified host %(host)s.") % {"host": self.name()},
                object_ref=self.object_ref(),
                diff_text=edit.diff,
                domains=[CORE_DOMAIN],
                domain_settings=_core_settings_hosts_to_update(
                    [self.name(), *edit.counterpart_hosts]
                ),
            ),
            ChangeScope.sites(edit.affected_sites),
        )

    def edit(
        self,
        attributes: HostAttributes,
        cluster_nodes: Sequence[HostName] | None,
        *,
        pprint_value: bool,
        pending_changes: PendingChanges,
        acting_user: LoggedInUser,
    ) -> None:
        """Save this host, and with it the other half of every relation it names.

        Every host is mutated in memory first and the folders are written afterwards, so anything
        that can be refused - a permission, a lock, a contradiction - is refused before the first
        file is written; what a refused save leaves behind in memory dies with the request. This
        host is validated before its counterparts, so a value the form got wrong is reported
        about the host the user is looking at.
        """
        stored_relations = relations_or_empty(self.attributes.get("relations", []))
        edit = self.apply_edit(attributes, cluster_nodes, acting_user=acting_user)
        relations = relations_or_empty(self.attributes.get("relations", []))
        counterparts = apply_relation_mirror(
            counterpart_resolver(self.folder()),
            self.name(),
            plan_relation_mirror(self.name(), stored_relations, relations),
            site_id=self.site_id(),
            acting_user=acting_user,
        )

        folders = relation_mirror_folders(
            [self, *(host for host, _mirrored in counterparts)], acting_user=acting_user
        )
        for folder in folders.values():
            folder.save_hosts(pprint_value=pprint_value, acting_user=acting_user)

        self.add_edit_host_change(edit, pending_changes=pending_changes)
        for counterpart, mirrored in counterparts:
            counterpart.add_relation_mirror_change(
                mirrored, self.name(), pending_changes=pending_changes
            )

    def update_attributes(
        self,
        changed_attributes: HostAttributes,
        *,
        pprint_value: bool,
        pending_changes: PendingChanges,
        acting_user: LoggedInUser,
    ) -> None:
        new_attributes = self.attributes.copy()
        new_attributes.update(changed_attributes)
        self.edit(
            new_attributes,
            self._cluster_nodes,
            pprint_value=pprint_value,
            pending_changes=pending_changes,
            acting_user=acting_user,
        )

    def clean_attributes(
        self,
        attrnames_to_clean: Sequence[str],
        *,
        pprint_value: bool,
        pending_changes: PendingChanges,
        acting_user: LoggedInUser,
    ) -> None:
        # 1. Check preconditions
        if "contactgroups" in attrnames_to_clean:
            self._need_folder_write_permissions(acting_user)
        if "relations" in attrnames_to_clean:
            # The only way to drop a relation is Host.edit(), which takes the other half with it.
            raise MKUserError(
                None, _("Relations are stored on both hosts and cannot be cleaned up in bulk.")
            )
        counterpart_sites: set[SiteId] = set()
        if "site" in attrnames_to_clean:
            folder = self.folder()
            if (folder_site := folder.site_id()) != self.site_id():
                counterpart_sites = _need_relatable_from(
                    folder_site, [self], counterpart_resolver(folder)
                )
        self.need_unlocked()

        old_attrs = self.attributes
        old_nodes = self._cluster_nodes
        old_site = self.site_id()

        # 2. Actual modification
        self.attributes = attributes_without(self.attributes, attrnames_to_clean)
        self.folder().save_hosts(pprint_value=pprint_value, acting_user=acting_user)

        pending_changes.add(
            Change(
                action_name="edit-host",
                text=_l("Removed explicit attributes of host %(host)s.") % {"host": self.name()},
                object_ref=self.object_ref(),
                diff_text=diff_attributes(
                    old_attrs, old_nodes, self.attributes, self._cluster_nodes
                ),
                domains=[CORE_DOMAIN],
                domain_settings=_core_settings_hosts_to_update([self.name()]),
            ),
            ChangeScope.sites({old_site, self.site_id(), *counterpart_sites}),
        )

    def _need_folder_write_permissions(self, acting_user: LoggedInUser) -> None:
        if not self.folder().permissions.may("write", acting_user):
            raise MKAuthException(
                _(
                    "Sorry. In order to change the permissions of a host you need write "
                    "access to the folder it is contained in."
                )
            )

    def clear_discovery_failed(self, *, pprint_value: bool, acting_user: LoggedInUser) -> None:
        # 1. Check preconditions
        # We do not check permissions. They are checked during the discovery.
        self.need_unlocked()

        # 2. Actual modification
        self.set_discovery_failed(False, pprint_value=pprint_value, acting_user=acting_user)

    def set_discovery_failed(
        self, how: bool = True, *, pprint_value: bool, acting_user: LoggedInUser
    ) -> None:
        # 1. Check preconditions
        # We do not check permissions. They are checked during the discovery.
        self.need_unlocked()

        # 2. Actual modification
        if how:
            if not self.attributes.get("inventory_failed"):
                self.attributes["inventory_failed"] = True
                self.folder().save_hosts(pprint_value=pprint_value, acting_user=acting_user)
        elif self.attributes.get("inventory_failed"):
            del self.attributes["inventory_failed"]
            self.folder().save_hosts(pprint_value=pprint_value, acting_user=acting_user)

    def rename_cluster_node(
        self,
        oldname: HostName,
        newname: HostName,
        *,
        pprint_value: bool,
        pending_changes: PendingChanges,
        acting_user: LoggedInUser,
    ) -> bool:
        # We must not check permissions here. Permissions
        # on the renamed host must be sufficient. If we would
        # fail here we would leave an inconsistent state
        if self._cluster_nodes is None:
            return False

        new_cluster_nodes = [str(e) for e in self._cluster_nodes]
        changed = rename_host_in_list(new_cluster_nodes, oldname, newname)
        if not changed:
            return False

        self._cluster_nodes = [HostName(h) for h in new_cluster_nodes]
        pending_changes.add(
            Change(
                action_name="rename-node",
                text=_l("Renamed cluster node from %(oldname)s into %(newname)s.")
                % {"oldname": oldname, "newname": newname},
                object_ref=self.object_ref(),
                domains=[CORE_DOMAIN],
            ),
            ChangeScope.sites([self.site_id()]),
        )
        self.folder().save_hosts(pprint_value=pprint_value, acting_user=acting_user)
        return True

    def rename_parent(
        self,
        oldname: HostName,
        newname: HostName,
        *,
        pprint_value: bool,
        pending_changes: PendingChanges,
        acting_user: LoggedInUser,
    ) -> bool:
        # Same is with rename_cluster_node()
        new_parents = [str(e) for e in self.attributes["parents"]]
        changed = rename_host_in_list(new_parents, oldname, newname)
        if not changed:
            return False

        self.attributes["parents"] = [HostName(h) for h in new_parents]
        pending_changes.add(
            Change(
                action_name="rename-parent",
                text=_l("Renamed parent from %(oldname)s into %(newname)s.")
                % {"oldname": oldname, "newname": newname},
                object_ref=self.object_ref(),
                domains=[CORE_DOMAIN],
            ),
            ChangeScope.sites([self.site_id()]),
        )
        self.folder().save_hosts(pprint_value=pprint_value, acting_user=acting_user)
        return True

    def rename_relation(
        self,
        oldname: HostName,
        newname: HostName,
        *,
        pending_changes: PendingChanges,
    ) -> bool:
        """Point this host's relations at a renamed host, in memory: unlike rename_parent(), the
        caller saves the folder, once for all hosts of it that name the renamed one.

        And no ``hosts_to_update`` either, like rename_parent() and rename_cluster_node(): a
        rename rewrites the host wherever it is named and records a change rebuilding the core
        of every site it touches (see :mod:`cmk.gui.watolib.host_rename`), so narrowing the
        update to the hosts known here could only leave one out.
        """
        links = relations_or_empty(self.attributes.get("relations", []))
        if oldname not in referenced_host_names(links):
            return False

        self.attributes["relations"] = [
            {**link, "host": newname} if link["host"] == oldname else link for link in links
        ]
        pending_changes.add(
            Change(
                action_name="rename-relation",
                text=_l("Renamed related host from %(oldname)s into %(newname)s.")
                % {"oldname": oldname, "newname": newname},
                object_ref=self.object_ref(),
                domains=[CORE_DOMAIN],
            ),
            ChangeScope.sites([self.site_id()]),
        )
        return True

    def need_relations_writable(self) -> None:
        """Refuse if no relation may be stored on this host.

        Quick setup re-creates the host on every edit of its bundle, which would drop the
        relation without a trace - from the related host as well, see
        :func:`_drop_relations_to`.
        """
        if is_locked_by_config_bundle(self.locked_by()):
            raise MKUserError(
                None,
                _("'%(host)s' is locked by Quick setup, so no relation can be stored on it.")
                % {"host": self.name()},
            )

    def writable_relations(self, links: Sequence[RelationLink]) -> RelationsValue:
        """This host's links, refusing if ``links`` may not be written onto it.

        Dropping a half is not refused: it stores nothing on this host, so Quick setup has
        nothing to lose. A value that cannot be read is refused: read as no links at all, it
        would be replaced by the one link written, and every other counterpart of this host would
        keep a half this host no longer stores.
        """
        if adds_links(relations_or_empty(self.attributes.get("relations", [])), links):
            self.need_relations_writable()
        return relations_or_user_error(self.attributes.get("relations", []), owner=self.name())

    def stores_relations_about(self, other: HostName, links: Sequence[RelationLink]) -> bool:
        """Whether this host already says exactly ``links`` about ``other``.

        Asked before mutating anything, so that a save which changes nothing here needs nothing
        from this host - not its lock, not its folder.
        """
        about_other = [
            link
            for link in relations_or_empty(self.attributes.get("relations", []))
            if link["host"] == other
        ]
        return same_links(about_other, links)

    def set_relations_about(
        self, other: HostName, links: Sequence[RelationLink], *, acting_user: LoggedInUser
    ) -> HostEditResult | None:
        """Make this host's relations about ``other`` be exactly ``links``, or nothing to do.

        The whole truth about the pair is replaced rather than merged - that is what turns a
        flipped direction into one write and what makes two concurrent edits of the same relation
        converge (see :func:`cmk.gui.watolib.hosts_and_folders.plan_relation_mirror`).

        Unlike rename_relation(), which follows an already authorized rename and must not fail
        halfway, this is a user changing another host's configuration on purpose - so it goes
        through apply_edit() like any other edit of this host, and like it does not save.
        """
        if self.stores_relations_about(other, links):
            return None

        # Only a new link is refused: a save that re-states a pair this host already agrees with
        # must not become impossible because the host was taken over by Quick setup afterwards.
        stored = self.writable_relations(links)
        wanted = [*(link for link in stored if link["host"] != other), *links]

        attributes = self.attributes.copy()
        attributes["relations"] = wanted
        return self.apply_edit(attributes, self._cluster_nodes, acting_user=acting_user)

    def add_relation_mirror_change(
        self, edit: HostEditResult, related_to: HostName, *, pending_changes: PendingChanges
    ) -> None:
        """Log the mirrored write under this host, not only under the one that was edited."""
        pending_changes.add(
            Change(
                action_name="mirror-relation",
                text=_l("Updated the relation to host %(host)s.") % {"host": related_to},
                object_ref=self.object_ref(),
                diff_text=edit.diff,
                domains=[CORE_DOMAIN],
                domain_settings=_core_settings_hosts_to_update(
                    [self.name(), *edit.counterpart_hosts]
                ),
            ),
            ChangeScope.sites(edit.affected_sites),
        )

    def rename(self, new_name: HostName, *, pending_changes: PendingChanges) -> None:
        pending_changes.add(
            Change(
                action_name="rename-host",
                text=_l("Renamed host from %(old_name)s into %(new_name)s.")
                % {"old_name": self.name(), "new_name": new_name},
                object_ref=self.object_ref(),
                prevent_discard_changes=True,
                domains=[CORE_DOMAIN],
            ),
            ChangeScope.sites([self.site_id(), omd_site()]),
        )
        self._name = new_name


def attributes_without(attributes: HostAttributes, names: Collection[str]) -> HostAttributes:
    remaining = attributes.copy()
    for name in names:
        if name in remaining:
            # Mypy can not help here with the dynamic key access
            del remaining[name]  # type: ignore[misc]
    return remaining


def diff_attributes(
    left_attributes: Mapping[str, object],
    left_cluster_nodes: Sequence[HostName] | None,
    right_attributes: Mapping[str, object],
    right_cluster_nodes: Sequence[HostName] | None,
) -> str:
    """Diff two sets of host attributes, masking secrets"""
    # The diff has no type infomation, so in order to detect secrets, we have to mask them before
    # diffing. However, all masked secrets look the same in the diff, so then we couldn't detect
    # the changes anymore.
    # To add them manually, see if masking changes the diff. If so, secrets must have changed.
    (left_attributes := dict(left_attributes)).pop("meta_data", None)
    if left_cluster_nodes:
        left_attributes["nodes"] = left_cluster_nodes
    (right_attributes := dict(right_attributes)).pop("meta_data", None)
    if right_cluster_nodes:
        right_attributes["nodes"] = right_cluster_nodes

    unmasked_diff = make_diff(left_attributes, right_attributes)
    masked_diff = make_diff(
        left_masked := mask_attributes(left_attributes),
        right_masked := mask_attributes(right_attributes),
    )

    if unmasked_diff == masked_diff:
        # no special treatment needed
        return make_diff_text(left_masked, right_masked)

    return (masked_diff + "\n" if masked_diff else "") + _("Redacted secrets changed.")


def _validate_contact_group_modification(
    old_groups: Sequence[_ContactgroupName],
    new_groups: Sequence[_ContactgroupName],
    acting_user: LoggedInUser,
) -> None:
    """Verifies if a user is allowed to modify the contact groups.

    A user must not be member of all groups assigned to a host/folder, but a user can only add or
    remove the contact groups if he is a member of.

    This is necessary to provide the user a consistent experience: In case he is able to add a
    group, he should also be able to remove it. And vice versa.
    """
    if diff_groups := set(old_groups) ^ set(new_groups):
        _must_be_in_contactgroups(diff_groups, acting_user)


def _must_be_in_contactgroups(
    cgs: Collection[_ContactgroupName], acting_user: LoggedInUser
) -> None:
    """Make sure that the user is in all of cgs contact groups

    This is needed when the user assigns contact groups to
    objects. He may only assign such groups he is member himself.
    """
    if acting_user.may("wato.all_folders"):
        return

    if not cgs:
        return  # No contact groups specified

    users = userdb.load_users()
    user_cgs = [] if acting_user.id not in users else users[acting_user.id]["contactgroups"]
    for c in cgs:
        if c not in user_cgs:
            raise MKAuthException(
                _(
                    "Sorry, you cannot assign the contact group '<b>%(contact_group)s</b>' "
                    "because you are not member in that group. Your groups are: <b>%(user_groups)s</b>"
                )
                % {"contact_group": c, "user_groups": ", ".join(user_cgs)}
            )


def call_hook_hosts_changed(folder: Folder) -> None:
    if hooks.registered("hosts-changed"):
        hosts = collect_hosts(folder.all_hosts_recursively())
        hooks.call("hosts-changed", hosts)

    # The same with all hosts!
    if hooks.registered("all-hosts-changed"):
        hosts = collect_all_hosts(folder.tree)
        hooks.call("all-hosts-changed", hosts)


# This hook is called in order to determine the errors of the given
# hostnames. These informations are used for displaying warning
# symbols in the host list and the host detail view
# Returns dictionary { hostname: [errors] }
def validate_all_hosts(
    tree: FolderTree, hostnames: Sequence[HostName], force_all: bool = False
) -> dict[HostName, list[str]]:
    if hooks.registered("validate-all-hosts") and (len(hostnames) > 0 or force_all):
        hosts_errors: dict[HostName, list[str]] = {}
        all_hosts = collect_all_hosts(tree)

        if force_all:
            hostnames = list(all_hosts.keys())

        for name in hostnames:
            eff = all_hosts[name]
            errors = []
            for hook in hooks.get("validate-all-hosts"):
                try:
                    hook.handler(eff, all_hosts)
                except MKUserError as e:
                    errors.append("%s" % e)
            hosts_errors[name] = errors
        return hosts_errors
    return {}


def collect_all_hosts(tree: FolderTree) -> Mapping[HostName, CollectedHostAttributes]:
    """Every host of the installation with its effective attributes and its edit URL.

    Loads the whole folder tree and computes both per host, and it is not memoized - pass it
    lazily and do not call it before you know that something consumes the result. Where the
    hosts are at hand already, use :func:`collect_hosts` instead of walking the tree again.
    """
    return collect_hosts(tree.root_folder().all_hosts_recursively())


def collect_hosts(hosts: Mapping[HostName, Host]) -> Mapping[HostName, CollectedHostAttributes]:
    hosts_attributes = {}
    for host_name, host in hosts.items():
        # Mypy can currently not help here (we have dynamic attributes, so we can not map
        # explicitly). Would need something more powerful than typed dicts to clean this up.
        hosts_attributes[host_name] = CollectedHostAttributes(host.effective_attributes())  # type: ignore[misc]
        hosts_attributes[host_name]["path"] = host.folder().path()
        hosts_attributes[host_name]["edit_url"] = host.edit_url()
    return hosts_attributes


@request_memoize()
def get_folder_title_path(tree: FolderTree, path: PathWithoutSlash) -> list[str]:
    """Return a list with all the titles of the paths'
    components, e.g. "muc/north" -> [ "Main", "Munich", "North" ]"""
    return tree.folder(path).title_path()


@request_memoize()
def folder_title_path(
    tree: FolderTree, path: PathWithoutSlash, acting_user: LoggedInUser
) -> str | None:
    """The titles down to this folder, for a reader outside Setup that names it to a user.

    None when this user has no such folder: one the local Setup does not know, which is the
    ordinary case for a host of a remote site keeping a hierarchy of its own, or one kept from
    them. Answering by path lets a caller holding one - a monitoring page reading the config file
    a host is defined in, say - know nothing about how folders are stored or titled.
    """
    if tree.config.wato_hide_folders_without_read_permissions:
        # Which folders a user may know of takes the whole tree to answer, since one they may not
        # read is still theirs to see while a folder below it is. Memoized, so however many rows
        # ask, the walk happens once.
        return all_folder_title_paths(tree, acting_user).get(path)
    try:
        return tree.folder(path).alias_path(show_main=False)
    except MKGeneralException:
        return None


@request_memoize()
def all_folder_title_paths(
    tree: FolderTree, acting_user: LoggedInUser
) -> Mapping[PathWithoutSlash, str]:
    """Every folder this user may know of, titled the way `folder_title_path` titles one.

    Kept apart from asking for a single title because the two do not cost the same: one title
    instantiates that folder's own chain, all of them walk the tree. Both are memoized for the
    request, which is what makes either safe to ask per table row.

    Which folders a user may know of is `recursive_subfolder_choices`' answer rather than a second
    reading of the same rule: it is the one that keeps a folder whose subfolder is visible, and the
    one Setup's own folder choices go by. Only an installation that hides the folders a user may
    not read has to ask it, and only that installation pays for the permission check per folder.
    """
    if not tree.config.wato_hide_folders_without_read_permissions:
        return {
            path: folder.alias_path(show_main=False) for path, folder in tree.all_folders().items()
        }
    return {
        path: tree.folder(path).alias_path(show_main=False)
        for path, _indented_title in tree.folder_choices_fulltitle(acting_user)
    }


def may_read_host(
    tree: FolderTree,
    host_name: HostName,
    path: PathWithoutSlash | None,
    acting_user: LoggedInUser,
) -> bool:
    """Whether this user may open the host in Setup, for a reader outside Setup linking to it.

    False when the local Setup does not know the host, which is the ordinary case for a host added
    straight to the monitoring core or owned by a remote site. A caller that knows the folder the
    host is configured in passes its path, so only that folder is read: asked per table row,
    looking the host up by name alone would scan the whole tree for every host Setup does not
    know. Without one, the host is looked up by name.
    """
    if path is None:
        host = tree.host(host_name)
    elif (folder := tree.all_folders().get(path)) is not None:
        host = folder.host(host_name)
    else:
        host = None
    return host is not None and host.permissions.may("read", acting_user)


class FolderReader:
    """Setup's folders as one user sees them, for a reader outside Setup.

    The tree is read once from the given config, so all questions of one request are answered
    from the same tree: the title lookups are memoized per tree, so the rows of one response walk
    it at most once.
    """

    def __init__(self, config: FolderTreeConfigSource, acting_user: LoggedInUser) -> None:
        self._tree = make_folder_tree(config)
        self._acting_user = acting_user

    def title_of(self, path: PathWithoutSlash) -> str | None:
        return folder_title_path(self._tree, path, self._acting_user)

    def all_titles(self) -> Mapping[PathWithoutSlash, str]:
        return all_folder_title_paths(self._tree, self._acting_user)

    def may_read_host(self, host_name: str, path: PathWithoutSlash | None) -> bool:
        return may_read_host(self._tree, HostName(host_name), path, self._acting_user)


def _ensure_trailing_slash(path: str) -> PathWithSlash:
    """Ensure one single trailing slash on a pathname.

    Examples:
        >>> _ensure_trailing_slash('/foo/bar')
        '/foo/bar/'

        >>> _ensure_trailing_slash('/foo/bar/')
        '/foo/bar/'

        >>> _ensure_trailing_slash('/foo/bar//')
        '/foo/bar/'

    Args:
        path: A pathname

    Returns:
        A pathname with a single trailing slash

    """
    return path.rstrip("/") + "/"


def rebuild_folder_lookup_cache(config: Config) -> None:
    """Rebuild folder lookup cache around ~5AM
    This needs to be done, since the cachefile might include outdated/vanished hosts"""

    localtime = time.localtime()
    if not (localtime.tm_hour == 5 and localtime.tm_min < 5):
        return

    make_folder_tree(config).folder_lookup_cache.rebuild_outdated(max_age=300)


@dataclass(frozen=True)
class HostActionMenuEntry:
    """A host action menu item contributed by a feature module.

    ``ident`` doubles as the URL variable flag passed from the folder view to the
    ``host_action_menu`` ajax endpoint, where ``render`` produces the menu item.
    """

    ident: str
    is_shown: Callable[[Host, Folder | SearchFolder], bool]
    render: Callable[[HostName, str], None]


class HostActionMenuRegistry(Registry[HostActionMenuEntry]):
    @override
    def plugin_name(self, instance: HostActionMenuEntry) -> str:
        return instance.ident


host_action_menu_registry = HostActionMenuRegistry()


def ajax_popup_host_action_menu(ctx: PageContext) -> None:
    hostname = ctx.request.get_validated_type_input_mandatory(HostName, "hostname")
    host = make_folder_tree(ctx.config).host(hostname)
    if host is None:
        html.show_error(_('"%(hostname)s" is not a valid host name') % {"hostname": hostname})
        return

    # Clone host
    if ctx.request.get_str_input("show_clone_link"):
        html.open_a(href=host.clone_url())
        html.static_icon(StaticIcon(IconNames.insert))
        html.write_text_permissive(_("Clone host"))
        html.close_a()

    form_name: str = "hosts"

    # Remove TLS registration
    if ctx.request.get_str_input("show_remove_tls_link"):
        remove_tls_options: dict[str, str | dict[str, str]] = confirmed_form_submit_options(
            title=_('Remove TLS registration of host "%(hostname)s"') % {"hostname": hostname},
            message=remove_tls_registration_help(),
            confirm_text=_("Remove"),
            warning=True,
        )
        html.open_a(
            href=None,
            **ClickAction(
                action="confirmed_form_submit_for_single_host",
                arguments={
                    "form_name": form_name,
                    "button_name": "_remove_tls_registration_from_selection",
                    "options": json.dumps(remove_tls_options),
                },
            ).data_attributes(),
        )
        html.static_icon(StaticIcon(IconNames.tls, emblem="remove"))
        html.write_text_permissive(_("Remove TLS registration"))
        html.close_a()

    for entry in host_action_menu_registry.values():
        if ctx.request.get_str_input(entry.ident):
            entry.render(hostname, form_name)


def find_usages_of_contact_group_in_hosts_and_folders(
    name: GroupName, folder: Folder
) -> list[tuple[str, str]]:
    used_in = []
    for subfolder in folder.subfolders():
        used_in += find_usages_of_contact_group_in_hosts_and_folders(name, subfolder)

    if name in folder.attributes.get("contactgroups", {}).get("groups", []):
        used_in.append(
            (_("Folder: %(folder)s") % {"folder": folder.alias_path()}, folder.edit_url())
        )

    for host in folder.hosts().values():
        if name in host.attributes.get("contactgroups", {}).get("groups", []):
            used_in.append((_("Host: %(host)s") % {"host": host.name()}, host.edit_url()))

    return used_in


@dataclass(frozen=True)
class FolderSiteStats:
    hosts: dict[SiteId, set[Host]]
    folders: dict[SiteId, set[Folder]]

    @classmethod
    def build(cls, root: Folder) -> Self:
        hosts: dict[SiteId, set[Host]] = defaultdict(set)
        folders: dict[SiteId, set[Folder]] = defaultdict(set)
        cls._walk_folder_tree(root, hosts, folders)
        return cls(hosts, folders)

    @staticmethod
    def _walk_folder_tree(
        folder: Folder, hosts: dict[SiteId, set[Host]], folders: dict[SiteId, set[Folder]]
    ) -> None:
        folders[folder.site_id()].add(folder)
        for host in folder.hosts().values():
            hosts[host.site_id()].add(host)
        for subfolder in folder.subfolders():
            FolderSiteStats._walk_folder_tree(subfolder, hosts, folders)


class ValidateEditHost(Protocol):
    """Must not look at the relations: the relation mirror passes the stored attributes of a
    host for an edit of its relations."""

    def __call__(
        self,
        folder_site_id: SiteId,
        host_name: HostName,
        attributes: HostAttributes,
        sites: SiteConfigurations,
        /,
    ) -> None: ...


class ValidateCreateHosts(Protocol):
    def __call__(
        self,
        entries: Sequence[tuple[HostName, HostAttributes, Sequence[HostName] | None]],
        site_id: SiteId,
        sites: SiteConfigurations,
        /,
    ) -> None: ...


class ValidateCreateSubfolder(Protocol):
    def __call__(
        self, folder: Folder, attributes: HostAttributes, sites: SiteConfigurations, /
    ) -> None: ...


class ValidateEditFolder(Protocol):
    def __call__(
        self, folder: Folder, new_attributes: HostAttributes, sites: SiteConfigurations, /
    ) -> None: ...


class ValidateMoveHosts(Protocol):
    def __call__(
        self,
        folder: Folder,
        host_names: Iterable[HostName],
        target_folder: Folder,
        sites: SiteConfigurations,
        /,
    ) -> None: ...


class ValidateMoveSubfolderTo(Protocol):
    def __call__(
        self, subfolder: Folder, target_folder: Folder, sites: SiteConfigurations, /
    ) -> None: ...


class ValidateHostRelation(Protocol):
    def __call__(
        self, site_id: SiteId, other_site_id: SiteId, sites: SiteConfigurations, /
    ) -> None: ...


@dataclass
class FolderValidatorRegistry:
    """Validation of Setup folder and host changes

    An operation is refused by the first of its validators raising MKUserError. The
    validators get the site configurations passed explicitly: they are the part of the
    config the validations (customer assignments of sites) are based on, and the
    validators must not rely on a request context being around (e.g.
    cmk-post-rename-site runs them unattended).
    """

    edit_host: list[ValidateEditHost] = field(default_factory=list)
    create_hosts: list[ValidateCreateHosts] = field(default_factory=list)
    create_subfolder: list[ValidateCreateSubfolder] = field(default_factory=list)
    edit_folder: list[ValidateEditFolder] = field(default_factory=list)
    move_hosts: list[ValidateMoveHosts] = field(default_factory=list)
    move_subfolder_to: list[ValidateMoveSubfolderTo] = field(default_factory=list)
    host_relation: list[ValidateHostRelation] = field(default_factory=list)


folder_validator_registry = FolderValidatorRegistry()


def strip_hostname_whitespace_chars(host: str) -> str:
    return host.strip(" \n\t\r")
