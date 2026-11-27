#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# mypy: disable-error-code="explicit-any"
# mypy: disable-error-code="no-any-return"

import threading
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from typing import Any, Literal, override

from botocore.client import BaseClient

from .. import hosts
from ..config import AWSConfig, LOGGER, Tags
from ..labels import AwsResource
from .core import (
    AWSColleagueContents,
    AWSComputedContent,
    AWSLimit,
    AWSRawContent,
    AWSSection,
    AWSSectionCloudwatch,
    AWSSectionLimits,
    AWSSectionResult,
    get_seconds_since_midnight,
    is_scp_denial,
    Metrics,
    NOW,
    ResultDistributor,
    SectionProblem,
    THROTTLING_ERROR_CODES,
)

Buckets = Sequence[Mapping[Literal["Name", "CreationDate"], str | datetime]]

# The error code of a bucket whose tags AWS did not answer. It stays in the cached data,
# so that cached runs report the error too.
_TAGS_UNREADABLE = "TagsUnreadable"

# Errors that a later request will likely not get again. The data of such a run is not
# cached, so the next run asks again.
_TRANSIENT_ERROR_CODES = THROTTLING_ERROR_CODES | {
    "SlowDown",
    "InternalError",
    "ServiceUnavailable",
    "RequestTimeout",
}


def _unreadable_tags_problem(error_codes: Mapping[str, str]) -> SectionProblem:
    """AWS did not answer the tags of these buckets, for example because a policy denies it."""
    count = len(error_codes)
    return SectionProblem(
        f"Cannot read the tags of {count} S3 {'bucket' if count == 1 else 'buckets'}. "
        "They are monitored without tag labels.",
        "Buckets: " + ", ".join(f"{bucket} ({code})" for bucket, code in error_codes.items()),
    )


class ResultDistributorS3Limits(ResultDistributor):
    """
    Special mediator for distributing results from S3Limits. This mediator stores any received
    results and distributes both upon receiving and upon adding a new colleague. This is done
    because we want to run S3Limits only once (does not matter for which region, results are the
    same for all regions) and later distribute the results to S3Summary objects in other regions.

    S3Limits runs in the owner region. The regions of one account may run at the same time, so
    the owner is chosen up front, and adding and distributing hold a lock. An S3Summary that
    runs before S3Limits has distributed lists the buckets itself.
    """

    def __init__(self, owner_region: str | None) -> None:
        super().__init__()
        self._owner_region = owner_region
        self._received_results: dict[str, tuple[AWSSection, AWSComputedContent]] = {}
        self._lock = threading.Lock()

    @override
    def add(self, sender_name: str, colleague: AWSSection) -> None:
        with self._lock:
            super().add(sender_name, colleague)
            for sender, content in self._received_results.values():
                colleague.receive(sender, content)

    @override
    def distribute(self, sender: AWSSection, result: AWSComputedContent) -> None:
        with self._lock:
            self._received_results.setdefault(sender.name, (sender, result))
            super().distribute(sender, result)

    def is_owner(self, region: str) -> bool:
        return region == self._owner_region


class S3BucketHelper:
    """
    Helper Class for S3
    """

    @staticmethod
    def list_buckets(client: BaseClient) -> Buckets:
        """
        Get all buckets with LocationConstraint
        """
        # AWS rejects requests without MaxBuckets if the bucket quota is above 10,000.
        buckets: list[Any] = []
        page: dict[str, object] = {"MaxBuckets": 10000}
        while True:
            response = client.list_buckets(**page)  # type: ignore[attr-defined]
            buckets += response["Buckets"]
            if not (token := response.get("ContinuationToken")):
                break
            page["ContinuationToken"] = token

        for bucket in buckets:
            bucket_name = bucket["Name"]
            # Requests with MaxBuckets get the region with each bucket. GetBucketLocation
            # is only a fallback: a bucket policy can deny it.
            if region := bucket.get("BucketRegion"):
                bucket["LocationConstraint"] = region
                continue

            # request additional LocationConstraint information
            try:
                response = client.get_bucket_location(Bucket=bucket_name)  # type: ignore[attr-defined]
            except client.exceptions.ClientError as e:
                # An error occurred (AccessDenied) when calling the GetBucketLocation operation:
                # Access Denied
                LOGGER.info(
                    "S3BucketHelper/%(bucket_name)s: Access denied, %(error)s",
                    {"bucket_name": bucket_name, "error": e},
                )
                continue

            if response:
                if response["LocationConstraint"] is None:
                    location_constraint = "us-east-1"  # for this region, LocationConstraint is None
                else:
                    location_constraint = response["LocationConstraint"]
                bucket["LocationConstraint"] = location_constraint
        return buckets


class S3Limits(AWSSectionLimits):
    @property
    @override
    def name(self) -> str:
        return "s3_limits"

    @property
    @override
    def cache_interval(self) -> int:
        """Return the upper limit for allowed cache age.

        Data is updated at midnight, so the cache should not be older than the day.
        """
        cache_interval = int(get_seconds_since_midnight(NOW))
        LOGGER.debug(
            "Maximal allowed age of usage data cache: %(cache_interval)s sec",
            {"cache_interval": cache_interval},
        )

        return cache_interval

    @property
    @override
    def granularity(self) -> int:
        return 86400

    @override
    def _get_colleague_contents(self) -> AWSColleagueContents:
        return AWSColleagueContents(None, 0.0)

    @override
    def get_live_data(self, *args: AWSColleagueContents) -> Buckets:
        """
        There's no API method for getting account limits thus we have to
        fetch all buckets.
        """
        return S3BucketHelper.list_buckets(self._client)

    @override
    def _compute_content(
        self, raw_content: AWSRawContent, colleague_contents: AWSColleagueContents
    ) -> AWSComputedContent:
        self._add_limit(
            AWSLimit("buckets", "Buckets", 100, len(raw_content.content)), region="Global"
        )
        return AWSComputedContent(raw_content.content, raw_content.cache_timestamp)


class S3Summary(AWSSection):
    def __init__(
        self,
        client: BaseClient,
        region: str,
        config: AWSConfig,
        distributor: ResultDistributor | None = None,
    ) -> None:
        super().__init__(client, region, config, distributor=distributor)
        self._names = self._config.service_config["s3_names"]
        self._tags = self.prepare_tags_for_api_response(self._config.service_config["s3_tags"])

    @property
    @override
    def name(self) -> str:
        return "s3_summary"

    @property
    @override
    def cache_interval(self) -> int:
        """Return the upper limit for allowed cache age.

        Data is updated at midnight, so the cache should not be older than the day.
        """
        cache_interval = int(get_seconds_since_midnight(NOW))
        LOGGER.debug(
            "Maximal allowed age of usage data cache: %(cache_interval)s sec",
            {"cache_interval": cache_interval},
        )
        return cache_interval

    @property
    @override
    def granularity(self) -> int:
        return 86400

    @override
    def _get_colleague_contents(self) -> AWSColleagueContents:
        return self._received_inventory("s3_limits")

    @override
    def get_live_data(self, *args: AWSColleagueContents) -> Sequence[Mapping[str, object]]:
        (colleague_contents,) = args
        found_buckets = []
        for bucket in self._list_buckets(colleague_contents):
            bucket_name = bucket["Name"]
            tags_known = True

            try:
                response = self._client.get_bucket_tagging(Bucket=bucket_name)  # type: ignore[attr-defined]
            except self._client.exceptions.ClientError as e:
                error = e.response.get("Error", {})
                code = str(error.get("Code"))
                if code == "NoSuchBucket":
                    # The bucket list of S3Limits can be cached since midnight.
                    LOGGER.debug(
                        "%(name)s/%(bucket_name)s: The bucket no longer exists",
                        {"name": self.name, "bucket_name": bucket_name},
                    )
                    continue
                if code == "NoSuchTagSet":
                    LOGGER.debug(
                        "%(name)s/%(bucket_name)s: No tags set",
                        {"name": self.name, "bucket_name": bucket_name},
                    )
                elif is_scp_denial(error.get("Message", "")):
                    # The organization chose to deny it, so it is no error.
                    LOGGER.info(
                        "%(name)s/%(bucket_name)s: A service control policy denies the tags",
                        {"name": self.name, "bucket_name": bucket_name},
                    )
                    tags_known = False
                else:
                    LOGGER.warning(
                        "%(name)s/%(bucket_name)s: Cannot read the tags: %(error)s",
                        {"name": self.name, "bucket_name": bucket_name, "error": e},
                    )
                    tags_known = False
                    bucket[_TAGS_UNREADABLE] = code
                    if code in _TRANSIENT_ERROR_CODES:
                        self._keep_out_of_cache()
                response = {}

            tagging = self._get_response_content(response, "TagSet")
            # Unknown tags are no proof that the bucket does not match the tag filter.
            if not tags_known or self._matches_tag_conditions(tagging):
                bucket["Tagging"] = tagging  # Legacy tags, to be removed when check is adapted
                bucket["TagsForCmkLabels"] = self.process_tags_for_cmk_labels(tagging)
                found_buckets.append(bucket)
        return found_buckets

    def _list_buckets(
        self, colleague_contents: AWSColleagueContents
    ) -> Sequence[dict[str, object]]:
        # use previous fetched data or fetch it now
        bucket_list: Any = (
            S3BucketHelper.list_buckets(self._client)
            if colleague_contents.content is None
            else colleague_contents.content
        )

        # filter buckets by region
        bucket_list = [
            bucket
            for bucket in bucket_list
            if "LocationConstraint" in bucket and bucket["LocationConstraint"] == self.region
        ]

        # filter buckets by name if there is a filter
        if self._names is not None:
            return [bucket for bucket in bucket_list if bucket["Name"] in self._names]

        return bucket_list

    def _matches_tag_conditions(self, tagging: Tags) -> bool:
        if self._names is not None:
            return True
        if self._tags is None:
            return True
        return any(tag in self._tags for tag in tagging)

    @override
    def _compute_content(
        self, raw_content: AWSRawContent, colleague_contents: AWSColleagueContents
    ) -> AWSComputedContent:
        # Report from the data, not from the request, so that cached runs report it too.
        unreadable = {
            bucket["Name"]: bucket[_TAGS_UNREADABLE]
            for bucket in raw_content.content
            if _TAGS_UNREADABLE in bucket
        }
        self.problems = [_unreadable_tags_problem(unreadable)] if unreadable else []
        return AWSComputedContent(
            {
                bucket["Name"]: {
                    key: value for key, value in bucket.items() if key != _TAGS_UNREADABLE
                }
                for bucket in raw_content.content
            },
            raw_content.cache_timestamp,
        )

    @override
    def _create_results(self, computed_content: AWSComputedContent) -> list[AWSSectionResult]:
        return [
            AWSSectionResult(
                self._target_host(hosts.AccountScope()), list(computed_content.content.values())
            )
        ]


class S3(AWSSectionCloudwatch):
    @property
    @override
    def name(self) -> str:
        return "s3"

    @property
    @override
    def cache_interval(self) -> int:
        # BucketSizeBytes and NumberOfObjects are available per day
        # and must include 00:00h
        """Return the upper limit for allowed cache age.

        Data is updated at midnight, so the cache should not be older than the day.
        """
        cache_interval = int(get_seconds_since_midnight(NOW))
        LOGGER.debug(
            "Maximal allowed age of usage data cache: %(cache_interval)s sec",
            {"cache_interval": cache_interval},
        )
        return cache_interval

    @property
    @override
    def granularity(self) -> int:
        return 86400

    @override
    def _get_colleague_contents(self) -> AWSColleagueContents:
        colleague = self._received_results.get("s3_summary")
        if colleague and colleague.content:
            return AWSColleagueContents(colleague.content, colleague.cache_timestamp)
        return AWSColleagueContents({}, 0.0)

    @override
    def _get_metrics(self, colleague_contents: AWSColleagueContents) -> Metrics:
        metrics: Metrics = []
        for idx, bucket_name in enumerate(colleague_contents.content):
            for metric_name, unit, storage_classes in [
                (
                    "BucketSizeBytes",
                    "Bytes",
                    [
                        "StandardStorage",
                        "StandardIAStorage",
                        "ReducedRedundancyStorage",
                    ],
                ),
                ("NumberOfObjects", "Count", ["AllStorageTypes"]),
            ]:
                for storage_class in storage_classes:
                    metrics.append(
                        {
                            "Id": self._create_id_for_metric_data_query(
                                idx, metric_name, storage_class
                            ),
                            "Label": bucket_name,
                            "MetricStat": {
                                "Metric": {
                                    "Namespace": "AWS/S3",
                                    "MetricName": metric_name,
                                    "Dimensions": [
                                        {
                                            "Name": "BucketName",
                                            "Value": bucket_name,
                                        },
                                        {
                                            "Name": "StorageType",
                                            "Value": storage_class,
                                        },
                                    ],
                                },
                                "Period": self.period,
                                "Stat": "Average",
                                "Unit": unit,
                            },
                        }
                    )
        return metrics

    @override
    def _compute_content(
        self, raw_content: AWSRawContent, colleague_contents: AWSColleagueContents
    ) -> AWSComputedContent:
        for row in raw_content.content:
            bucket = colleague_contents.content.get(row["Label"])
            if bucket:
                row.update(bucket)
        return AWSComputedContent(raw_content.content, raw_content.cache_timestamp)

    @override
    def _create_results(self, computed_content: AWSComputedContent) -> list[AWSSectionResult]:
        return [AWSSectionResult(self._target_host(hosts.AccountScope()), computed_content.content)]


def _rows_by_bucket(
    rows: Sequence[Mapping[str, Any]],
) -> Mapping[str, Sequence[Mapping[str, Any]]]:
    rows_by_bucket: dict[str, list[Mapping[str, Any]]] = {}
    for row in rows:
        rows_by_bucket.setdefault(row["Label"], []).append(row)
    return rows_by_bucket


def _bucket_results(
    to_host: Callable[[hosts.S3Bucket], hosts.TargetHost],
    region: str,
    partition: str,
    rows_by_bucket: Mapping[str, Sequence[Mapping[str, Any]]],
) -> list[AWSSectionResult]:
    """One result per bucket host. A section only sees the buckets of its own region."""
    results = []
    for bucket_name, bucket_rows in rows_by_bucket.items():
        host = to_host(hosts.S3Bucket(bucket_name, f"arn:{partition}:s3:::{bucket_name}"))
        # The rows carry the data of the S3 summary, if it still has the bucket.
        tags = bucket_rows[0].get("TagsForCmkLabels", {})
        results.append(
            AWSSectionResult(
                host,
                bucket_rows,
                AwsResource(
                    service="s3",
                    name=bucket_name,
                    resource_id=bucket_name,
                    region=region,
                    tags=tags,
                ),
            )
        )
    return results


class S3Bucket(AWSSection):
    @property
    @override
    def name(self) -> str:
        return "s3_bucket"

    @property
    @override
    def cache_interval(self) -> int:
        return int(get_seconds_since_midnight(NOW))

    @override
    def _get_colleague_contents(self) -> AWSColleagueContents:
        colleague = self._received_results.get("s3")
        if colleague and colleague.content:
            return AWSColleagueContents(colleague.content, colleague.cache_timestamp)
        return AWSColleagueContents([], 0.0)

    @override
    def get_live_data(self, *args: AWSColleagueContents) -> Sequence[Mapping[str, object]]:
        (colleague_contents,) = args
        return colleague_contents.content

    @override
    def _compute_content(
        self, raw_content: AWSRawContent, colleague_contents: AWSColleagueContents
    ) -> AWSComputedContent:
        return AWSComputedContent(raw_content.content, raw_content.cache_timestamp)

    @override
    def _create_results(self, computed_content: AWSComputedContent) -> list[AWSSectionResult]:
        return _bucket_results(
            self._target_host,
            self._region,
            self._client.meta.partition,
            _rows_by_bucket(computed_content.content),
        )


class S3Requests(AWSSectionCloudwatch):
    @property
    @override
    def name(self) -> str:
        return "s3_requests"

    @property
    @override
    def cache_interval(self) -> int:
        return 300

    @property
    @override
    def granularity(self) -> int:
        return 300

    @override
    def _get_colleague_contents(self) -> AWSColleagueContents:
        colleague = self._received_results.get("s3_summary")
        if colleague and colleague.content:
            return AWSColleagueContents(colleague.content, colleague.cache_timestamp)
        return AWSColleagueContents({}, 0.0)

    @override
    def _get_metrics(self, colleague_contents: AWSColleagueContents) -> Metrics:
        metrics: Metrics = []
        for idx, bucket_name in enumerate(colleague_contents.content):
            for metric_name, unit, stat in [
                ("AllRequests", "Count", "Sum"),
                ("GetRequests", "Count", "Sum"),
                ("PutRequests", "Count", "Sum"),
                ("DeleteRequests", "Count", "Sum"),
                ("HeadRequests", "Count", "Sum"),
                ("PostRequests", "Count", "Sum"),
                ("SelectRequests", "Count", "Sum"),
                # The following two metrics seem to have the wrong name in the documentation
                # https://docs.aws.amazon.com/AmazonS3/latest/dev/cloudwatch-monitoring.html
                ("SelectBytesScanned", "Bytes", "Sum"),
                ("SelectBytesReturned", "Bytes", "Sum"),
                ("ListRequests", "Count", "Sum"),
                ("BytesDownloaded", "Bytes", "Sum"),
                ("BytesUploaded", "Bytes", "Sum"),
                ("4xxErrors", "Count", "Sum"),
                ("5xxErrors", "Count", "Sum"),
                ("FirstByteLatency", "Milliseconds", "Average"),
                ("TotalRequestLatency", "Milliseconds", "Average"),
            ]:
                metrics.append(
                    {
                        "Id": self._create_id_for_metric_data_query(idx, metric_name),
                        "Label": bucket_name,
                        "MetricStat": {
                            "Metric": {
                                "Namespace": "AWS/S3",
                                "MetricName": metric_name,
                                "Dimensions": [
                                    {"Name": "BucketName", "Value": bucket_name},
                                    {"Name": "FilterId", "Value": "EntireBucket"},
                                ],
                            },
                            "Period": self.period,
                            "Stat": stat,
                            "Unit": unit,
                        },
                    }
                )
        return metrics

    @override
    def _compute_content(
        self, raw_content: AWSRawContent, colleague_contents: AWSColleagueContents
    ) -> AWSComputedContent:
        for row in raw_content.content:
            bucket = colleague_contents.content.get(row["Label"])
            if bucket:
                row.update(bucket)
        return AWSComputedContent(raw_content.content, raw_content.cache_timestamp)

    @override
    def _create_results(self, computed_content: AWSComputedContent) -> list[AWSSectionResult]:
        return _bucket_results(
            self._target_host,
            self._region,
            self._client.meta.partition,
            _rows_by_bucket(computed_content.content),
        )
