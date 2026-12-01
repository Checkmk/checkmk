#!/usr/bin/env python3
# Copyright (C) 2024 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

"""Provide an interface to the automation helper"""

import logging
from collections.abc import Sequence
from pathlib import Path
from typing import assert_never, Final, override

import requests

from cmk.automations.backends._base import (
    arguments_with_timeout,
    AutomationExecutor,
    LocalAutomationResult,
)
from cmk.automations.internal import AutomationID
from cmk.automations.models.helper import (
    AUTOMATION_HELPER_BASE_URL,
    AUTOMATION_HELPER_SOCKET_RELATIVE_PATH,
    AutomationPayload,
    AutomationResponse,
)
from cmk.ccc.exceptions import MKGeneralException
from cmk.ccc.i18n import _
from cmk.ccc.site import get_omd_config
from cmk.utils import paths
from cmk.utils.unixsocket_http import ConnectRetries
from cmk.utils.unixsocket_http import make_session as make_unixsocket_session

logger = logging.getLogger(__name__)


def automation_helper_enabled(omd_root: Path) -> bool:
    return get_omd_config(omd_root)["CONFIG_AUTOMATION_HELPER"] == "on"


class AutomationHelperUnavailable(MKGeneralException):
    """Raised when the automation helper service cannot be reached."""


# The automation enforces a given timeout itself and answers with a proper error message (see
# arguments_with_timeout). The socket timeout of the request only frees the caller when the
# helper cannot do that, e.g. because its process hangs, so it fires this much later.
_RESPONSE_TIMEOUT_MARGIN: Final = 60

# While the helper restarts, e.g. during an activation on a remote site, it cannot be reached
# for a moment.
_CONNECT_RETRIES: Final = ConnectRetries(count=10, interval=1.0)


class HelperExecutor(AutomationExecutor):
    _SOCKET_PATH = paths.omd_root.joinpath(AUTOMATION_HELPER_SOCKET_RELATIVE_PATH)
    _BASE_URL: Final = AUTOMATION_HELPER_BASE_URL

    @override
    def execute(
        self,
        command: AutomationID,
        args: Sequence[str],
        stdin: str,
        timeout: int | None,
        *,
        for_cmk_version: str,
    ) -> LocalAutomationResult:
        session = make_unixsocket_session(
            self._SOCKET_PATH,
            self._BASE_URL,
            connect_retries=_CONNECT_RETRIES,
        )

        payload = AutomationPayload(
            name=command,
            args=arguments_with_timeout(args, timeout),
            stdin=stdin,
            log_level=logger.getEffectiveLevel(),
            for_cmk_version=for_cmk_version,
        ).model_dump(mode="json")

        try:
            response = session.post(
                f"{self._BASE_URL}/automation",
                json=payload,
                timeout=None if timeout is None else timeout + _RESPONSE_TIMEOUT_MARGIN,
            )
        except requests.Timeout:
            raise AutomationHelperUnavailable(
                _(
                    "The automation helper did not answer within %(timeout)d seconds. "
                    "Possibly the service <tt>automation-helper</tt> hangs, "
                    "please check the state of the site services."
                )
                % {"timeout": (timeout or 0) + _RESPONSE_TIMEOUT_MARGIN}
            )
        except requests.ConnectionError as e:
            raise AutomationHelperUnavailable(
                _(
                    "Could not connect to automation helper. "
                    "Possibly the service <tt>automation-helper</tt> is not started, "
                    "please make sure that all site services are started. "
                    "Tried to connect via <tt>%(socket_path)s</tt>. Reported error was: %(error)s."
                )
                % {"socket_path": self._SOCKET_PATH, "error": e}
            )
        response.raise_for_status()
        response_data = AutomationResponse.model_validate(response.json())

        match response_data.serialized_result_or_error_code:
            case str():
                return LocalAutomationResult(
                    exit_code=0,
                    output=response_data.serialized_result_or_error_code,
                    command_description=self.command_description(
                        command, args, timeout, for_cmk_version=for_cmk_version
                    ),
                    error=response_data.stderr,
                )
            case int():
                return LocalAutomationResult(
                    exit_code=response_data.serialized_result_or_error_code,
                    output=response_data.stdout,
                    command_description=self.command_description(
                        command, args, timeout, for_cmk_version=for_cmk_version
                    ),
                    error=response_data.stderr,
                )
            case _:
                assert_never(response_data.serialized_result_or_error_code)

    @override
    def command_description(
        self,
        command: AutomationID,
        args: Sequence[str],
        timeout: int | None,
        *,
        for_cmk_version: str,
    ) -> str:
        return repr(
            {
                "command": command,
                "args": arguments_with_timeout(args, timeout),
                "for_cmk_version": for_cmk_version,
            }
        )
