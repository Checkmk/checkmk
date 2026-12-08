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
      Checkmk replaces it with a reference to the password store.
      By convention, the option is called ``--<name>-id``.
    * In the special agent or active check, add the option using
      :func:`cmk.password_store.v1.parser_add_secret_option` and get the secret
      using :func:`cmk.password_store.v1.resolve_secret_option`.
    * If the password has to be formatted (like ``user:password`` for basic
      authentication), do it in the called program, after resolving the secret.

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

    >>> import argparse
    >>> from collections.abc import Sequence
    ...
    >>> from cmk.password_store.v1 import parser_add_secret_option, resolve_secret_option
    ...
    >>> PASSWORD_OPTION = "password"  # creates "--password" and "--password-id"
    ...
    >>> def parse_arguments(argv: Sequence[str]) -> argparse.Namespace:
    ...     parser = argparse.ArgumentParser()
    ...     parser.add_argument("--user", required=True)
    ...     parser_add_secret_option(
    ...         parser, long=f"--{PASSWORD_OPTION}", help="The password", required=True
    ...     )
    ...     parser.add_argument("address")
    ...     return parser.parse_args(argv)

The option ``--password`` is meant for debugging:
you can call the special agent with the password itself on the command line.
The password store is only read if ``--password-id`` is given:

    >>> args = parse_arguments(["--user", "admin", "--password", "s3cr3t!", "192.0.2.1"])
    >>> password = resolve_secret_option(args, PASSWORD_OPTION)
    >>> password
    Secret('****')

Reveal the secret as late as possible
-------------------------------------
:func:`cmk.password_store.v1.resolve_secret_option` returns a
:class:`cmk.password_store.v1.Secret`.
It hides the actual secret when it is printed, logged or shown in a
traceback, for instance in a crash report:

    >>> print(f"Connecting as {args.user} with {password}")
    Connecting as admin with ****

To benefit from this:

    * Keep the :class:`cmk.password_store.v1.Secret` object while you pass it around:
      in your configuration objects, function arguments and attributes.
    * Call :meth:`cmk.password_store.v1.Secret.reveal` only where the plain text
      is actually needed, ideally in the very call that sends it.
    * Don't store the revealed value in a variable, an attribute or a log message.

    >>> from dataclasses import dataclass
    ...
    >>> from cmk.password_store.v1 import Secret as StoreSecret
    ...
    ...
    >>> @dataclass(frozen=True)
    ... class Connection:
    ...     address: str
    ...     user: str
    ...     password: StoreSecret[str]  # not: str
    ...
    ...
    >>> connection = Connection(args.address, args.user, password)
    >>> connection
    Connection(address='192.0.2.1', user='admin', password=Secret('****'))
    >>> def basic_auth(connection: Connection) -> tuple[str, str]:
    ...     # reveal only here, where the HTTP library needs it
    ...     return (connection.user, connection.password.reveal())

Supporting Checkmk 2.4 and 2.5
------------------------------
The server-side calls plug-in above works unchanged from Checkmk 2.4 on.
Only the special agent has to look up the secret differently:
:mod:`cmk.password_store.v1` is new in Checkmk 3.0.
Checkmk 2.5 has the same functions in ``cmk.password_store.v1_unstable``,
and Checkmk 2.4 has no API for it.

If your package has to run on all of these versions, add a plain
``--password-id`` option and resolve it with a helper like this one:

    >>> import argparse
    ...
    ...
    >>> def resolve_password(reference: str) -> str:
    ...     \"\"\"Look up "<id>:<file>" as passed by the server-side calls plug-in.\"\"\"
    ...     try:  # Checkmk 3.0 and later
    ...         from cmk.password_store.v1 import dereference_secret
    ...     except ImportError:
    ...         try:  # Checkmk 2.5
    ...             from cmk.password_store.v1_unstable import dereference_secret
    ...         except ImportError:  # Checkmk 2.4
    ...             from pathlib import Path
    ...
    ...             from cmk.utils import password_store
    ...
    ...             secret_id, store_file = reference.split(":", 1)
    ...             return password_store.lookup(Path(store_file), secret_id)
    ...     return dereference_secret(reference).reveal()
    ...
    ...
    >>> parser = argparse.ArgumentParser()
    >>> _ = parser.add_argument("--password-id", required=True)

Then call ``resolve_password(args.password_id)`` where the password is needed.

    * The branch for Checkmk 2.4 uses ``cmk.utils.password_store``, which is
      not part of the plug-in API. It is only reached on Checkmk 2.4, where it
      won't change any more.
    * The helper returns the plain text, so call it as late as possible.
    * Once you no longer support Checkmk 2.5, drop the helper and use the recipe above.
"""
