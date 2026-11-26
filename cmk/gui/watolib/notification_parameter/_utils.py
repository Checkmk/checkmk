#!/usr/bin/env python3
# Copyright (C) 2024 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# mypy: disable-error-code="type-arg"

import copy
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import cast, Final, NamedTuple

from cmk.ccc.i18n import _
from cmk.events.notify_types import (
    NotificationParameterGeneralInfos,
    NotificationParameterID,
    NotificationParameterItem,
    NotificationParameterMethod,
)
from cmk.gui.form_specs import (
    get_visitor,
    process_validation_messages,
    RawDiskData,
    RawFrontendData,
    VisitorOptions,
)
from cmk.gui.logged_in import LoggedInUser
from cmk.gui.rest_api_types.notifications_rule_types import SecretInUnknownFormat
from cmk.gui.watolib.notifications import (
    need_notification_read_permissions,
    need_notification_write_permissions,
    NotificationParameterConfigFile,
)
from cmk.gui.watolib.sample_config import new_notification_parameter_id
from cmk.rulesets.internal.form_specs import migrate_to_internal_proxy
from cmk.rulesets.v1.form_specs import migrate_to_password
from cmk.utils import password_store

from ._registry import NotificationParameterRegistry

INTERNAL_TRANSFORM_ERROR = _("FormSpec and internal data structure mismatch")


@dataclass(frozen=True, kw_only=True)
class NotificationParameterDescription:
    ident: NotificationParameterID
    description: str


def _to_param_item(data: object) -> NotificationParameterItem:
    if not isinstance(data, dict):
        raise ValueError(INTERNAL_TRANSFORM_ERROR)

    try:
        general = data["general"]
        if not isinstance(general, dict):
            raise ValueError(INTERNAL_TRANSFORM_ERROR)

        return NotificationParameterItem(
            general=NotificationParameterGeneralInfos(
                description=general["description"],
                comment=general.get("comment", ""),
                docu_url=general.get("docu_url", ""),
            ),
            parameter_properties=data["parameter_properties"],
        )
    except KeyError as exc:
        raise ValueError from exc


def save_notification_parameter(
    registry: NotificationParameterRegistry,
    parameter_method: NotificationParameterMethod,
    data: RawFrontendData,
    *,
    object_id: NotificationParameterID | None,
    user: LoggedInUser,
    pprint_value: bool,
) -> NotificationParameterDescription:
    """Save a notification parameter set.

    Raises:
        FormSpecValidationError: if the data does not match the form spec
    """
    need_notification_write_permissions(user)
    user.need_permission(f"notification_plugin.{parameter_method}")

    form_spec = registry.form_spec(parameter_method)
    visitor = get_visitor(form_spec, VisitorOptions(migrate_values=True, mask_values=False))

    validation_errors = visitor.validate(data)
    process_validation_messages(validation_errors)

    disk_data = visitor.to_disk(data)
    item = _to_param_item(disk_data)

    parameter_id = (
        NotificationParameterID(object_id) if object_id else new_notification_parameter_id()
    )
    config_file = NotificationParameterConfigFile()
    notification_parameter = config_file.load_for_modification()
    notification_parameter.setdefault(parameter_method, {})[parameter_id] = item
    config_file.save(notification_parameter, pprint_value)

    return NotificationParameterDescription(
        ident=parameter_id, description=item["general"]["description"]
    )


def migrated_notification_parameter(
    registry: NotificationParameterRegistry,
    parameter_method: NotificationParameterMethod,
    parameter: object,
) -> object:
    """Return the parameter migrated by the form spec of its method"""
    visitor = get_visitor(
        registry.form_spec(parameter_method),
        VisitorOptions(migrate_values=True, mask_values=False),
    )
    # The form spec of the registry changes the value it is given
    return visitor.to_disk(RawDiskData(copy.deepcopy(parameter)))


def get_list_of_notification_parameter(
    parameter_method: NotificationParameterMethod,
    user: LoggedInUser,
) -> Sequence[NotificationParameterDescription]:
    need_notification_read_permissions(user)
    user.need_permission(f"notification_plugin.{parameter_method}")

    notification_parameter = NotificationParameterConfigFile().load_for_reading()
    return [
        NotificationParameterDescription(ident=k, description=v["general"]["description"])
        for k, v in notification_parameter.get(parameter_method, {}).items()
    ]


class NotificationParameter(NamedTuple):
    description: str
    data: Mapping


def get_notification_parameter(
    registry: NotificationParameterRegistry,
    parameter_id: NotificationParameterID,
    user: LoggedInUser,
) -> NotificationParameter:
    """Get notification parameter to supply to frontend.

    Raises:
        KeyError: if notification parameter with parameter_id doesn't exist.
    """
    need_notification_read_permissions(user)
    notification_parameter = NotificationParameterConfigFile().load_for_reading()
    method, item = next(
        (
            (method, item.get(parameter_id))
            for method, item in notification_parameter.items()
            if parameter_id in item
        ),
        (None, None),
    )
    if item is None or method is None:
        raise KeyError(parameter_id)

    user.need_permission(f"notification_plugin.{method}")

    form_spec = registry.form_spec(method)
    visitor = get_visitor(form_spec, VisitorOptions(migrate_values=True, mask_values=False))
    _, values = visitor.to_vue(RawDiskData(item))
    assert isinstance(values, Mapping)
    assert isinstance(item, Mapping)
    assert isinstance(item["general"], Mapping)
    return NotificationParameter(description=item["general"]["description"], data=values)


_PROXY_PATH: Final = ("proxy_url",)


def _secret_as_password(value: object) -> object:
    match value:
        case str(secret) | ("webhook_url" | "routing_key" | "ilert_api_key", str(secret)):
            return (
                "cmk_postprocessed",
                "explicit_password",
                (password_store.ad_hoc_password_id(), secret),
            )
        case ("store", str(store_id)):
            return "cmk_postprocessed", "stored_password", (store_id, "")
        case _:
            return value


def _auth_with_password(value: object) -> object:
    """The authentication of Jira or ServiceNow with its password or token as password"""
    match value:
        case ("auth_basic", {"password": password, **credentials}):
            return ("auth_basic", {**credentials, "password": migrate_to_password(password)})
        case ("auth_token", {"token": token, **credentials}):
            return ("auth_token", {**credentials, "token": migrate_to_password(token)})
        case _:
            return value


def _jira_with_auth_password(properties: object) -> object:
    """The Jira parameters with the password or token of their authentication as password

    Also for the user name and password saved before there was an authentication section.
    """
    match properties:
        case {"auth": auth, **rest}:
            return {**rest, "auth": _auth_with_password(auth)}
        case {"username": str(username), "password": password, **rest}:
            return {
                **rest,
                "auth": _auth_with_password(
                    ("auth_basic", {"username": username, "password": ("password", password)})
                ),
            }
        case _:
            return properties


_SECRET_MIGRATION_BY_METHOD: Final[
    Mapping[str, tuple[tuple[str, ...], Callable[[object], object]]]
] = {
    "cisco_webex_teams": (("webhook_url",), _secret_as_password),
    "ilert": (("ilert_api_key",), _secret_as_password),
    "jira_issues": ((), _jira_with_auth_password),
    "jsm_operations": (("password",), migrate_to_password),
    "mail": (("smtp", "auth", "password"), _secret_as_password),
    "msteams": (("webhook_url",), _secret_as_password),
    "opsgenie_issues": (("password",), migrate_to_password),
    "pagerduty": (("routing_key",), _secret_as_password),
    "pushover": (("api_key",), _secret_as_password),
    "servicenow": (("auth",), _auth_with_password),
    "signl4": (("password",), migrate_to_password),
    "slack": (("webhook_url",), _secret_as_password),
    "sms_api": (("password",), migrate_to_password),
    "spectrum": (("community",), _secret_as_password),
    "victorops": (("webhook_url",), _secret_as_password),
}


def _proxy_with_password(value: object) -> object:
    match value:
        case ("url", str()) | ("cmk_postprocessed", "explicit_proxy", str()):
            return migrate_to_internal_proxy(value)
        case _:
            return value


def _converted_at(
    value: object,
    path: Sequence[str],
    convert: Callable[[object], object],
) -> object:
    if not path:
        return convert(value)
    if not isinstance(value, Mapping) or path[0] not in value:
        return value
    return {**value, path[0]: _converted_at(value[path[0]], path[1:], convert)}


def with_secrets_as_passwords(
    method: str, item: NotificationParameterItem
) -> NotificationParameterItem:
    """The notification parameter with its secrets in the password format

    Secrets saved in the format before they became passwords, including the credentials in
    the URL of a proxy, are converted like the update converts them, so they are masked as well.

    Raises:
        SecretInUnknownFormat: if a secret has an unknown format
    """
    properties = _converted_at(item["parameter_properties"], _PROXY_PATH, _proxy_with_password)
    secret_migration = _SECRET_MIGRATION_BY_METHOD.get(method)
    try:
        properties_with_password = (
            properties if secret_migration is None else _converted_at(properties, *secret_migration)
        )
    except TypeError:
        # Not chained, the error can contain the secret
        raise SecretInUnknownFormat from None
    return cast(
        NotificationParameterItem,
        {**item, "parameter_properties": properties_with_password},
    )
