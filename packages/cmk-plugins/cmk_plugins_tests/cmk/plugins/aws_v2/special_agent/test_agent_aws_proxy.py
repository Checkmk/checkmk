#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import pytest

import cmk.plugins.aws_v2.special_agent.agent_aws_v2 as agent
from cmk.plugins.aws_v2.special_agent.agent_aws_v2 import parse_arguments

BASE_ARGS = [
    "--hostname",
    "foo",
    "--piggyback-naming-convention",
    "ip_region_instance",
    "--auth-native",
    "instance",
]


def test_explicit_proxy_is_used() -> None:
    config = agent._client_config(  # noqa: SLF001
        parse_arguments([*BASE_ARGS, "--proxy", "http://alice:s3cret@proxy.example.com:3128"])
    )

    assert config.proxies == {"https": "http://alice:s3cret@proxy.example.com:3128"}  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    "proxy_args",
    [
        pytest.param([], id="not given"),
        pytest.param(["--proxy", "FROM_ENVIRONMENT"], id="from environment"),
    ],
)
def test_proxy_comes_from_the_environment(proxy_args: list[str]) -> None:
    # botocore uses the proxy of the environment if it gets no proxies.
    config = agent._client_config(parse_arguments([*BASE_ARGS, *proxy_args]))  # noqa: SLF001

    assert config.proxies is None  # type: ignore[attr-defined]


def test_no_proxy_ignores_the_environment() -> None:
    # Unlike None, an empty mapping makes botocore ignore the proxy of the environment.
    config = agent._client_config(  # noqa: SLF001
        parse_arguments([*BASE_ARGS, "--proxy", "NO_PROXY"])
    )

    assert config.proxies == {}  # type: ignore[attr-defined]


def test_throttled_calls_are_retried_in_standard_mode() -> None:
    config = agent._client_config(parse_arguments(BASE_ARGS))  # noqa: SLF001

    assert config.retries == {"mode": "standard"}  # type: ignore[attr-defined]
