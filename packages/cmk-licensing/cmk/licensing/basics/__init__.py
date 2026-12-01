#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""The part of cmk.licensing that is needed on startup of every site Python process.

``sitecustomize.py`` decides the license options with this package, so it must
stay cheap to import: the standard library, ``cmk.ccc.fileio`` and
``cmk.ccc.version`` only. ``//omd/packages/Python:sitecustomize_deps_test``
enforces this. Everything else belongs to :mod:`cmk.licensing`.
"""
