# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""buildbarn-login, as Bazel runs it: see credential_helper.py"""

import sys

from credential_helper import main

if __name__ == "__main__":
    sys.exit(main())
