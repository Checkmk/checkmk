#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# Make the site python know about the Checkmk specific python module paths

import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable
    from importlib.metadata import Distribution


def files_to_block_in_site(omd_root: Path, dists: Iterable[Distribution]) -> frozenset[str]:
    """The files to hide in the site in ``omd_root``.

    These are the files of the wheels that are not licensed for the site or are
    hidden behind a disabled feature flag.
    See packages/cmk-licensing/docs/arch-import-filter.rst for the rationale.
    """
    from cmk.ccc import import_filter  # ruff: ignore[import-outside-top-level]
    from cmk.ccc.version import edition  # ruff: ignore[import-outside-top-level]
    from cmk.flags import config as flags_config  # ruff: ignore[import-outside-top-level]
    from cmk.licensing.basics.options import get_license_options  # ruff: ignore[import-outside-top-level]

    return import_filter.files_to_block(
        dists,
        disabled_license_options=get_license_options(omd_root, edition(omd_root)).disabled(),
        disabled_flags=flags_config.read(flags_config.site_config_file(omd_root)).disabled(),
    )


# Regular use case: When "omd" is being executed as root, we don't know
# anything about the site -> Only set the version specific directory.
omd_root = os.environ.get("OMD_ROOT")
if omd_root:
    # Set the site local python module directory. This is the place
    # for extension modules of the user, for example installed manually
    # or via pip.
    sys.path.insert(0, omd_root + "/local/lib/python3")

    # Block the import of modules that are not licensed for the current edition
    # or are hidden behind a disabled feature flag.
    from importlib.metadata import distributions

    from cmk.ccc import import_filter

    sys.meta_path[:] = import_filter.install(
        sys.meta_path, files_to_block_in_site(Path(omd_root), distributions())
    )
