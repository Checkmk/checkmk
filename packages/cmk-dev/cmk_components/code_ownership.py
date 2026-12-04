#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
# TODO: typing debt imported with cmk-werk-zeug, burn it down
# mypy: disable-error-code="explicit-any"

"""Components and code ownership as declared by a repository's OWNERS files"""

import asyncio
import logging
import re
import subprocess
import tomllib
from collections import defaultdict
from collections.abc import Iterable, Mapping, MutableMapping, Sequence
from pathlib import Path, PurePosixPath
from typing import Any, Literal, Protocol

from pydantic import BaseModel, Json, model_validator


def _log() -> logging.Logger:
    """Returns the logger instance to use here"""
    return logging.getLogger("trickkiste.code_ownership")


class Component(BaseModel):
    component_id: str
    display_name: str | None = None  # will be derived from component_id if not available
    previous_name: str | None = None
    type: Literal["Component", "System", "Process"]
    description: str | None = None
    has_support_component: bool = False
    members_required: int
    code_location: Sequence[str] | None
    external_code_location: Sequence[str] | None
    component_owner_email: str  # component owner as in Jira - is code owner, too
    code_owners_email: Sequence[str]
    product_managers: Sequence[str] = ()
    tier: int | None = None

    @staticmethod
    def component_id_from(display_name: str) -> str:
        """Returns an FS safe, lowercase variant of a display name"""
        return (
            display_name.lower()
            .replace(" - ", "_")
            .replace("/", "_")
            .replace(",", "_")
            .replace(" ", "_")
            .replace("-", "_")
            .replace("&", "_and_")
            .replace("__", "_")
            .replace("__", "_")
        )

    @property
    def name(self) -> str:
        """Returns the display name if given, otherwise derives it from the component_id"""
        return self.display_name or self.display_name_from(self.component_id)

    @staticmethod
    def display_name_from(component_id: str) -> str:
        """To be used only if display name not explicitly given"""
        return component_id.replace("_", " ").title().replace(" And ", " and ")

    @staticmethod
    def sanatized_description(raw_description: str) -> str:
        return "\n".join(
            line
            for raw_line in raw_description.splitlines()
            if (line := raw_line.rstrip()).strip() != "-"
        ).strip()

    def dump_rich(self) -> str:
        description = self.description and self.description.splitlines()[0].strip(" -")
        rich_description = f" / [italic]{description}[/]" if description else ""
        return (
            rf"[bold cyan]{self.name}[/] [gray]\[{self.component_id}][/]"
            f"{rich_description}"
        )

    @model_validator(mode="before")
    @classmethod
    def fix_component_model(cls, obj: Json[dict[str, Any]]) -> Json[dict[str, Any]]:
        if "description" in obj:
            obj["description"] = cls.sanatized_description(obj["description"])
        if "checkmk_component" in obj:
            obj["display_name"] = obj["checkmk_component"]
            del obj["checkmk_component"]
        if "support_component" in obj:
            obj["has_support_component"] = bool(obj["support_component"])
            del obj["support_component"]
        if "number_required" in obj:
            obj["members_required"] = obj["number_required"]
            del obj["number_required"]
        return obj


class RepoSource(Protocol):
    """Read access to the files of a repository

    Paths are relative to the repository root. `file_content()` raises `FileNotFoundError` for a
    file that does not exist.
    """

    async def list_files(self) -> Sequence[PurePosixPath]: ...

    async def file_content(self, file_path: PurePosixPath) -> str: ...


class LocalRepo:
    """A repository checkout as it is on disk, including untracked and uncommitted files

    Files ignored by git are left out, and so are the files of submodules.
    """

    def __init__(self, root: Path) -> None:
        """Files are read from the checkout at @root, which must be its toplevel"""
        self._root = root.resolve()
        # Below the toplevel, git lists paths relative to @root while OWNERS files reference paths
        # relative to the toplevel.
        toplevel = subprocess.run(
            ("git", "rev-parse", "--show-toplevel"),
            cwd=self._root,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
        ).stdout.rstrip("\n")
        if Path(toplevel) != self._root:
            raise ValueError(f"Not the toplevel of a git checkout: {root}")

    async def list_files(self) -> Sequence[PurePosixPath]:
        command = ("git", "ls-files", "-z", "--cached", "--others", "--exclude-standard")
        process = await asyncio.create_subprocess_exec(
            *command,
            cwd=self._root,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await process.communicate()
        if process.returncode:
            raise subprocess.CalledProcessError(process.returncode, command, stdout, stderr)
        # git also lists deleted files, submodules and nested repositories, and does not know
        # whether a symlink points to a directory.
        return sorted(
            PurePosixPath(name)
            for name in stdout.decode().split("\0")
            if name and (self._root / name).is_file()
        )

    async def file_content(self, file_path: PurePosixPath) -> str:
        # A file outside the checkout is not part of the repository
        if not (path := (self._root / file_path).resolve()).is_relative_to(self._root):
            raise FileNotFoundError(file_path)
        return path.read_text(encoding="utf-8")


# Keys of lookups by directory: hashing a tuple is much faster than hashing a new PurePosixPath
type _DirectoryParts = tuple[str, ...]


class CodeOwnership:
    """Provides information about code ownership and components based on the OWNERS files and
    component-info.toml files of a repository.
    While the implementation herein is based on custom inference rather than relying on the official
    Gerrit Code Owners REST API endpoints
    (see https://android-review.googlesource.com/plugins/code-owners/Documentation/rest-api.html)
    it still needs to return the same information as the plugin is being used in Gerrit for suggesting
    reviewers.
    """

    class Entry(BaseModel):
        """Reflects one entry in an OWNERS file, which can be either a directory or a per-file entry."""

        # note: currently we use `noparent` for validation only (we expect it to be set on all entries)
        #       but it's not taken into account when it comes to path -> component mapping
        noparent: bool = False
        components: set[str] = set()

    def __init__(self, repo: RepoSource) -> None:
        """Ownership is inferred from the files in @repo"""
        self._repo = repo
        self._component_root_directory = PurePosixPath("component_owners")
        self._components: MutableMapping[str, Component] = {}
        self._all_components_loaded = False  # set only if _all_ components loaded
        # this maps `OWNERS-directory` -> (`per-file pattern` -> [`Component``])
        self._entries: Mapping[_DirectoryParts, Mapping[str, CodeOwnership.Entry]] = {}

    async def all_components_info(
        self, *, with_code_locations: bool = False
    ) -> Mapping[str, Component]:
        """Get comprehensive component data.

        This method:
        1. Parses component names from self._component_root_directory paths
        2. Retrieves owner and member information for each component
        3. Extracts meta information from comments in OWNERS_DEFINITION files
        4. Returns a cohesive data structure

        Returns:
            Dictionary with component names as keys and component data as values.
            Each component data includes 'owners', 'members', 'definition_file', 'all_emails',
            and 'meta_info' keys. The 'meta_info' contains 'description' and 'raw_comments'
            parsed from the beginning comments of the OWNERS_DEFINITION file.
        """
        await self._ensure_all_components_loaded()
        if with_code_locations:
            await self._ensure_all_entries_loaded()
        return self._components

    async def owners_files(self) -> list[PurePosixPath]:
        """The OWNERS files that apply to their directory, sorted

        Like in Gerrit's find-owners backend, these are the files named exactly `OWNERS`. Files with
        a prefix or suffix, such as `OWNERS_DEFINITION`, take effect only when imported.
        """
        return sorted(path for path in await self._repo.list_files() if path.name == "OWNERS")

    async def code_locations(self, component_name: str) -> Sequence[str] | None:
        """List all paths that belong to a specific component.

        Args:
            component_name: Name of the component

        Returns:
            List of directory paths that belong to the component
        """
        await self._ensure_all_entries_loaded()
        return (
            await self._component_details(
                self._component_root_directory / component_name / "OWNERS_DEFINITION"
            )
        ).code_location

    async def components_for_path(self, file_path: PurePosixPath) -> list[str]:
        """Get the components that own a specific file path.

        This method finds the most specific OWNERS file that applies to the given path
        and extracts the component names from its content.

        Args:
            file_path: Repository-relative path (e.g., "core_component/core_file.py")

        Returns:
            Sorted component names, empty if no component owns the path
        """
        await self._ensure_all_entries_loaded()
        return list(self._query(file_path)[1])

    async def _component_details(self, definition_file: PurePosixPath) -> Component:
        """Reads OWNERS_DEFINITION and component_info.toml"""
        if (component_id := definition_file.parent.name) not in self._components:
            definition_file_content = await self._repo.file_content(definition_file)

            owners_emails = [
                line
                for raw in definition_file_content.splitlines()
                if (line := raw.split("#", 1)[0].strip())
            ]
            info_file = definition_file.with_name("component_info.toml")
            try:
                meta_info = tomllib.loads(await self._repo.file_content(info_file))
            except FileNotFoundError:
                # a component in the making may lack it - its owners still count
                # astrein: disable=logging-named-placeholder
                _log().warning("%s missing, %s gets defaults", info_file, component_id)
                meta_info = {"type": "Component", "description": "", "members_required": 0}
            self._components[component_id] = Component(
                component_id=component_id,
                display_name=meta_info.get("display_name") or None,
                previous_name=meta_info.get("previous_name") or None,
                type=meta_info["type"],
                description=meta_info["description"],
                has_support_component=meta_info.get("has_support_component") or False,
                members_required=meta_info["members_required"],
                code_location=[],
                external_code_location=meta_info.get("external_code_location") or None,
                component_owner_email=owners_emails[0],
                code_owners_email=owners_emails[1:],
                product_managers=meta_info.get("product_managers", ()),
                tier=meta_info.get("tier"),
            )

        return self._components[component_id]

    async def _ensure_all_components_loaded(self) -> None:
        # components can be partially loaded, so we skip
        if self._all_components_loaded:
            return

        for definition_file in (
            path for path in (await self._repo.list_files()) if path.name == "OWNERS_DEFINITION"
        ):
            _log().debug((await self._component_details(definition_file)).dump_rich())
        self._all_components_loaded = True

    async def _ensure_all_entries_loaded(self) -> Iterable[str]:
        # in case we have one entry we have them all..
        if self._entries:
            return []

        issues: list[str] = []
        entries: MutableMapping[_DirectoryParts, MutableMapping[str, CodeOwnership.Entry]] = (
            defaultdict(lambda: defaultdict(CodeOwnership.Entry))
        )
        for owners_file in await self.owners_files():
            reported_file = gerrit_path(owners_file)
            content = await self._repo.file_content(owners_file)
            for line in (
                clean for raw in content.splitlines() if (clean := raw.split("#", 1)[0].strip())
            ):
                # Whitespace is handled as in Gerrit's find-owners parser.
                if per_file := re.fullmatch(r"per-file\s+([^=]*)=(.*)", line):
                    globs = per_file[1].strip()
                    # Gerrit rejects empty globs, and prefixed with `**/` one would match any path.
                    if not re.fullmatch(r"[^\s,=]+(\s*,\s*[^\s,=]+)*", globs):
                        issues.append(f"Invalid line in {reported_file}: {line!r}")
                        continue
                    pattern, rule = ",".join(re.split(r"\s*,\s*", globs)), per_file[2].strip()
                else:
                    pattern, rule = "", line
                issues.extend(
                    f"{reported_file}: `per-file` glob starting with `/` never matches: {glob}"
                    for glob in pattern.split(",")
                    if glob.startswith("/")
                )
                issues.extend(
                    f"{reported_file}: invalid `per-file` glob never matches: {glob}"
                    for glob in pattern.split(",")
                    if _glob_regex(glob) is None
                )

                if re.fullmatch(r"set\s+noparent", rule):
                    entries[owners_file.parent.parts][pattern].noparent = True
                    continue

                if not (definition_match := re.fullmatch(r"file:\s*/(.*/OWNERS_DEFINITION)", rule)):
                    issues.append(f"Invalid line in {reported_file}: {line!r}")
                    continue
                try:
                    component = await self._component_details(PurePosixPath(definition_match[1]))
                except FileNotFoundError:
                    # Skip the line entirely, as if it were absent.
                    issues.append(f"{reported_file}: file not found: {line}")
                    continue
                entries[owners_file.parent.parts][pattern].components.add(component.component_id)
                component.code_location = [
                    *(component.code_location or []),
                    f"{gerrit_path(owners_file.parent)}/{pattern}".rstrip("/"),
                ]
        self._entries = entries
        return issues

    def _query(self, file_path: PurePosixPath) -> tuple[str | None, Sequence[str], Sequence[str]]:
        # start with full path and then go up directory by directory, checking for matching entries
        parts = file_path.parts
        for i in range(len(parts), -1, -1):
            if entries := self._entries.get(parts[:i]):
                relative_path = PurePosixPath(*parts[i:])
                # check all pattern, with "" being the whole directory as the last one
                for per_file_path, entry in sorted(entries.items(), reverse=True):
                    if not per_file_path or _matches_per_file_pattern(relative_path, per_file_path):
                        return (
                            f"{gerrit_path(PurePosixPath(*parts[:i]))}:{per_file_path}",
                            sorted(entry.components),
                            [
                                mail
                                for component_id in entry.components
                                for component in (self._components[component_id],)
                                for mail in (
                                    component.component_owner_email,
                                    *(component.code_owners_email or []),
                                )
                            ],
                        )
        return None, [], []


def gerrit_path(path: PurePosixPath) -> str:
    """How results show a repository path: absolute like on Gerrit, the root as empty string"""
    return "".join(f"/{part}" for part in path.parts)


def _matches_per_file_pattern(relative_path: PurePosixPath, pattern: str) -> bool:
    """Whether a `per-file` pattern matches a path relative to the OWNERS file's directory

    Follows Gerrit's find-owners backend: the pattern is a comma-separated list of globs, each
    implicitly prefixed with `{**/,}`, so it applies in all subdirectories as well.
    """
    return any(
        (regex := _glob_regex(glob)) is not None
        and re.fullmatch(f"(?:.*/)?(?:{regex})", relative_path.as_posix()) is not None
        for glob in pattern.split(",")
    )


def _glob_regex(glob: str) -> str | None:
    """The regular expression for @glob in Java NIO's glob syntax, which Gerrit matches paths
    with, or None if Java rejects @glob, in which case Gerrit never matches it"""
    try:
        re.compile(regex := _translate_glob(glob))
    except ValueError, re.error:
        return None
    return regex


def _translate_glob(glob: str) -> str:
    regex = []
    in_group = False
    for token in re.findall(r"\\.|\*\*|\[[^\]]*\]|.", glob, flags=re.DOTALL):
        match token:
            case "\\" | "[":
                raise ValueError("nothing to escape or class not closed")
            case "**" | "*" | "?":
                regex.append({"**": ".*", "*": "[^/]*", "?": "[^/]"}[token])
            case "{" if in_group:
                raise ValueError("groups do not nest")
            case "{":
                in_group = True
                regex.append("(?:")
            case "," if in_group:
                regex.append("|")
            case "}" if in_group:
                in_group = False
                regex.append(")")
            case _ if token.startswith("["):
                regex.append(_class_regex(token[1:-1]))
            case _:  # a character, possibly escaped
                regex.append(re.escape(token[-1]))
    if in_group:
        raise ValueError("group not closed")
    return "".join(regex)


def _class_regex(members: str) -> str:
    if "/" in members:
        raise ValueError("a class never matches the separator")
    negation = "^" if members.startswith("!") else ""
    escaped = re.sub(r"[\\\[^&~|]", r"\\\g<0>", members.removeprefix("!"))
    return f"(?!/)[{negation}{escaped}]"
