#!/usr/bin/env python3
# Copyright (C) 2023 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

"""
Server-side Calls API is used for active check and special agent plug-in development.
It provides a way to specify subprocess commands that are used to call special agents
and active checks from the configured rules.

Each plug-in can create multiple commands. One command results in one call of an active check
or special agent script. For active checks, one command will result in exactly one service.

Quick Guide
===========
This section offers a quick introduction to creating your own commands.

Special agent
-------------
    * Create a SpecialAgentConfig object
    * Variable name of a SpecialAgentConfig object has to start with the `special_agent_` prefix
    * The file with the plug-in has to be placed in the `server_side_calls` folder


    >>> from collections.abc import Iterator, Mapping, Sequence
    ...
    >>> from pydantic import BaseModel
    ...
    >>> from cmk.server_side_calls.v1 import (
    ...     HostConfig,
    ...     Secret,
    ...     SpecialAgentCommand,
    ...     SpecialAgentConfig,
    ... )
    ...
    ...
    >>> class ExampleParams(BaseModel):
    ...     protocol: str
    ...     user: str
    ...     password: Secret
    ...
    ...
    >>> def generate_example_commands(
    ...     params: ExampleParams,
    ...     _host_config: HostConfig,
    ... ) -> Iterator[SpecialAgentCommand]:
    ...     args: Sequence[str | Secret] = [
    ...         "-p",
    ...         params.protocol,
    ...         "-u",
    ...         params.user,
    ...         "-s",
    ...        params.password,
    ...     ]
    ...
    ...     yield SpecialAgentCommand(command_arguments=args)
    ...
    ...
    >>> special_agent_example = SpecialAgentConfig(
    ...     name="example",
    ...     parameter_parser=ExampleParams.model_validate,
    ...     commands_function=generate_example_commands,
    ... )



Active check
------------
    * Create a ActiveCheckConfig object
    * Variable name of a ActiveCheckConfig object has to start with the `active_check_` prefix
    * The file with the plug-in has to be placed in the `server_side_calls` folder


    >>> from collections.abc import Iterator, Mapping, Sequence
    ...
    >>> from pydantic import BaseModel
    ...
    >>> from cmk.server_side_calls.v1 import (
    ...     ActiveCheckCommand,
    ...     ActiveCheckConfig,
    ...     HostConfig,
    ...     Secret,
    ... )
    ...
    ...
    >>> class ExampleParams(BaseModel):
    ...     protocol: str
    ...     user: str
    ...     password: Secret
    ...
    ...
    >>> def generate_example_commands(
    ...     params: ExampleParams,
    ...     _host_config: HostConfig,
    ... ) -> Iterator[ActiveCheckCommand]:
    ...     args: Sequence[str | Secret] = [
    ...         "-p",
    ...         params.protocol,
    ...         "-u",
    ...         params.user,
    ...         "-s",
    ...         params.password,
    ...     ]
    ...
    ...     yield ActiveCheckCommand(service_description="Example", command_arguments=args)
    ...
    ...
    >>> active_check_example = ActiveCheckConfig(
    ...     name="example",
    ...     parameter_parser=ExampleParams.model_validate,
    ...     commands_function=generate_example_commands,
    ... )


Passing secrets
===============
Secrets configured by the user reach your plug-in as
:class:`cmk.server_side_calls.v1.Secret` objects.
They contain neither the password itself nor its name in the password store.
You decide how the secret ends up in the command line.

Avoid :meth:`cmk.server_side_calls.v1.Secret.unsafe`.
It puts the password as plain text into the command line:

    * everybody who can list the processes on the Checkmk server can read it
    * it is written to the configuration of the fetcher
    * a password starting with a dash (``-``) is taken for an option by the called program

Use ``unsafe`` only if you call a third-party executable that you cannot change.

Recipe
------
    * In the server-side calls plug-in, pass the :class:`cmk.server_side_calls.v1.Secret`
      object as it is.
      Checkmk replaces it with ``<password id>:<password store file>``.
      By convention, the option is called ``--<name>-id``.
    * In the special agent or active check, split that argument at the first colon
      and look up the password using :func:`cmk.utils.password_store.lookup`.
    * If the password has to be formatted (like ``user:password`` for basic
      authentication), do it in the called program, after looking up the password.

.. note::

    Checkmk 2.4 has no stable API for the called program's side:
    :mod:`cmk.utils.password_store` is internal and may change without notice,
    and you have to parse the ``<password id>:<password store file>`` reference yourself.

    Checkmk 2.5 adds :mod:`cmk.password_store.v1_unstable`.
    Its ``parser_add_secret_option`` and ``resolve_secret_option`` add and resolve the
    ``--<name>`` / ``--<name>-id`` options for you, and its ``Secret`` class keeps the
    password hidden when it is printed, logged or shown in a crash report.
    Checkmk 3.0 releases it as ``cmk.password_store.v1``.
    Switch to that API once you no longer support Checkmk 2.4.

The server-side calls plug-in:

    >>> from collections.abc import Iterator
    ...
    >>> from pydantic import BaseModel
    ...
    >>> from cmk.server_side_calls.v1 import HostConfig, Secret, SpecialAgentCommand
    ...
    ...
    >>> class ExampleParams(BaseModel):
    ...     user: str
    ...     password: Secret
    ...
    ...
    >>> def generate_example_commands(
    ...     params: ExampleParams,
    ...     host_config: HostConfig,
    ... ) -> Iterator[SpecialAgentCommand]:
    ...     # don't do this:
    ...     # args = ["--auth", params.password.unsafe(f"{params.user}:%s")]
    ...     yield SpecialAgentCommand(
    ...         command_arguments=[
    ...             "--user",
    ...             params.user,
    ...             "--password-id",
    ...             params.password,
    ...             host_config.primary_ip_config.address,
    ...         ]
    ...     )

The special agent:

.. code-block:: python

    import argparse
    from collections.abc import Sequence
    from pathlib import Path

    from cmk.utils import password_store  # internal, see the note above


    def parse_arguments(argv: Sequence[str]) -> argparse.Namespace:
        parser = argparse.ArgumentParser()
        parser.add_argument("--user", required=True)
        password = parser.add_mutually_exclusive_group(required=True)
        password.add_argument("--password", help="The password (for debugging only)")
        password.add_argument("--password-id", help="Reference to the password store")
        parser.add_argument("address")
        return parser.parse_args(argv)


    def get_password(args: argparse.Namespace) -> str:
        if args.password is not None:
            return args.password
        pw_id, pw_file = args.password_id.split(":", 1)
        return password_store.lookup(Path(pw_file), pw_id)

The option ``--password`` is meant for debugging:
you can call the special agent with the password itself on the command line.
The password store is only read if ``--password-id`` is given.

Look up the password as late as possible
----------------------------------------
In Checkmk 2.4 the password is a plain ``str`` once you have looked it up.
It shows up in every log message, ``repr`` or traceback (for instance in a crash report)
that contains it.
To limit this:

    * Pass the parsed arguments (or the ``--password-id`` reference) around,
      not the password.
    * Call ``get_password`` only where the plain text is actually needed,
      ideally in the very call that sends it.
    * Don't store the password in a variable, an attribute or a log message.

.. code-block:: python

    def basic_auth(args: argparse.Namespace) -> tuple[str, str]:
        # look up only here, where the HTTP library needs it
        return (args.user, get_password(args))
"""
