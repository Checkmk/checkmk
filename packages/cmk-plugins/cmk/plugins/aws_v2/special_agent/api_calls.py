#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""Counts the AWS API calls of one agent run, to show where the requests go."""

import threading
from collections import Counter

import boto3


class ApiCallCounter:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._calls: Counter[str] = Counter()

    def watch(self, session: boto3.session.Session) -> boto3.session.Session:
        # botocore sends this event once per API call, after all its retries.
        session.events.register("after-call", self._count)
        return session

    def _count(self, event_name: str, **_kwargs: object) -> None:
        operation = event_name.removeprefix("after-call.")
        with self._lock:
            self._calls[operation] += 1

    def summary(self) -> str:
        with self._lock:
            calls = self._calls.most_common()
        listing = ", ".join(f"{operation}: {count}" for operation, count in calls)
        return f"{sum(count for _operation, count in calls)} AWS API calls ({listing})"


API_CALLS = ApiCallCounter()
