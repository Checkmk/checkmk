#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""The placeholders of label, hover and context templates that need more than a state."""

import re
from collections.abc import Iterable

# ``{{labels}}`` and ``{{label:KEY}}``; a key may hold ``/``, ``.`` and ``-``.
_LABEL_PLACEHOLDER = re.compile(r"\{\{(?:labels|label:[^{}\s]+)\}\}")


def reads_labels(texts: Iterable[str | None]) -> bool:
    """Whether any of the templates shows the Checkmk labels of its object.

    Only then are labels asked of the monitoring core: they come in every state
    and can be many.
    """
    return any(text is not None and _LABEL_PLACEHOLDER.search(text) for text in texts)
