#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
import logging

from playwright.sync_api import expect, Locator

logger = logging.getLogger(__name__)


class DualListHelper:
    """Represent a dual list: the lists 'Available options' and 'Selected options' and the
    buttons that move options between them.

    The form specs show a multiple choice with many elements as a dual list.
    """

    def __init__(self, name: str, container: Locator) -> None:
        """Initialize the dual list.

        Args:
            name: The name of the dual list, for the log and the error messages.
            container: The locator of an element that holds exactly one dual list.
        """
        self.__name = name
        self.__container = container

    @property
    def available_options(self) -> Locator:
        return self.__container.get_by_role("listbox", name="Available options")

    @property
    def selected_options(self) -> Locator:
        return self.__container.get_by_role("listbox", name="Selected options")

    def add(self, options: list[str]) -> None:
        """Move the options from 'Available options' to 'Selected options'.

        Args:
            options: The texts of the options to move.
        """
        logger.info("Selecting options %s (using dual list: '%s')", options, self.__name)
        self.available_options.select_option(label=options)
        self.__container.get_by_role("button", name="Add >", exact=True).click()
        for option in options:
            expect(
                self.selected_options.get_by_role("option", name=option, exact=True),
                message=f"Option '{option}' not in 'Selected options' of '{self.__name}'",
            ).to_be_attached()
            expect(
                self.available_options.get_by_role("option", name=option, exact=True),
                message=f"Option '{option}' still in 'Available options' of '{self.__name}'",
            ).not_to_be_attached()
