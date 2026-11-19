#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

"""The secrets of the plug-in parameters of notification rules in the REST API

The endpoints return the secrets as "******". A client that sends a rule back unchanged sends
the masked secrets, which mean "keep the saved secret".
"""

from collections.abc import Callable, Mapping
from typing import Final
from urllib.parse import urlsplit, urlunsplit

MASKED_PASSWORD: Final = "******"

# The fields with the secret of an explicitly entered secret, e.g.
# {"option": "explicit", "url": "<webhook URL>"} or {"option": "explicit_password", ...}
_EXPLICIT_OPTIONS: Final = frozenset({"explicit", "explicit_password", "explicit_token"})
_EXPLICIT_SECRET_FIELDS: Final = frozenset({"url", "key", "password", "secret", "token"})

# Secrets that are plain strings in the plug-in parameters
_TEXT_SECRETS: Final[Mapping[str, frozenset[str]]] = {
    "pushover": frozenset({"api_key"}),
    "spectrum": frozenset({"snmp_community"}),
}


class MaskedSecretWithoutSavedValue(Exception):
    """A masked secret was sent where no saved secret can take its place"""


# Gets a secret and the saved secret at the same position, if there is one, and returns the
# secret to use instead
type _ReplaceSecret = Callable[[str, str | None], str]


def _masked_secret(_secret: str, _saved_secret: str | None) -> str:
    return MASKED_PASSWORD


def mask_secrets(plugin_params: Mapping[str, object]) -> dict[str, object]:
    """The plug-in parameters of a rule with their secrets replaced by "******" """
    return _params_with_replaced_secrets(plugin_params, {}, _masked_secret)


def restore_masked_secrets(
    plugin_params: Mapping[str, object],
    saved_plugin_params: Mapping[str, object] | None,
) -> dict[str, object]:
    """The plug-in parameters of a request with each "******" replaced by the saved secret

    The saved secret is the one at the same position in the plug-in parameters of the saved
    rule, if the rule uses the same notification method.

    Raises:
        MaskedSecretWithoutSavedValue: if there is no saved secret for a masked secret
    """
    return _params_with_replaced_secrets(
        plugin_params,
        saved_plugin_params
        if saved_plugin_params is not None
        and saved_plugin_params.get("plugin_name") == plugin_params.get("plugin_name")
        else {},
        _sent_or_saved_secret,
    )


def contains_masked_secret(plugin_params: Mapping[str, object]) -> bool:
    """Whether a secret of the plug-in parameters is "******" """
    try:
        restore_masked_secrets(plugin_params, None)
    except MaskedSecretWithoutSavedValue:
        return True
    return False


def _sent_or_saved_secret(sent_secret: str, saved_secret: str | None) -> str:
    """The sent secret, or the saved one if the sent secret is "******"

    Raises:
        MaskedSecretWithoutSavedValue: if the sent secret is masked and there is no saved secret
    """
    if sent_secret != MASKED_PASSWORD:
        return sent_secret
    if saved_secret is None:
        raise MaskedSecretWithoutSavedValue
    return saved_secret


def _params_with_replaced_secrets(
    plugin_params: Mapping[str, object],
    saved: Mapping[str, object],
    replace: _ReplaceSecret,
) -> dict[str, object]:
    """The plug-in parameters with each secret replaced by what `replace` returns for it"""
    text_secrets = _TEXT_SECRETS.get(str(plugin_params.get("plugin_name")), frozenset())
    return {
        key: replace(value, _text(saved.get(key)))
        if key in text_secrets and isinstance(value, str)
        else _with_replaced_secrets(value, saved.get(key), replace)
        for key, value in plugin_params.items()
    }


def _with_replaced_secrets(value: object, saved: object, replace: _ReplaceSecret) -> object:
    """The value with each secret replaced by what `replace` returns for it

    `saved` is the saved value at the same position, which holds the saved secrets.
    """
    match value:
        case ("cmk_postprocessed", "explicit_password", (str(password_id), str(password))):
            # A password of a form spec, e.g. in the parameters of a custom plug-in
            return [
                "cmk_postprocessed",
                "explicit_password",
                [password_id, replace(password, _explicit_password(saved))],
            ]
        case Mapping() if (url_password := _url_password(value)) is not None:
            # The URL of an HTTP proxy, which can contain a password
            return {
                **value,
                "url": _url_with_password(
                    str(value["url"]), replace(url_password, _url_password(saved))
                ),
            }
        case Mapping():
            saved_items = (
                saved
                if isinstance(saved, Mapping) and saved.get("option") == value.get("option")
                else {}
            )
            explicit = value.get("option") in _EXPLICIT_OPTIONS
            return {
                key: replace(item, _text(saved_items.get(key)))
                if explicit and key in _EXPLICIT_SECRET_FIELDS and isinstance(item, str)
                else _with_replaced_secrets(item, saved_items.get(key), replace)
                for key, item in value.items()
            }
        case list() | tuple():
            saved_items_list = (
                saved
                if isinstance(saved, list | tuple) and len(saved) == len(value)
                else [None] * len(value)
            )
            return [
                _with_replaced_secrets(item, saved_item, replace)
                for item, saved_item in zip(value, saved_items_list)
            ]
        case _:
            return value


def _text(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _explicit_password(value: object) -> str | None:
    """The secret of an explicit password of a form spec, if it is one"""
    match value:
        case ("cmk_postprocessed", "explicit_password", (str(), str(password))):
            return password
        case _:
            return None


def _url_password(value: object) -> str | None:
    """The password in the URL of an HTTP proxy, if there is one"""
    match value:
        case {"option": "url", "url": str(url)}:
            return urlsplit(url).password
        case _:
            return None


def _url_with_password(url: str, password: str) -> str:
    """The URL with the given password, if it has a password"""
    parts = urlsplit(url)
    if parts.password is None:
        return url
    user_info, _at, host = parts.netloc.rpartition("@")
    user, _colon, _password = user_info.partition(":")
    return urlunsplit(parts._replace(netloc=f"{user}:{password}@{host}"))
