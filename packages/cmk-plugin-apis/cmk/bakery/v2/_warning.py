#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from dataclasses import dataclass


@dataclass(frozen=True, init=False)
class BakeWarning:
    """A warning about the configuration that a bakery plug-in received.

    Every function of a bakery plug-in can yield the warning next to its artifacts. Checkmk
    still bakes the agent package, with every artifact that the plug-in yields. The agent
    bakery shows the message to the user, together with the hosts and folders that have
    this configuration.

    A function that must not yield further artifacts returns after the warning. A function
    that must yield no artifact at all yields the warning first. The agent bakery shows a
    warning once, even if several functions of the plug-in yield it.

    Raise an exception instead, for example a ``ValueError``, if the hosts must not get an
    agent package from this configuration.

    Args:
        message: The message for the user, as a string literal in English. Checkmk looks
            up the translation of this literal before showing the message. A message with
            inserted values therefore stays untranslated. The message may contain the HTML
            tags that are allowed in translated texts, links included.

    Example:

        A files function warns about two configurations. It deploys nothing for the
        first one::

            def get_files(conf: MyConfig) -> FileGenerator:
                if not conf.instances:
                    yield BakeWarning("The rule names no instance. The plug-in is not deployed.")
                    return
                if conf.legacy_mode:
                    yield BakeWarning("The legacy mode is deprecated.")
                yield Plugin(base_os=OS.LINUX, source=Path("my_plugin"))

    """

    message: str

    # xgettext and the localization lint only recognise a positional string literal.
    def __init__(self, message: str, /) -> None:
        object.__setattr__(self, "message", message)
