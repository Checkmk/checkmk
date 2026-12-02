#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""Switch the feature flags of a test site.

Tests that do not ask for a flag run on a site with every flag at its default. A test
of a gated feature switches the flag explicitly, both on and off, and never relies on
the default: the default of a flag changes over the lifecycle of its feature.

Name the flag with :data:`FLAGS`, e.g. ``FLAGS.exp_new_monitoring_views``. Type
checking then keeps the tests in line with the declared flags: a newly declared flag
must be added to :class:`_FlagNames`, and a removed flag must be removed from it,
which in turn reports every test that still switches it.

The flag file is written directly instead of through the REST API: the API refuses to
change a flag whose toggle is hidden, e.g. that of an unfinished feature on a site
that is not a development site.
"""

import dataclasses
import json
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Final, NewType, override

from cmk.flags.config import (
    ConfigurableFlags,
    dumps,
    flag_names,
    FlagConfig,
    site_config_file,
    site_staged_config_file,
)
from tests.testlib.system.site import Site

_ACTIVE_FILE: Final = site_config_file(Path())
_STAGED_FILE: Final = site_staged_config_file(Path())

# Only FLAGS hands these out, so type checking reports every test that switches a flag
# which is no longer declared.
FlagName = NewType("FlagName", str)


class _FlagNames(ConfigurableFlags[FlagName]):
    """The name of every declared flag.

    Implement each flag as an ``@override`` property that returns its own name.
    Instantiating fails while a flag is missing, and ``@override`` reports a flag that
    is no longer declared.
    """

    @property
    @override
    def exp_ai_assistant(self) -> FlagName:
        return FlagName("exp_ai_assistant")

    @property
    @override
    def exp_prism_phase2(self) -> FlagName:
        return FlagName("exp_prism_phase2")


FLAGS: Final = _FlagNames()


@contextmanager
def feature_flag(site: Site, flag: FlagName, *, enabled: bool) -> Iterator[None]:
    """Switch ``flag`` on or off for the duration of the context.

    A changed flag restarts the site, as activating the change in the GUI does. On exit
    the previous content of the flag file is restored and the site restarted again.
    Changes of the flags made inside the context and not activated are discarded on
    exit: they hold the switched state, and activating them later would switch the
    flag again. Nothing is restarted if the flag already has the requested state.

    Raises:
        ValueError: If ``flag`` is not declared, or the flag file is no valid JSON.
        RuntimeError: If the site has a pending change of the flags. Activating it would
            overwrite the flag file.
    """
    if flag not in flag_names():
        raise ValueError(f"Feature flag {flag!r} is not declared")
    if site.file_exists(_STAGED_FILE):
        raise RuntimeError(
            f"Site {site.id} has pending changes of the feature flags ({_STAGED_FILE})"
        )

    previous = site.read_file(_ACTIVE_FILE) if site.file_exists(_ACTIVE_FILE) else None
    current = _parse(site, previous)
    if getattr(current, flag) is enabled:
        yield
        return

    try:
        _restart_with(site, dumps(dataclasses.replace(current, **{flag: enabled})))
        yield
    finally:
        site.delete_file(_STAGED_FILE)
        _restart_with(site, previous)


def _parse(site: Site, content: str | None) -> FlagConfig:
    if content is None:
        return FlagConfig()
    try:
        return FlagConfig.parse(json.loads(content))
    except ValueError as e:
        raise ValueError(f"Site {site.id}: {_ACTIVE_FILE} is no valid JSON") from e


def _restart_with(site: Site, content: str | None) -> None:
    """Restart the site with ``content`` as flag file, or without a flag file for None.

    The file is in place before the site stops, as on activation: init scripts see the
    new state on stop already.
    """
    if content is None:
        site.delete_file(_ACTIVE_FILE)
    else:
        site.write_file(_ACTIVE_FILE, content)
    site.stop()
    site.start()
