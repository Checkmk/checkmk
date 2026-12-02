#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import abc
import ast
import os
from collections.abc import Iterator, Sequence
from contextlib import contextmanager, suppress
from pathlib import Path

from cmk.ccc import fileio, store
from cmk.ccc.exceptions import MKGeneralException
from cmk.gui.exceptions import MKUserError
from cmk.gui.i18n import _


class ABCAppendStore[VT](abc.ABC):
    """Managing a file with structured data that can be appended in a cheap way

    The file holds basic python structures separated by "\\0".
    """

    separator = b"\0"

    @staticmethod
    @abc.abstractmethod
    def _serialize(entry: VT) -> object:
        """Prepare _VT objects for serialization

        Note:
            Abstract static methods do not make any sense.  This should
            either be a free function or on `entry : _VT`.

        Override this to execute some logic before repr()"""
        raise NotImplementedError

    @staticmethod
    @abc.abstractmethod
    def _deserialize(raw: object) -> VT:
        """Create _VT objects from serialized data

        Note:
            Abstract static methods do not make any sense.  This should
            either be a free function or on `entry : _VT`.

        Override this to execute some logic after literal_eval() to produce _VT objects"""
        raise NotImplementedError

    def __init__(self, path: Path) -> None:
        self._path = path

    def exists(self) -> bool:
        return self._path.exists()

    def __read(self) -> list[VT]:
        """Parse the file and return the entries"""
        try:
            with self._path.open("rb") as f:
                return [
                    self._deserialize(ast.literal_eval(entry.decode("utf-8")))
                    for entry in f.read().split(self.separator)
                    if entry
                ]
        except FileNotFoundError:
            return []
        except SyntaxError as e:
            raise MKUserError(
                None,
                _(
                    "The audit log cannot be shown because of "
                    "a syntax error in %(path)s.<br><br>Please review and fix the file "
                    "content or remove the file before you visit this page "
                    "again.<br><br>The problematic entry is:<br>%(entry)s"
                )
                % {"path": str(self._path), "entry": e.text},
            )

    def read(self) -> Sequence[VT]:
        with fileio.locked(self._path):
            return self.__read()

    def append(self, entry: VT) -> None:
        try:
            with (
                fileio.locked(self._path),
                _append_transaction(self._path),
                self._path.open("ab+") as f,
            ):
                f.write(repr(self._serialize(entry)).encode("utf-8") + self.separator)
                f.flush()
                os.fsync(f.fileno())
                self._path.chmod(0o660)
        except Exception as e:
            # The _append_transaction context manager re-raises the original exception
            # after attempting to truncate. We catch it here and wrap it.
            raise MKGeneralException(
                _('Cannot write file "%(path)s": %(error)s') % {"path": self._path, "error": e}
            ) from e

    @contextmanager
    def mutable_view(self) -> Iterator[list[VT]]:
        with fileio.locked(self._path):
            entries = self.__read()
            try:
                yield entries
            finally:
                # The file is replaced at once. When writing is interrupted, for example by the
                # request timeout, the file keeps either the previous or the new entries.
                store.save_bytes_to_file(
                    self._path,
                    b"".join(
                        repr(self._serialize(entry)).encode("utf-8") + self.separator
                        for entry in entries
                    ),
                )


@contextmanager
def _append_transaction(path: Path) -> Iterator[None]:
    """Truncates the file to its original size on any error."""
    try:
        original_size = path.stat().st_size
    except FileNotFoundError:
        original_size = 0

    try:
        yield
    except Exception:
        with suppress(OSError):
            os.truncate(path, original_size)
        raise
