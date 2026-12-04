#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""Define command interfaces for performing server-side actions.

Each command should have a skinny interface for easy testing. One interface for each command group.
Each command returns a CommandOutcome: for how many targets it was sent, and the sites that did
not answer, whose targets were skipped.
"""

import datetime as dt
from collections.abc import Sequence
from typing import Protocol

from cmk.ccc.user import UserId
from cmk.gui.livestatus_utils.commands.downtimes import RecurMode
from cmk.gui.monitor.command import CommandOutcome, ModifiableAttribute

from ._models import ServiceTarget


class ServiceRescheduler(Protocol):
    def reschedule(
        self, targets: Sequence[ServiceTarget], *, start: dt.datetime, spread: dt.timedelta
    ) -> CommandOutcome:
        """Force an active check for each visible target on its site.

        The checks are spread evenly from start over the given span.
        """
        ...


class ServiceNotifier(Protocol):
    def send_custom_notification(
        self,
        targets: Sequence[ServiceTarget],
        *,
        author: UserId,
        comment: str,
        forced: bool,
        broadcast: bool,
    ) -> CommandOutcome:
        """Send a custom notification for each visible target on its site."""
        ...


class ServiceCheckResultFaker(Protocol):
    def fake_check_result(
        self, targets: Sequence[ServiceTarget], *, state: int, output: str
    ) -> CommandOutcome:
        """Submit a check result for each visible target on its site."""
        ...


class ServiceAttributeModifier(Protocol):
    def toggle_attribute(
        self, targets: Sequence[ServiceTarget], attribute: ModifiableAttribute, *, enabled: bool
    ) -> CommandOutcome:
        """Enable or disable the attribute for each visible target."""
        ...

    def reset_modified_attributes(self, targets: Sequence[ServiceTarget]) -> CommandOutcome:
        """Undo what such toggles changed for each visible target."""
        ...


class ServiceAcknowledger(Protocol):
    def acknowledge(
        self,
        targets: Sequence[ServiceTarget],
        *,
        author: UserId,
        comment: str,
        sticky: bool,
        persistent: bool,
        notify: bool,
        expire_on: dt.datetime | None,
    ) -> CommandOutcome:
        """Acknowledge each visible target with a problem on its site.

        Raises SitesUnreachableError if none of the targets is found because their sites do
        not answer, else ServiceNotFoundError if none of them is found.
        """
        ...

    def remove_acknowledgements(self, targets: Sequence[ServiceTarget]) -> CommandOutcome:
        """Remove the acknowledgement of each visible target on its site.

        Raises SitesUnreachableError if nothing was removed and sites of the targets did not
        answer.
        """
        ...


class ServiceDowntimeScheduler(Protocol):
    def schedule_downtime(
        self,
        targets: Sequence[ServiceTarget],
        *,
        author: UserId,
        comment: str,
        start_time: dt.datetime,
        end_time: dt.datetime,
        recur: RecurMode,
        duration_minutes: int,
    ) -> CommandOutcome:
        """Schedule a downtime for each visible target on its site.

        Raises SitesUnreachableError if none of the targets is found because their sites do
        not answer, else ServiceNotFoundError if none of them is found.
        """
        ...

    def remove_downtimes(self, targets: Sequence[ServiceTarget]) -> CommandOutcome:
        """Remove the downtimes of the targets on their sites.

        Raises SitesUnreachableError if nothing was removed and sites of the targets did not
        answer.
        """
        ...


class ServiceCommenter(Protocol):
    def add_comment(
        self, targets: Sequence[ServiceTarget], *, author: UserId, comment: str
    ) -> CommandOutcome:
        """Add the comment to each visible target on its site.

        Raises SitesUnreachableError if none of the targets is found because their sites do
        not answer, else ServiceNotFoundError if none of them is found.
        """
        ...
