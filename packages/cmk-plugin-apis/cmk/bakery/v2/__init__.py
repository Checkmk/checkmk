#!/usr/bin/env python3
# Copyright (C) 2023 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
r"""
.. warning::
   This API version is declared stable with Checkmk 3.0.
   Until 3.0 is actually released, it may still change.
   The stability guarantee takes effect with the 3.0 release.


New in this version
-------------------

This section lists the most important changes you have to be
aware of when migrating your plug-in to this API version.

Note that changes are expressed in relation to the API version 1.

Registration is replaced by a discovery approach
************************************************

This is the main reason for the introduction of this new API version.
Plugins are no longer registered during import, but only created and
picked up later by the backend.
To realize this, we introduced a new class:

:class:`BakeryPlugin` replacing :func:`register.bakery_plugin`

The arguments of these have barely changed (see next paragraph), resulting
in easy to automate changes.

To be picked up by the backend, plugins need to be put in the right folder.
This is described in the section :ref:`plugin-location-and-loading`.

Example:
########

We register the bakery plugin for our ceph integration from the file
``~/lib/pythonX.YZ/site-packages/cmk/plugins/ceph/bakery/ceph.py``::

    #!/usr/bin/env/python3
    ...
    bakery_plugin_ceph = BakeryPlugin(
        name="ceph",
        parameter_parser=CephConfig.model_validate,
        files_function=get_ceph_files,
    )



Changed arguments and validation for bakery plug-ins
****************************************************

We slightly adopted the arguments to the above-mentioned :class:`BakeryPlugin` class
compared to the former registry function.
We now favor type annotations over runtime validation.
To get slightly easier type annotations, we introduced the ``parameter_parser`` argument.
It is strongly recommended to use this argument -- but if you insist to not use it (maybe
for easier migration), you can use the :func:`no_op_parser` function.


Changed :class:`Plugin` and :class:`SystemBinary` classes
*********************************************************

We slightly adopted the arguments to these two artifact types to be slightly more
permissive. We allow ``float``\s for the number arguments, as this plays more nicely
with the values the rulesets provide.

We here also now favor type annotations over runtime validation.
Not following the type annotations will result in unspecified behavior.

NOTE: The ``source`` argument is now always relative to the plugin families
``cmk.plugins.<FAMILY>.agent`` or ``cmk_addons.plugins.<FAMILY>.agent`` directory
on the Checkmk site.
This is a change compared to version 1, where it was relative to the agent source directory.


Removed ``password_store``
**************************

We no longer expose the ``password_store`` and its (currently not stable) API to the bakery plug-ins.
Instead, consumers of a ``Password`` form spec element will be passed an instance of a dedicated
API class: :class:`Secret`.
Using this, plug-ins can access the secret directly.


New :class:`BakeWarning`
************************

A plug-in can yield a :class:`BakeWarning` next to its artifacts.
Checkmk still bakes the agent package, and the agent bakery shows the message to the user.
The return types :class:`FileGenerator`, :class:`ScriptletGenerator` and
:class:`WindowsConfigGenerator` of this version include the warning.


New :class:`BakeError`
**********************

A plug-in raises a :class:`BakeError` if the hosts must not get an agent package from the
given configuration.
Checkmk then bakes no agent package for these hosts, and the agent bakery shows the message
to the user.
Every other exception counts as a bug in the plug-in and creates a crash report.

"""

from cmk.bakery.v1 import DebStep as DebStep
from cmk.bakery.v1 import OS as OS
from cmk.bakery.v1 import PkgStep as PkgStep
from cmk.bakery.v1 import PluginConfig as PluginConfig
from cmk.bakery.v1 import RpmStep as RpmStep
from cmk.bakery.v1 import Scriptlet as Scriptlet
from cmk.bakery.v1 import SolStep as SolStep
from cmk.bakery.v1 import SystemConfig as SystemConfig
from cmk.bakery.v1 import WindowsConfigContent as WindowsConfigContent
from cmk.bakery.v1 import WindowsConfigEntry as WindowsConfigEntry
from cmk.bakery.v1 import WindowsConfigItems as WindowsConfigItems
from cmk.bakery.v1 import WindowsGlobalConfigEntry as WindowsGlobalConfigEntry
from cmk.bakery.v1 import WindowsSystemConfigEntry as WindowsSystemConfigEntry

from ._artifact_types import FileGenerator as FileGenerator
from ._artifact_types import Plugin as Plugin
from ._artifact_types import ScriptletGenerator as ScriptletGenerator
from ._artifact_types import SystemBinary as SystemBinary
from ._artifact_types import WindowsConfigGenerator as WindowsConfigGenerator
from ._config import Secret as Secret
from ._error import BakeError as BakeError
from ._plugins import BakeryPlugin as BakeryPlugin
from ._plugins import entry_point_prefixes as entry_point_prefixes
from ._plugins import no_op_parser as no_op_parser
from ._warning import BakeWarning as BakeWarning

# We need this for the sphinx doc :-/
__all__ = [
    # New in v2
    "BakeError",
    "BakeryPlugin",
    "BakeWarning",
    "Secret",
    "no_op_parser",
    # changed in v2
    "Plugin",
    "SystemBinary",
    "FileGenerator",
    "ScriptletGenerator",
    "WindowsConfigGenerator",
    # Re-exported from v1
    "PluginConfig",
    "SystemConfig",
    "OS",
    "PkgStep",
    "DebStep",
    "RpmStep",
    "SolStep",
    "Scriptlet",
    "WindowsConfigContent",
    "WindowsConfigEntry",
    "WindowsConfigItems",
    "WindowsGlobalConfigEntry",
    "WindowsSystemConfigEntry",
    # Entry point prefixes
    "entry_point_prefixes",
]
