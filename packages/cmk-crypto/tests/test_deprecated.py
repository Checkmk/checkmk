#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import pytest

from cmk.crypto.deprecated import AesCbcCipher


@pytest.mark.parametrize(
    "data",
    [
        pytest.param(b"", id="empty"),
        pytest.param(b"<<<cmk_test>>>", id="part of a block"),
        pytest.param(b"x" * 16, id="a block"),
        pytest.param(b"x" * 40, id="blocks"),
    ],
)
def test_unpad_block_strips_the_padding(data: bytes) -> None:
    assert AesCbcCipher.unpad_block(AesCbcCipher.pad_block(data)) == data


@pytest.mark.parametrize(
    "block",
    [
        pytest.param(b"", id="empty"),
        pytest.param(b"x" * 15 + b"\x00", id="zero"),
        pytest.param(b"x" * 15 + b"\x11", id="longer than a block"),
        pytest.param(b"x" * 14 + b"\x01\x02", id="inconsistent"),
        pytest.param(b"x" * 16 + b"\x01", id="not whole blocks"),
    ],
)
def test_unpad_block_rejects_invalid_padding(block: bytes) -> None:
    with pytest.raises(ValueError):
        AesCbcCipher.unpad_block(block)
