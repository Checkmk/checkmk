#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from collections.abc import Mapping, Sequence
from typing import cast, Final

from cmk.events.notify_types import (
    NotificationParameterID,
    NotificationParameterItem,
    NotifyPlugin,
    NotifyPluginParamsDict,
    PluginNameWithParameters,
)
from cmk.gui.watolib.notification_parameter import with_secrets_as_passwords

MASKED_PASSWORD: Final = "******"


def mask_passwords(value: object) -> object:
    """The value with the password of every explicit password replaced by MASKED_PASSWORD

    Nothing else is changed, so the value can be shown and saved again as it is.
    """
    match value:
        case ("cmk_postprocessed", "explicit_password", (str(password_id), str())):
            return ("cmk_postprocessed", "explicit_password", (password_id, MASKED_PASSWORD))
        case Mapping():
            return {k: mask_passwords(v) for k, v in value.items()}
        case tuple():
            return tuple(mask_passwords(v) for v in value)
        case list():
            return [mask_passwords(v) for v in value]
        case _:
            return value


def masked_notify_plugin(
    parameters: Mapping[str, Mapping[NotificationParameterID, NotificationParameterItem]],
    notify_plugin: NotifyPlugin,
) -> PluginNameWithParameters:
    """The notification method of a rule with its parameters, their passwords masked

    Raises:
        SecretInUnknownFormat: if a saved secret has an unknown format
    """
    method, parameter_id = notify_plugin
    if parameter_id is None or (item := parameters.get(method, {}).get(parameter_id)) is None:
        return (method, None)
    return (
        method,
        cast(
            NotifyPluginParamsDict,
            mask_passwords(with_secrets_as_passwords(method, item)["parameter_properties"]),
        ),
    )


class MaskedPasswordWithoutStoredValue(Exception):
    """A masked password was sent where no saved password can take its place"""


def contains_masked_password(value: object) -> bool:
    """Whether a password of the value is MASKED_PASSWORD"""
    try:
        restore_masked_passwords(value, None)
    except MaskedPasswordWithoutStoredValue:
        return True
    return False


def restore_masked_passwords(value: object, stored: object) -> object:
    """Replace the masked passwords in value by the passwords saved at the same position

    The REST API returns passwords masked. A client that sends a rule back unchanged sends the
    masked passwords, which mean "keep the saved password".

    Raises:
        MaskedPasswordWithoutStoredValue: if there is no saved password for a masked password
    """
    match value:
        case ("cmk_postprocessed", "explicit_password", (str(), str(password))) if (
            password == MASKED_PASSWORD
        ):
            match stored:
                case ("cmk_postprocessed", "explicit_password", (str(), str())):
                    return stored
                case _:
                    raise MaskedPasswordWithoutStoredValue
        case Mapping():
            stored_items = stored if isinstance(stored, Mapping) else {}
            return {k: restore_masked_passwords(v, stored_items.get(k)) for k, v in value.items()}
        case tuple() | list():
            stored_elements: Sequence[object] = (
                stored
                if isinstance(stored, tuple | list) and len(stored) == len(value)
                else [None] * len(value)
            )
            restored = [restore_masked_passwords(v, s) for v, s in zip(value, stored_elements)]
            return tuple(restored) if isinstance(value, tuple) else restored
        case _:
            return value
