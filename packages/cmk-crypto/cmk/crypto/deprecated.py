#!/usr/bin/env python3
# Copyright (C) 2023 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

"""Deprecated crypto utilities that should not be used in new code"""

from typing import Literal

from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.ciphers import algorithms, Cipher, modes
from cryptography.hazmat.primitives.padding import PKCS7

from .certificate import Certificate
from .hash import HashAlgorithm
from .keys import PrivateKey, PublicKey


class AesCbcCipher:
    """Deprecated. Do not use."""

    BLOCK_SIZE = 16

    def __init__(self, mode: Literal["encrypt", "decrypt"], key: bytes, iv: bytes):
        self._cipher = (
            Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
            if mode == "encrypt"
            else Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
        )

    def update(self, data: bytes) -> bytes:
        return self._cipher.update(data)

    def finalize(self) -> bytes:
        return self._cipher.finalize()

    @staticmethod
    def pad_block(block: bytes) -> bytes:
        """Add PKCS#7 padding to the block.

        The block is filled to the full BLOCK_SIZE by appending n bytes of value n. If the block is
        empty, a full block of padding bytes is returned.
        """
        padding_length = (
            AesCbcCipher.BLOCK_SIZE - len(block) % AesCbcCipher.BLOCK_SIZE
        ) or AesCbcCipher.BLOCK_SIZE
        return block + padding_length * bytes((padding_length,))

    @staticmethod
    def unpad_block(block: bytes) -> bytes:
        """Strip PKCS#7 padding from the block.

        Raises ValueError if the block does not end in valid padding, e.g. because it is empty
        or was decrypted with the wrong key.
        """
        if len(block) % AesCbcCipher.BLOCK_SIZE:
            raise ValueError("The data is not a multiple of the block size.")
        # Only the last block holds padding. Unpad just that, the data can be large.
        last_block = block[-AesCbcCipher.BLOCK_SIZE :]
        unpadder = PKCS7(AesCbcCipher.BLOCK_SIZE * 8).unpadder()
        unpadded = unpadder.update(last_block) + unpadder.finalize()
        return block[: len(block) - len(last_block) + len(unpadded)]


def encrypt_for_rsa_key(recipient_key: PublicKey, data: bytes) -> bytes:
    """Deprecated. Do not use."""
    return recipient_key.get_raw_rsa_key().encrypt(
        data,
        padding.OAEP(
            mgf=padding.MGF1(algorithm=HashAlgorithm.Sha1.value),
            algorithm=HashAlgorithm.Sha1.value,
            label=None,
        ),
    )


def decrypt_with_rsa_key(recipient_key: PrivateKey, data: bytes) -> bytes:
    """Deprecated. Do not use."""
    return recipient_key.get_raw_rsa_key().decrypt(
        data,
        padding.OAEP(
            mgf=padding.MGF1(algorithm=HashAlgorithm.Sha1.value),
            algorithm=HashAlgorithm.Sha1.value,
            label=None,
        ),
    )


def certificate_md5_digest(cert: Certificate) -> str:
    """Deprecated. Do not use.

    Calculates a digest that corresponds to pyOpenSSL certificate's `.digest("md5")` method.
    """
    return cert.fingerprint(HashAlgorithm.MD5).hex(":").upper()
