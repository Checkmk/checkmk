#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from binascii import unhexlify
from itertools import product as cartesian_product
from zlib import compress

import pytest

from cmk.checkengine.agent_protocol import (
    AgentCtlMessage,
    CompressionType,
    decompress,
    decrypt_by_agent_protocol,
    HeaderV1,
    MessageV1,
    TCPEncryptionHandling,
    TransportProtocol,
    validate_agent_protocol,
    Version,
)
from cmk.checkengine.fetcher_abc import FetcherError


@pytest.fixture(name="uncompressed_data")
def fixture_uncompressed_data() -> bytes:
    return b"abc"


@pytest.fixture(name="zlib_compressed_data")
def fixture_zlib_compressed_data(uncompressed_data: bytes) -> bytes:
    return compress(uncompressed_data)


class TestVersion:
    def test_members(self) -> None:
        for member in Version:
            assert Version.from_bytes(bytes(member)) is member


class TestAgentCtlMessage:
    def test_from_bytes(self) -> None:
        assert AgentCtlMessage.from_bytes(
            b"%b%b%b"
            % (
                bytes(Version.V1),
                bytes(CompressionType.UNCOMPRESSED),
                b"some data",
            )
        ) == AgentCtlMessage(
            Version.V1,
            b"some data",
        )

    def test_hash(
        self,
        uncompressed_data: bytes,
    ) -> None:
        assert hash(
            AgentCtlMessage(
                Version.V1,
                uncompressed_data,
            )
        ) == hash(
            AgentCtlMessage(
                Version.V1,
                uncompressed_data,
            )
        )
        assert hash(
            AgentCtlMessage(
                Version.V1,
                uncompressed_data,
            )
        ) != hash(
            AgentCtlMessage(
                Version.V1,
                uncompressed_data + b"blablub",
            )
        )

    def test_eq(
        self,
        uncompressed_data: bytes,
    ) -> None:
        assert AgentCtlMessage(
            Version.V1,
            uncompressed_data,
        ) == AgentCtlMessage(
            Version.V1,
            uncompressed_data,
        )
        assert AgentCtlMessage(
            Version.V1,
            uncompressed_data,
        ) != AgentCtlMessage(
            Version.V1,
            uncompressed_data + b"blablub",
        )


class TestDecompress:
    def test_uncompressed_data_is_passed_through(self) -> None:
        assert decompress(CompressionType.UNCOMPRESSED, b"abc", max_size=1) == b"abc"

    def test_output_up_to_the_limit_is_accepted(self) -> None:
        assert decompress(CompressionType.ZLIB, compress(b"x" * 1024), max_size=1024) == (
            b"x" * 1024
        )

    def test_output_beyond_the_limit_is_refused(self) -> None:
        with pytest.raises(ValueError, match="exceeds 1024 bytes"):
            decompress(CompressionType.ZLIB, compress(b"x" * 1025), max_size=1024)

    def test_zlib_bomb_is_refused(self) -> None:
        with pytest.raises(ValueError, match="exceeds 1024 bytes"):
            decompress(CompressionType.ZLIB, compress(b"\0" * 1024**2), max_size=1024)

    def test_truncated_stream_is_refused(self) -> None:
        with pytest.raises(ValueError, match="incomplete or truncated stream"):
            decompress(CompressionType.ZLIB, compress(b"x" * 100)[:-4], max_size=1024)


class TestHeaderV1:
    def test_from_bytes(self) -> None:
        assert HeaderV1.from_bytes(bytes(CompressionType.ZLIB)) == HeaderV1(CompressionType.ZLIB)

    def test_iter(self) -> None:
        assert list(HeaderV1(CompressionType.ZLIB)) == [bytes(CompressionType.ZLIB)]


class TestMessageV1:
    def test_from_bytes_ok(
        self,
        uncompressed_data: bytes,
        zlib_compressed_data: bytes,
    ) -> None:
        agent_data_with_header = MessageV1.from_bytes(
            b"%b%b"
            % (
                bytes(CompressionType.ZLIB),
                zlib_compressed_data,
            )
        )
        assert agent_data_with_header.header == HeaderV1(CompressionType.ZLIB)
        assert agent_data_with_header.payload == uncompressed_data

    def test_from_bytes_err(
        self,
        uncompressed_data: bytes,
    ) -> None:
        with pytest.raises(
            ValueError,
            match="Decompression with zlib failed",
        ):
            MessageV1.from_bytes(
                b"%b%b"
                % (
                    bytes(CompressionType.ZLIB),
                    uncompressed_data,
                )
            )

    def test_hash(
        self,
        uncompressed_data: bytes,
        zlib_compressed_data: bytes,
    ) -> None:
        assert hash(
            MessageV1(
                HeaderV1(CompressionType.UNCOMPRESSED),
                uncompressed_data,
            )
        ) == hash(
            MessageV1(
                HeaderV1(CompressionType.UNCOMPRESSED),
                uncompressed_data,
            )
        )
        assert hash(
            MessageV1(
                HeaderV1(CompressionType.UNCOMPRESSED),
                uncompressed_data,
            )
        ) != hash(
            MessageV1(
                HeaderV1(CompressionType.UNCOMPRESSED),
                uncompressed_data + b"hallo",
            )
        )
        assert hash(
            MessageV1(
                HeaderV1(CompressionType.UNCOMPRESSED),
                uncompressed_data,
            )
        ) != hash(
            MessageV1(
                HeaderV1(CompressionType.ZLIB),
                zlib_compressed_data,
            )
        )

    def test_eq(
        self,
        uncompressed_data: bytes,
        zlib_compressed_data: bytes,
    ) -> None:
        assert MessageV1(
            HeaderV1(CompressionType.UNCOMPRESSED),
            uncompressed_data,
        ) == MessageV1(
            HeaderV1(CompressionType.UNCOMPRESSED),
            uncompressed_data,
        )
        assert MessageV1(
            HeaderV1(CompressionType.UNCOMPRESSED),
            uncompressed_data,
        ) != MessageV1(
            HeaderV1(CompressionType.UNCOMPRESSED),
            uncompressed_data + b"hallo",
        )
        assert MessageV1(
            HeaderV1(CompressionType.UNCOMPRESSED),
            uncompressed_data,
        ) != MessageV1(
            HeaderV1(CompressionType.ZLIB),
            zlib_compressed_data,
        )


@pytest.mark.parametrize(
    "protocol,encrypted",
    [
        (
            TransportProtocol.PBKDF2_MAC,
            # printf "<<<cmk_test>>>" | ./doc/treasures/agent_legacy_encryption/encrypt.sh "v05" "cmk"
            (
                b"ea0e2c10f91aef7e"  # salt
                b"64ad79f9ae130ac80ad544b891738aa8f5b6317167e78a706864a819656f75db"  # MAC
                b"5f1aacfa62eef34dd84fb737009b3892"
            ),  # ciphertext
        ),
        (
            TransportProtocol.SHA256_MAC,
            # printf "<<<cmk_test>>>" | ./doc/treasures/agent_legacy_encryption/encrypt.sh "v04" "cmk"
            #   derived key: B11D9A5029133215984108B580A57F320FE4FE937D31DEAC7DC85020C4A4BE23
            #            iv: 2E651B40ABF797EE95969BDFAC2BF8FF
            (
                b"212907e4f781ebed"  # salt
                b"fa3e85c041618b2dece0d1cb76392995a2d655b9faa94681149c572832b22b0d"  # MAC
                b"7b139a80d12c1bcb3a13a0fa80288ef2"
            ),  # ciphertext
        ),
        (
            TransportProtocol.PBKDF2,
            # printf "<<<cmk_test>>>" | openssl enc -aes-256-cbc -md sha256 -iter 10000 -k "cmk"
            b"53616c7465645f5f5474944b9c6f675a14a8c05ca120a284c4f04760ad60e8f2",
        ),
        (
            TransportProtocol.SHA256,
            # printf "<<<cmk_test>>>" |  openssl enc -aes-256-cbc -md sha256 -k "cmk" -nosalt
            b"1a6fabbab6d89aeb410d920b04d8f917",
        ),
        (
            TransportProtocol.MD5,
            # printf "<<<cmk_test>>>" | openssl enc -aes-256-cbc -md md5 -k "cmk" -nosalt
            b"0ce5f41d8c9440f8a4291f43110fb025",
        ),
    ],
)
def test_characterization_legacy_encryption(protocol: TransportProtocol, encrypted: bytes) -> None:
    """A characterization test to ensure we can still decrypt the deprecated encrypted agent output"""
    assert decrypt_by_agent_protocol("cmk", protocol, unhexlify(encrypted)) == b"<<<cmk_test>>>"


@pytest.mark.parametrize(
    "protocol,encrypted",
    [
        (
            TransportProtocol.PBKDF2_MAC,
            # same as in test above, but with broken MAC
            (
                b"ea0e2c10f91aef7e"  # salt
                b"00112233445566778899aabbccddeeff00112233445566778899aabbccddeeff"  # wrong MAC
                b"5f1aacfa62eef34dd84fb737009b3892"
            ),  # ciphertext
        ),
    ],
)
def test_legacy_encryption_mac_mismatch(protocol: TransportProtocol, encrypted: bytes) -> None:
    with pytest.raises(ValueError):
        decrypt_by_agent_protocol("cmk", protocol, unhexlify(encrypted))


@pytest.mark.parametrize(
    "protocol,encrypted",
    [
        # as in test_characterization_legacy_encryption, encrypted with the secret "cmk"
        pytest.param(TransportProtocol.PBKDF2, b"53616c7465645f5f5474944b9c6f675a14a8c05ca120a284c4f04760ad60e8f2", id="PBKDF2"),
        pytest.param(TransportProtocol.SHA256, b"1a6fabbab6d89aeb410d920b04d8f917", id="SHA256"),
        pytest.param(TransportProtocol.MD5, b"0ce5f41d8c9440f8a4291f43110fb025", id="MD5"),
    ],
)  # fmt: skip
def test_decryption_without_mac_reveals_a_wrong_secret(
    protocol: TransportProtocol, encrypted: bytes
) -> None:
    with pytest.raises(ValueError, match="the secret might be wrong"):
        decrypt_by_agent_protocol("not cmk", protocol, unhexlify(encrypted))


class TestValidateAgentProtocol:
    def test_validate_protocol_plaintext_with_enforce_raises(self) -> None:
        with pytest.raises(FetcherError):
            validate_agent_protocol(
                TransportProtocol.PLAIN, TCPEncryptionHandling.ANY_ENCRYPTED, is_registered=False
            )

    def test_validate_protocol_no_tls_with_registered_host_raises(self) -> None:
        for p in TransportProtocol:
            if p is TransportProtocol.TLS:
                continue
            with pytest.raises(FetcherError):
                validate_agent_protocol(p, TCPEncryptionHandling.ANY_AND_PLAIN, is_registered=True)

    def test_validate_protocol_tls_always_ok(self) -> None:
        for encryption_handling, is_registered in cartesian_product(
            TCPEncryptionHandling, (True, False)
        ):
            validate_agent_protocol(
                TransportProtocol.TLS,
                encryption_handling,
                is_registered=is_registered,
            )

    def test_validate_protocol_tls_required(self) -> None:
        for p in TransportProtocol:
            if p is TransportProtocol.TLS:
                continue
            with pytest.raises(FetcherError, match="TLS"):
                validate_agent_protocol(
                    p,
                    TCPEncryptionHandling.TLS_ENCRYPTED_ONLY,
                    is_registered=False,
                )


class TestTransportProtocol:
    @pytest.mark.parametrize("bad_payload", [b"abc", b""])
    def test_detect_transport_protocol_error(self, bad_payload: bytes) -> None:
        with pytest.raises(ValueError):
            TransportProtocol(bad_payload)
