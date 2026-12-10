#!/usr/bin/env python3
# Copyright (C) 2023 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# mypy: disable-error-code="no-untyped-call"

import argparse
import datetime
import difflib
import json
import logging
import re
import sys
import tempfile
import textwrap
from collections.abc import Sequence
from email.headerregistry import Address
from email.message import EmailMessage
from pathlib import Path
from typing import NamedTuple

from git.exc import BadName, GitCommandError
from git.objects.base import IndexObject
from git.objects.blob import Blob
from git.objects.commit import Commit
from git.repo import Repo
from jinja2 import Environment, PackageLoader, select_autoescape, StrictUndefined, Template

from cmk.ccc.version import Version
from cmk.utils.mail import MailString, send_mail_sendmail, set_mail_headers
from cmk.werks.flavor.cmk import load_werk
from cmk.werks.flavor.cmk.models import Class, WerkV3
from cmk.werks.flavor.cmk.translator import WerkTranslator
from cmk.werks.flavor.cmk.version import version_from_defines_make

logger = logging.getLogger(__name__)


class Args(NamedTuple):
    repo_path: Path
    branch: str
    ref: str
    ref_fixup: str
    mail: str

    assume_no_notes_but: str

    do_send_mail: bool
    do_fetch_git_notes: bool
    do_push_git_notes: bool
    do_add_notes: bool

    @classmethod
    def new(cls, args: argparse.Namespace) -> Args:
        return Args(
            repo_path=args.repo_path.absolute(),
            branch=args.branch,
            ref=args.ref,
            ref_fixup=args.ref_fixup,
            mail=args.mail,
            assume_no_notes_but=args.assume_no_notes_but,
            do_send_mail=args.do_send_mail,
            do_fetch_git_notes=args.do_fetch_git_notes,
            do_push_git_notes=args.do_push_git_notes,
            do_add_notes=args.do_add_notes,
        )


DOMAIN = "lists.checkmk.com"
SEC_ADDRESS = Address(
    domain=DOMAIN,
    username="checkmk-werks-sec",
    display_name="Checkmk werks security",
)


def get_default_addresses(werk: WerkV3) -> list[Address]:
    """Only security werks are sent, the mailing lists of the werk levels are retired"""
    return [SEC_ADDRESS] if werk.class_ == Class.SECURITY else []


def replace_default_address(default: Address, mail: Address) -> Address:
    """
    >>> str(replace_default_address(SEC_ADDRESS, Address(addr_spec="timi@wf.com")))
    'Checkmk werks security <timi+checkmk-werks-sec%lists.checkmk.com@wf.com>'
    """
    return Address(
        username=f"{mail.username}+{default.username}%{default.domain}",
        domain=mail.domain,
        display_name=default.display_name,
    )


def build_mail_addresses(werk: WerkV3, args: Args) -> Sequence[Address]:
    addresses = get_default_addresses(werk)

    if args.mail:
        args_mail = Address(addr_spec=args.mail)
        addresses = [replace_default_address(addr, args_mail) for addr in addresses]

    return addresses


class File(NamedTuple):
    name: str
    path: str
    content: str

    @classmethod
    def new(cls, path: str, blob: IndexObject) -> File:
        return File(
            name=Path(path).name,
            path=path,
            content=blob.data_stream.read().decode("utf-8"),
        )


class WerkAdded(NamedTuple):
    file: File

    @property
    def action(self) -> str:
        return "created"


class WerkRemoved(NamedTuple):
    file: File

    @property
    def action(self) -> str:
        return "deleted"


class WerkModified(NamedTuple):
    file: File
    diff: str

    @property
    def action(self) -> str:
        return "adapted"


WerkChange = WerkModified | WerkAdded | WerkRemoved


class WerkCommit(NamedTuple):
    changes: list[WerkChange]
    commit: Commit


def load_werk_fixup(werk_commit: WerkCommit, change: WerkChange, repo: Repo, args: Args) -> WerkV3:
    try:
        if args.do_fetch_git_notes:
            git_notes_fetch(repo, args.ref_fixup, force=True)
        fixup = repo.git.notes(f"--ref={args.ref_fixup}", "show", werk_commit.commit)
    except GitCommandError as e:
        raise RuntimeError(
            f"""Can not load werk fixup
There was a error parsing a Werk, but the fixup could not be loaded. You should create one:
First check out {werk_commit.commit} and edit the werk {change.file.name} to fix the error.
Then execute the following commands:

    git fetch origin +refs/notes/{args.ref_fixup}:refs/notes/{args.ref_fixup}
    jq --null-input --rawfile werk_fixed_up {change.file.path} '{{"{change.file.path}": $werk_fixed_up}}' | git notes --ref {args.ref_fixup} add -F - {werk_commit.commit}
    git push origin refs/notes/{args.ref_fixup}

If there are multiple broken werks in this commit, look at the note created by this command and
manually add a seconds key for the second fixup.
Force pushing to refs/notes/{args.ref_fixup} should not be a problem. Once the fixed up mail was sent, the fixup note
can be safely removed or rewritten.
"""
        ) from e

    werk_content: str = json.loads(fixup)[change.file.path]
    return load_werk(file_content=werk_content, file_name=change.file.name)


def _is_werks_path(path: str) -> bool:
    return re.match(r".werks/\d+", path) is not None


def _werk_change(repo: Repo, meta: str, path: str) -> WerkChange:
    """Return the change of a werk from a line of git's raw diff format and its path."""

    def blob(object_id: str) -> Blob:
        # By its ID: Looking a path up in a tree reads the whole directory.
        return Blob(repo, bytes.fromhex(object_id))

    _old_mode, _new_mode, old_id, new_id, status = meta.split()
    if status == "A":
        return WerkAdded(File.new(path, blob(new_id)))
    if status == "D":
        return WerkRemoved(File.new(path, blob(old_id)))
    file = File.new(path, blob(new_id))
    werk_diff = "\n".join(
        difflib.ndiff(
            blob(old_id).data_stream.read().decode("utf-8").split("\n"),
            file.content.split("\n"),
        )
    )
    return WerkModified(file, werk_diff)


def _werk_changes(commits: Sequence[Commit]) -> dict[str, list[WerkChange]]:
    """Return the werk changes of the commits, by commit ID."""
    # Not GitPython's diff: It reads git's output in a thread of its own, which only logs its
    # errors, and it misreads some paths, so werks could silently get no mail. A renamed werk
    # is removed and added. One git process for all commits: Starting one per commit takes
    # longer than the diffs.
    changes: dict[str, list[WerkChange]] = {}
    if not commits:
        return changes
    repo = commits[0].repo
    with tempfile.TemporaryFile() as stdin:
        # Each commit against its first parent, merges, too
        stdin.write("".join(f"{c.hexsha} {c.parents[0].hexsha}\n" for c in commits).encode())
        stdin.seek(0)
        # --always lists every commit, also one without changes, so that a commit git leaves
        # out without an error is noticed below.
        output = repo.git.diff_tree(
            "--stdin", "--always", "-r", "-z", "--no-renames", "--", ".werks/", istream=stdin
        )
    fields = iter(output.split("\0"))
    commit_changes: list[WerkChange] = []
    for field in fields:
        if not field:  # The output ends with a NUL.
            continue
        if not field.startswith(":"):  # The ID of the next commit
            changes[field] = commit_changes = []
            continue
        path = next(fields)
        if _is_werks_path(path):
            commit_changes.append(_werk_change(repo, field, path))
    if missing := {commit.hexsha for commit in commits} - changes.keys():
        raise RuntimeError(f"git diff-tree left out the commits {sorted(missing)}")
    return changes


def get_changes(commits: Sequence[Commit]) -> list[WerkCommit]:
    """Return the werk changes of the commits that have some, in the order of the commits."""
    changes = _werk_changes(commits)
    return [
        WerkCommit(werk_changes, commit)
        for commit in commits
        if (werk_changes := changes.get(commit.hexsha))
    ]


def _noted_commits(repo: Repo, ref: str) -> set[str]:
    """Return the IDs of the objects with a note in ref."""
    # A line "<note> <annotated object>" per note
    return {line.split()[1] for line in repo.git.notes(f"--ref={ref}", "list").splitlines()}


def add_note(repo: Repo, commit: Commit, args: Args) -> None:
    now = datetime.datetime.now(datetime.UTC)
    note = f"Mail sent: {now.isoformat()}"
    repo.git.notes(f"--ref={args.ref}", "add", "-m", note, commit.hexsha)
    logger.info(
        "added note to commit %(hexsha)s: %(note)s", {"hexsha": commit.hexsha, "note": note}
    )


def get_werk_commits(repo: Repo, branch_name: str, args: Args) -> Sequence[WerkCommit]:
    # first we have to check if there are notes at all, otherwise we might send
    # mails for all existing commits if we forgot to fetch the notes. All notes at once:
    # Asking git for the note of each commit takes longer than the walk.
    noted = _noted_commits(repo, args.ref)
    if not noted and not args.assume_no_notes_but:
        raise RuntimeError(
            f"Could not find any notes with ref={args.ref}. "
            "You may use --do-fetch-git-notes to fetch them from remote. "
            "Or use the --assume-no-notes-but option"
        )

    logger.info("notes sanity check passed")

    if args.assume_no_notes_but:
        # make sure that assume_no_notes_but passes some sanity checks, otherwise we
        # might have a typo in assume_no_notes_but and send mails for all commits.
        try:
            assumed = repo.commit(args.assume_no_notes_but)
        except (KeyError, BadName) as e:
            raise RuntimeError(f"could not find commit {args.assume_no_notes_but}") from e
        # normally we check if the git commit has a note, but for testing purposes
        # we also want to ignore all notes, and specify the first commit with note
        # via git hash:
        noted = {assumed.hexsha}

        for commit in repo.iter_commits(branch_name):
            # there are faster ways to do this, but we want to have the same logic as in the main loop
            # TODO: think about adding a sanity check about the number of commits you have to step though?
            if commit.hexsha in noted:
                logger.info("assume_no_notes_but sanity check passed")
                break
        else:
            raise RuntimeError(f"{args.assume_no_notes_but} is not part of {branch_name}")

    unnoted = []
    for commit in repo.iter_commits(branch_name):
        logger.debug("checking commit %(commit)s", {"commit": commit})
        if commit.hexsha in noted:
            # found a note -> we already sent mails for this change, so we assume
            # all changes before this change are covered, we can stop searching for more.
            break
        unnoted.append(commit)
    else:
        raise RuntimeError(
            "Could not find any commit that has git notes attached to it.\n"
            f"Checked notes ref {args.ref} on branch {branch_name}. "
            f"Manually add a git notes, otherwise this script would send mails for every werk change made on branch {branch_name}."
        )

    # no note for these commits, so let's see if werks have been changed
    werk_changes = get_changes(unnoted)
    werk_changes.reverse()
    return werk_changes


def git_notes_fetch(repo: Repo, notes_ref: str, force: bool = False) -> None:
    force_str = "+" if force else ""
    try:
        repo.git.fetch("origin", f"{force_str}refs/notes/{notes_ref}:refs/notes/{notes_ref}")
    except Exception as e:
        local = repo.git.show_ref("--", notes_ref)
        remote = repo.git.ls_remote("origin", f"refs/notes/{notes_ref}")
        assert isinstance(remote, str)
        raise RuntimeError(
            f"""Could not fetch notes {notes_ref} from remote.
Maybe there were local changes to refs/notes/{notes_ref}, that were not pushed to the remote, but the
remote changed in the meantime. Now there is a conflict between the local and the remote notes.

Normally you want to fix this conflict by force accepting the remote state:
   git fetch origin +refs/notes/{notes_ref}:refs/notes/{notes_ref}

But be sure you know what you are doing, it might send out unwanted mails to
mailing-lists.

You can check out the different states with the following hashes:
local state:
{local}
remote state:
{remote}
"""
        ) from e


def git_notes_push(repo: Repo, args: Args) -> None:
    repo.git.push("origin", f"refs/notes/{args.ref}")


def send_mail(
    werk: WerkV3,
    base_version: str,
    change: WerkChange,
    template: Template,
    translator: WerkTranslator,
    args: Args,
) -> None:

    mail_addresses = build_mail_addresses(werk, args)

    for mail_address in mail_addresses:
        subject = f"[{base_version}] Checkmk Werk {werk.id} {change.action}: {werk.title}"
        message = template.render(
            werk=werk,
            werk_plaintext=change.file.content,
            component=translator.component_of(werk),
            class_=translator.class_of(werk),
            change=change,
            werk_modified=isinstance(change, WerkModified),
            werk_removed=isinstance(change, WerkRemoved),
        )

        mail = EmailMessage()
        mail.set_content(message, cte="quoted-printable")
        set_mail_headers(
            MailString(str(mail_address)),
            MailString(subject),
            MailString("noreply@checkmk.com"),  # keep this in sync with the mailing lists settings
            MailString(""),
            mail,
        )

        if args.do_send_mail:
            send_mail_sendmail(mail, MailString(str(mail_address)), MailString(""))
        else:
            sys.stdout.write(
                textwrap.indent(mail.as_string(), "DRY RUN: ", lambda line: True) + "\n"  # noqa: ARG005
            )


def _load_base_version(commit: Commit) -> str:
    defines_make = commit.tree / "defines.make"
    defines_make_version = version_from_defines_make(defines_make.data_stream.read())
    if defines_make_version is None:
        raise RuntimeError(f"Could not load version from defines.make in commit {commit}")
    # the version we read from defines.make is not the version this werk will be released with.
    # we can only use the baseversion of this version! everything else would be a lie!
    return str(Version.from_str(defines_make_version).base)


def main(argparse_args: argparse.Namespace) -> None:
    args = Args.new(argparse_args)

    logging.basicConfig(level=logging.INFO)
    logger.info("repo_path=%(repo_path)s", {"repo_path": args.repo_path})
    logger.info("branch=%(branch)s", {"branch": args.branch})
    logger.info("ref=%(ref)s", {"ref": args.ref})
    logger.info("ref_fixup=%(ref_fixup)s", {"ref_fixup": args.ref_fixup})

    env = Environment(
        loader=PackageLoader("cmk.utils.werks.mail", "templates"),
        autoescape=select_autoescape(),
        undefined=StrictUndefined,
    )
    template = env.get_template("mail.txt.jinja2")

    translator = WerkTranslator()

    repo = Repo(args.repo_path)

    if args.do_fetch_git_notes:
        git_notes_fetch(repo, args.ref)

    werk_commits = get_werk_commits(repo, args.branch, args)

    for werk_commit in werk_commits:
        # first lets loop over all werks in this commit, to parse all werks added/changed in this
        # commit. we want the setting of the note and sending of the mail as close as possible, so
        # we prepare all data in this first loop.
        change_with_werk = []
        for change in werk_commit.changes:
            logger.info(
                "Detected werk change in commit %(commit)s: %(file_name)s %(change_type)s",
                {
                    "commit": werk_commit.commit,
                    "file_name": change.file.name,
                    "change_type": change.__class__.__name__,
                },
            )
            if not isinstance(change, WerkAdded):
                # Only new werks are announced. Modifications, e.g. burning the version after a
                # release, would otherwise send a mail for every werk of that release again.
                logger.info("Not sending a mail, only added werks are sent")
                continue
            try:
                werk = load_werk(file_content=change.file.content, file_name=change.file.name)
            except Exception:
                logger.exception(
                    "Werk parsing failed for werk %(werk_path)s on branch %(branch)s "
                    "on commit %(commit)s, will try to load fixup",
                    {
                        "werk_path": change.file.path,
                        "branch": args.branch,
                        "commit": werk_commit.commit,
                    },
                )
                werk = load_werk_fixup(werk_commit, change, repo, args)
                logger.info("Successfully loaded fixup")

            change_with_werk.append((change, werk))

        # we add the note first, so maybe we will lose a werk mail
        # but this way we make sure we fail if the mail was already
        # sent out, as we can not add a second note (without -f)
        if args.do_add_notes:
            add_note(repo, werk_commit.commit, args)
        else:
            sys.stdout.write(f"DRY RUN: add note to commit {werk_commit.commit}\n")

        for change, werk in change_with_werk:
            if (werk_version := werk.version) is not None:
                base_version = str(Version.from_str(werk_version).base)
            else:
                base_version = _load_base_version(werk_commit.commit)
            send_mail(werk, base_version, change, template, translator, args)

        if args.do_push_git_notes:
            git_notes_push(repo, args)
