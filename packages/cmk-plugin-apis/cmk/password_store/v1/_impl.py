#!/usr/bin/env python3
# Copyright (C) 2025 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import hashlib
import os
import secrets
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import final, override

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM


class PasswordStoreError(RuntimeError):
    pass


class Secret[T]:
    """A class to hold secrets.

    This class is a simple protection against accidental logging of secrets:

    >>> s = Secret("s3cr37!")
    >>> # it will not show in strings or reprs:
    >>> print(s)
    ****
    >>> repr(s)
    "Secret('****')"
    >>> # but you can still get the value:
    >>> s.reveal()
    's3cr37!'

    """

    def __init__(self, value: T, /) -> None:
        self._value = value

    @override
    def __repr__(self) -> str:
        """Return a string omitting the actual value.

        This deliberately breaks the semantics of __repr__ in favour of not leaking secrets:
        """
        return f"Secret('{self}')"

    @override
    def __str__(self) -> str:
        return "****"

    def reveal(self) -> T:
        """Return the actual secret.

        Call this as late as possible, ideally in the very call that needs the plain text.
        """
        return self._value

    @override
    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Secret):
            return NotImplemented
        return bool(self.reveal() == other.reveal())


def _get_store_secret_path() -> Path:
    if not (raw_key_file := os.environ.get("PASSWORD_STORE_SECRET_FILE")):
        raise PasswordStoreError("Environment variable PASSWORD_STORE_SECRET_FILE is not set")
    return Path(raw_key_file)


def _read_store_secret() -> Secret[bytes] | None:
    """Read the main secret of the password store.

    Raises:
        PasswordStoreError: If the secret file cannot be determined.

    Returns:
        The master secret as bytes or None if no such secret exists.
    """
    key_file = _get_store_secret_path()
    try:
        return Secret(key_file.read_bytes())
    except FileNotFoundError:
        return None


def get_store_secret() -> Secret[bytes]:
    """Read the main secret of the password store.

    **This is not intended to be used by plugins directly!**

    Raises:
        PasswordStoreError: If the secret file cannot be determined.

    Returns:
        The master secret as bytes. It is created if it does not exist.
    """
    if secret := _read_store_secret():
        return secret
    return _create_store_secret(_get_store_secret_path())


def _create_store_secret(key_file: Path) -> Secret[bytes]:
    """Create the secret file, unless someone else is faster.

    The secret is written to a temporary file which is then hard linked to
    the target. Linking is atomic and never overwrites an existing file, so
    concurrent callers all end up with the same, completely written secret.
    """
    key_file.parent.mkdir(parents=True, exist_ok=True)
    fd, raw_tmp_file = tempfile.mkstemp(dir=key_file.parent, prefix=f".{key_file.name}.")
    tmp_file = Path(raw_tmp_file)
    try:
        secret = Secret(secrets.token_bytes(32))
        with os.fdopen(fd, "wb") as f:
            f.write(secret.reveal())
            f.flush()
            os.fsync(f.fileno())
        try:
            key_file.hardlink_to(tmp_file)
        except FileExistsError:
            # someone else was faster. Use their secret.
            return Secret(key_file.read_bytes())
        return secret
    finally:
        tmp_file.unlink(missing_ok=True)


@final
class _Encryptor:
    """Encrypt and decrypt text with a key derived from the given secret.

    The format of the bytes is shared with the password store file and with
    omd's cmk_password_store.h, and must not change.
    """

    _VERSION = 0
    _VERSION_BYTE_LENGTH = 2

    _SALT_LENGTH: int = 16
    _NONCE_LENGTH: int = 16
    _AEAD_TAG_LENGTH: int = 16

    def __init__(self, secret: Secret[bytes], /) -> None:
        self._secret = secret

    def encrypt(self, plaintext: Secret[str], /) -> bytes:
        salt = os.urandom(self._SALT_LENGTH)
        nonce = os.urandom(self._NONCE_LENGTH)
        encrypted = AESGCM(self._derive_secret_key(salt)).encrypt(
            nonce, plaintext.reveal().encode("utf-8"), associated_data=None
        )
        return (
            self._VERSION.to_bytes(self._VERSION_BYTE_LENGTH, byteorder="big")
            + salt
            + nonce
            + encrypted[-self._AEAD_TAG_LENGTH :]
            + encrypted[: -self._AEAD_TAG_LENGTH]
        )

    def decrypt(self, raw: bytes, /) -> Secret[str]:
        _version, rest = (
            raw[: self._VERSION_BYTE_LENGTH],
            raw[self._VERSION_BYTE_LENGTH :],
        )
        salt, rest = rest[: self._SALT_LENGTH], rest[self._SALT_LENGTH :]
        nonce, rest = rest[: self._NONCE_LENGTH], rest[self._NONCE_LENGTH :]
        tag, encrypted = rest[: self._AEAD_TAG_LENGTH], rest[self._AEAD_TAG_LENGTH :]
        return Secret(
            AESGCM(self._derive_secret_key(salt))
            .decrypt(nonce, encrypted + tag, associated_data=None)
            .decode("utf-8")
        )

    def _derive_secret_key(self, salt: bytes) -> bytes:
        """Derive a symmetric key from the local secret"""
        # TODO: in a future step (that requires migration of passwords) we could switch to HKDF.
        # Scrypt is slow by design but that isn't necessary here because the secret is not just a
        # password but "real" random data.
        # Note that key derivation and encryption/decryption of passwords is duplicated in omd
        # cmk_password_store.h and must be kept compatible!
        return hashlib.scrypt(self._secret.reveal(), salt=salt, n=2**14, r=8, p=1, dklen=32)


@final
class PasswordStore:
    """A password store that can load and save passwords in an encrypted file.

    **This is not intended to be used by plugins directly!**
    """

    # CMK-16660
    # _PASSWORD_ID_PREFIX = ":uuid:"  # cannot collide with user defined id.
    _PASSWORD_ID_PREFIX = "uuid"

    def __init__(self, secret: Secret[bytes], /) -> None:
        self._encryptor = _Encryptor(secret)

    def load_bytes(self, raw: bytes) -> Mapping[str, Secret[str]]:
        return self._deserialise(self._encryptor.decrypt(raw).reveal())

    def dump_bytes(self, passwords: Mapping[str, Secret[str]]) -> bytes:
        return self._encryptor.encrypt(Secret(self._serialize(passwords)))

    @staticmethod
    def _serialize(passwords: Mapping[str, Secret[str]]) -> str:
        return "".join(f"{ident}:{password.reveal()}\n" for ident, password in passwords.items())

    @classmethod
    def _deserialise(cls, raw: str) -> Mapping[str, Secret[str]]:
        """
        This is designed to work with a _PASSWORD_ID_PREFIX that
        contains a colon at the beginning and the end, but
        that is not supported by the other implementations.
        """
        # watch out. Crashing here might leak sensitive data.
        passwords = dict[str, Secret[str]]()
        try:
            for line in raw.splitlines():
                if (sline := line.strip()).startswith(cls._PASSWORD_ID_PREFIX):
                    uuid = sline.removeprefix(cls._PASSWORD_ID_PREFIX).split(":", 1)[0]
                    password = Secret(sline.removeprefix(cls._PASSWORD_ID_PREFIX).split(":", 1)[1])
                    ident = f"{cls._PASSWORD_ID_PREFIX}{uuid}"
                else:
                    ident = sline.split(":", 1)[0]
                    password = Secret(sline.split(":", 1)[1])

                passwords[ident] = password
        finally:
            raw = line = sline = "<redacted>"  # wipe sensitive data

        return passwords


def dereference_secret(raw: str, /) -> Secret[str]:
    """Look up the password with id <id> in the file <file> and return it.

    Raises:
        PasswordStoreError: If the password store cannot be loaded or
            the password id is not found.

    Args:
        raw: A string of the form "<id>:<file>" where <file> is the path to
            the password store file and <id> is the identifier of the password
            in that store.

    Returns:
        The password as found in the password store.
    """
    secret_id, store_file = raw.split(":", 1)

    if (store_secret := _read_store_secret()) is None:
        raise PasswordStoreError(f"Password store key file not found. Cannot decrypt {store_file}")
    try:
        store_bytes = Path(store_file).read_bytes()
    except FileNotFoundError:
        raise PasswordStoreError(f"Password store file not found: {store_file}")

    store = PasswordStore(store_secret).load_bytes(store_bytes)
    try:
        return store[secret_id]
    except KeyError:
        # the fact that this is a dict is an implementation detail.
        raise PasswordStoreError(f"Password '{secret_id}' not found in {store_file}")


@final
class Obfuscator:
    """Obfuscate secrets using the key of the site's password store.

    This keeps secrets out of plain sight, for instance when a server-side program
    needs to persist them using `cmk.server_side_programs.v1.ObfuscatedStorage`.
    It does not protect them from anyone who can read the site's files,
    because the key is stored there as well.

    Raises:
        PasswordStoreError: If the key of the password store cannot be found.

    Example::

        from cmk.password_store.v1 import Obfuscator, Secret
        from cmk.server_side_programs.v1 import ObfuscatedStorage

        storage = ObfuscatedStorage("my_special_agent", host_name, Obfuscator())
        storage.write("refresh_token", Secret(token))
        token = storage.read("refresh_token", None)

    """

    def __init__(self) -> None:
        if (store_secret := _read_store_secret()) is None:
            raise PasswordStoreError("Password store key file not found.")
        # The way we handle the master key is what makes this obfuscation rather
        # than encryption.
        self._obfuscator = _Encryptor(store_secret)

    def obfuscate(self, value: Secret[str], /) -> bytes:
        """Return the obfuscated form of the secret."""
        return self._obfuscator.encrypt(value)

    def deobfuscate(self, raw: bytes, /) -> Secret[str]:
        """Return the secret from its obfuscated form.

        Raises:
            ValueError: If the data cannot be deobfuscated, for instance because
                it is corrupted or was obfuscated with a different key.
        """
        try:
            return self._obfuscator.decrypt(raw)
        except InvalidTag, ValueError:
            # do not chain the original exception, it might contain the data.
            pass
        raise ValueError("Cannot deobfuscate data")
