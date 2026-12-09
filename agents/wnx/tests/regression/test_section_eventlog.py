#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# mypy: disable-error-code="no-untyped-call"
# mypy: disable-error-code="no-untyped-def"

import contextlib
import os
import platform
import re
import winreg
from itertools import repeat

import pytest
import win32evtlog  # type: ignore[import-untyped]

from .local import assert_subprocess, host, local_test, user_dir


class Globals:
    local_statefile = "eventstate.txt"
    state_pattern = re.compile(r"^(?P<logtype>[^\|]+)\|(?P<record>\d+)$")
    section = "logwatch"
    alone = True
    statedir = os.path.join(user_dir, "state")
    statefile = "eventstate_127_0_0_1.txt"  # local test uses ipv4
    testlog = "Application"
    testsource = "Test source"
    testeventtype = "Warning"
    testdescription = "Something might happen!"
    testids = [1, 2, 3]


def generate_logs():
    if platform.system() == "Windows":
        with winreg.OpenKey(  # type: ignore[attr-defined]
            winreg.HKEY_LOCAL_MACHINE,  # type: ignore[attr-defined]
            "SYSTEM\\CurrentControlSet\\Services\\Eventlog",
        ) as key:
            index = 0
            while True:
                try:
                    yield winreg.EnumKey(key, index)  # type: ignore[attr-defined]
                    index += 1

                except OSError:
                    break


# Windows SSH agent and COM spoil tests by omitting occasional events to
# Security and System logs. Ignore those logs as they are too unstable during a
# test run.
logs = [l for l in generate_logs() if l not in ["Security", "System"]]


@contextlib.contextmanager
def eventlog(logtype):  # type: ignore[misc]
    handle = win32evtlog.OpenEventLog(host, logtype)
    try:
        yield handle
    finally:
        win32evtlog.CloseEventLog(handle)


def get_last_record(logtype):
    try:
        with eventlog(logtype) as log_handle:
            oldest = win32evtlog.GetOldestEventLogRecord(log_handle)
            total = win32evtlog.GetNumberOfEventLogRecords(log_handle)
            result = oldest + total - 1
            return result if result >= 0 else 0
    except Exception:
        return 0


def get_log_state(line):
    m = Globals.state_pattern.match(line)
    if m is None:
        return None, None
    return m.group("logtype"), int(m.group("record"))


def logtitle(log):
    return re.escape(r"[[[") + log + re.escape(r"]]]")


def create_event(eventid):
    if platform.system() == "Windows":
        cmd = [
            "eventcreate.exe",
            "/l",
            Globals.testlog,
            "/t",
            Globals.testeventtype,
            "/so",
            Globals.testsource,
            "/id",
            "%d" % eventid,
            "/d",
            Globals.testdescription,
        ]
        assert_subprocess(cmd)


@pytest.fixture
def create_events():
    for i in Globals.testids:
        create_event(i)


@pytest.fixture(name="testfile")
def testfile_engine():
    return os.path.basename(__file__)


def setup_section(config, section, alone):
    config["global"]["sections"] = section if alone else [section, "systemtime"]
    return config


@pytest.fixture(name="testconfig_sections", params=["alone", "with_systemtime"])
def testconfig_sections_engine(request, make_yaml_config):
    Globals.alone = request.param == "alone"
    return setup_section(make_yaml_config, Globals.section, Globals.alone)


@pytest.fixture(name="testconfig", params=["yes", "no"], ids=["vista_api=yes", "vista_api=no"])
def testconfig_engine(request, testconfig_sections):
    log_files = [{Globals.testlog: "warn"}, {"Security": "off"}, {"System": "off"}, {"*": "off"}]
    testconfig_sections[Globals.section] = {"vista_api": request.param, "logfile": log_files}

    return testconfig_sections


@pytest.fixture(name="expected_output_no_events")
def expected_output_no_events_engine():
    if platform.system() != "Windows":
        return None

    expected = [re.escape(r"<<<%s>>>" % Globals.section), re.escape(r"[[[Application]]]")]
    if not Globals.alone:
        expected += [re.escape(r"<<<systemtime>>>"), r"\d+"]
    return expected


@pytest.fixture(name="expected_output_application_events")
def expected_output_application_events_engine():
    if platform.system() != "Windows":
        return None

    split_index = logs.index("Application") + 1
    re_str = r"|".join(
        [logtitle(l) for l in logs[split_index:]]
        + [r"[CWOu\.] \w{3} \d{2} \d{2}\:\d{2}:\d{2} \d+\.\d+ .+ .+"]
    )
    if not Globals.alone:
        re_str += r"|" + re.escape(r"<<<systemtime>>>") + r"|\d+"
    return (
        *it
        for it in (
            [re.escape(r"<<<%s>>>" % Globals.section)],
            [logtitle(l) for l in logs[:split_index]],
            [
                r"W \w{3} \d{2} \d{2}\:\d{2}:\d{2} 0\.%d %s %s"
                % (i, Globals.testsource.replace(" ", "_"), Globals.testdescription)
                for i in Globals.testids
            ],
            repeat(re_str),
        )
    )


def remove_statefiles() -> None:
    # The agent reads the first state file it finds, the one for the
    # connection's IP before the general eventstate.txt, so neither may be
    # left over from an earlier test.
    for name in (Globals.statefile, Globals.local_statefile):
        with contextlib.suppress(OSError):  # It may not exist yet.
            os.unlink(os.path.join(Globals.statedir, name))


@pytest.fixture
def no_statefile():
    if platform.system() == "Windows":
        remove_statefiles()
    yield


@pytest.fixture(params=[Globals.local_statefile, Globals.statefile])
def with_statefile(request):
    if platform.system() == "Windows":
        with contextlib.suppress(OSError):  # Directory may already exist.
            os.mkdir(Globals.statedir)
        remove_statefiles()
        with open(os.path.join(Globals.statedir, request.param), "w") as statefile:
            eventstate = {logtype: get_last_record(logtype) for logtype in logs}
            for logtype, state in eventstate.items():
                statefile.write(f"{logtype}|{state}\r\n")
    yield


@pytest.fixture
def verify_eventstate():
    # Where the agent says it read the Application log up to: at least where
    # the log ended just before the agent was asked (after the test's own
    # events, as this fixture is set up after create_events and before
    # actual_output), at most where it ends now. Other programs write to the
    # log too, so the end now is only an upper bound.
    windows = platform.system() == "Windows"
    before = get_last_record(Globals.testlog) if windows else 0
    yield
    if windows:
        after = get_last_record(Globals.testlog)
        with open(os.path.join(Globals.statedir, Globals.statefile)) as statefile:
            state = dict(get_log_state(line) for line in statefile).get(Globals.testlog)
        assert state is not None and before <= state <= after, (
            f"the agent's state for log '{Globals.testlog}' is {state}, "
            f"expected from {before} (before the agent was asked) to {after} (now)"
        )


@pytest.mark.usefixtures("no_statefile", "testconfig", "verify_eventstate")
def test_section_eventlog__no_statefile__no_events(  # type: ignore[misc]
    request,
    expected_output_no_events,
    actual_output,
    testfile,
):
    # request.node.name gives test name
    local_test(expected_output_no_events, actual_output, testfile, request.node.name)


@pytest.mark.usefixtures("with_statefile", "create_events", "testconfig", "verify_eventstate")
def test_section_eventlog__application_warnings(  # type: ignore[misc]
    request,
    expected_output_application_events,
    actual_output,
    testfile,
):
    # request.node.name gives test name
    local_test(expected_output_application_events, actual_output, testfile, request.node.name)
