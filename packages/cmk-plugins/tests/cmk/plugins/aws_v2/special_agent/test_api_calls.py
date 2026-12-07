#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from typing import cast, Protocol

from boto3.session import Session

from cmk.plugins.aws_v2.special_agent.api_calls import ApiCallCounter


class Handler(Protocol):
    def __call__(self, event_name: str, **kwargs: object) -> None: ...


class FakeEvents:
    def __init__(self) -> None:
        self.handlers: dict[str, Handler] = {}

    def register(self, event_name: str, handler: Handler) -> None:
        self.handlers[event_name] = handler

    def emit(self, event_name: str) -> None:
        self.handlers[event_name.split(".", maxsplit=1)[0]](event_name=event_name, parsed={})


class FakeSession:
    def __init__(self) -> None:
        self.events = FakeEvents()


def fake_session() -> Session:
    """The fake as the boto3 session that ApiCallCounter.watch() takes."""
    return cast(Session, FakeSession())


def test_api_call_counter_counts_the_calls_of_all_sessions_per_operation() -> None:
    counter = ApiCallCounter()
    first = counter.watch(fake_session())
    second = counter.watch(fake_session())

    first.events.emit("after-call.service-quotas.ListServiceQuotas")
    second.events.emit("after-call.service-quotas.ListServiceQuotas")
    second.events.emit("after-call.s3.ListBuckets")

    assert counter.summary() == (
        "3 AWS API calls (service-quotas.ListServiceQuotas: 2, s3.ListBuckets: 1)"
    )
