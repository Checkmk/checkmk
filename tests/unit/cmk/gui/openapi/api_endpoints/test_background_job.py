#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from http import HTTPStatus
from pathlib import Path

from cmk.gui.background_job.job import BackgroundJob, JobStatusSpec, JobStatusStore
from tests.testlib.unit.rest_api_client import ClientRegistry


def _job_started_by(job_id: str, owner: str) -> None:
    work_dir = BackgroundJob(job_id).get_work_dir()
    Path(work_dir).mkdir(parents=True)
    JobStatusStore(work_dir).write(
        JobStatusSpec(
            state="finished",
            started=0.0,
            pid=None,
            loginfo={"JobProgressUpdate": [], "JobResult": [], "JobException": []},
            is_active=False,
            user=owner,
        )
    )


def _log_in_without_seeing_foreign_jobs(clients: ClientRegistry) -> None:
    clients.UserRole.clone(body={"role_id": "admin", "new_role_id": "own_jobs_only"})
    clients.UserRole.edit(
        role_id="own_jobs_only",
        body={"new_permissions": {"background_jobs.see_foreign_jobs": "no"}},
    )
    clients.User.create(
        username="operator",
        fullname="Operator",
        auth_option={"auth_type": "password", "password": "operator-password"},
        roles=["own_jobs_only"],
    )
    clients.BackgroundJob.set_credentials("operator", "operator-password")


def test_a_foreign_job_is_hidden_without_the_permission_to_see_it(
    clients: ClientRegistry,
) -> None:
    _job_started_by("some_job", owner="someone_else")
    _log_in_without_seeing_foreign_jobs(clients)

    clients.BackgroundJob.get("some_job", expect_ok=False).assert_status_code(HTTPStatus.NOT_FOUND)


def test_an_own_job_is_shown_without_the_permission_to_see_foreign_ones(
    clients: ClientRegistry,
) -> None:
    _job_started_by("some_job", owner="operator")
    _log_in_without_seeing_foreign_jobs(clients)

    clients.BackgroundJob.get("some_job").assert_status_code(HTTPStatus.OK)


def test_a_foreign_job_is_shown_with_the_permission_to_see_it(clients: ClientRegistry) -> None:
    _job_started_by("some_job", owner="someone_else")

    clients.BackgroundJob.get("some_job").assert_status_code(HTTPStatus.OK)
