#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.


class BakeError(Exception):
    """Raise this if the hosts must not get an agent package from the given configuration.

    Every function of a bakery plug-in can raise the error, and so can every function that
    it calls. Checkmk then bakes no agent package for the hosts and folders that have this
    configuration. They keep the agent package of the last successful bake. The agent
    bakery shows the message to the user, together with these hosts and folders. Checkmk
    creates no crash report.

    Yield a :class:`BakeWarning` instead if the hosts can get an agent package that lacks
    the artifacts in question.

    Every other exception of a plug-in counts as a bug in the plug-in. Checkmk bakes no
    agent package for these hosts either. It creates a crash report and asks the user to
    submit it.

    Args:
        message: The message for the user, as a string literal in English. It tells the
            user how to fix the configuration. Checkmk looks up the translation of this
            literal before showing the message. A message with inserted values therefore
            stays untranslated. The message may contain the HTML tags that are allowed in
            translated texts, links included.

    Example:

        A files function refuses a configuration without credentials::

            def get_files(conf: MyConfig) -> FileGenerator:
                if conf.credentials is None:
                    raise BakeError("The rule names no credentials. Please configure them.")
                yield Plugin(base_os=OS.LINUX, source=Path("my_plugin"))

    """

    # xgettext and the localization lint only recognise a positional string literal.
    def __init__(self, message: str, /) -> None:
        super().__init__(message)
