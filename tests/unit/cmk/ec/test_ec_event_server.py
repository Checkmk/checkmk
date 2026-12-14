#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import contextlib
import logging
import os
import shlex
from collections.abc import Sequence
from pathlib import Path
from typing import Literal

import pytest

from cmk.utils.hostaddress import HostName

import cmk.ec.export as ec
from cmk.ec.config import Config, MatchGroups
from cmk.ec.main import (
    create_history,
    EventServer,
    EventStatus,
    StatusServer,
    StatusTableEvents,
    StatusTableHistory,
)
from cmk.ec.rule_packs import load_active_config

from .helpers import FakeStatusSocket, new_event


def _make_rule(state: ec.State) -> ec.Rule:
    return ec.Rule(
        actions=[],
        actions_in_downtime=True,
        autodelete=False,
        cancel_action_phases="always",
        cancel_actions=[],
        comment="",
        description="",
        disabled=False,
        docu_url="",
        id="patterns",
        invert_matching=False,
        sl=ec.ServiceLevel(precedence="message", value=0),
        state=state,
    )


@pytest.mark.parametrize(
    "state,priority,expected",
    [
        pytest.param(-1, ec.SyslogPriority(0), 2, id="set by syslog, prio 0"),
        pytest.param(-1, ec.SyslogPriority(1), 2, id="set by syslog, prio 1"),
        pytest.param(-1, ec.SyslogPriority(2), 2, id="set by syslog, prio 2"),
        pytest.param(-1, ec.SyslogPriority(3), 2, id="set by syslog, prio 3"),
        pytest.param(-1, ec.SyslogPriority(4), 1, id="set by syslog, prio 4"),
        pytest.param(-1, ec.SyslogPriority(5), 0, id="set by syslog, prio 5"),
        pytest.param(-1, ec.SyslogPriority(6), 0, id="set by syslog, prio 6"),
        pytest.param(-1, ec.SyslogPriority(7), 0, id="set by syslog, prio 7"),
        pytest.param(0, ec.SyslogPriority(0), 0, id="set to OK"),
        pytest.param(1, ec.SyslogPriority(0), 1, id="set to WARN"),
        pytest.param(2, ec.SyslogPriority(0), 2, id="set to CRIT"),
        pytest.param(3, ec.SyslogPriority(0), 3, id="set to UNKNOWN"),
        pytest.param(
            ("text_pattern", {"0": "^UND.*as ", "1": "Lamm", "2": "HURZ"}),
            ec.SyslogPriority(0),
            2,
            id="set via text (CRIT)",
        ),
        pytest.param(
            ("text_pattern", {"0": "^UND.*as ", "1": "Lamm", "2": "foo"}),
            ec.SyslogPriority(0),
            1,
            id="set via text (WARN)",
        ),
        pytest.param(
            ("text_pattern", {"0": "^UND.*as ", "1": "foo", "2": "bar"}),
            ec.SyslogPriority(0),
            0,
            id="set via text (OK)",
        ),
        pytest.param(
            ("text_pattern", {"0": "^UND.*as ", "1": "Lamm"}),
            ec.SyslogPriority(0),
            1,
            id="set via text (OK, missing CRIT)",
        ),
        pytest.param(
            ("text_pattern", {"0": "^UND.*as ", "2": "foo"}),
            ec.SyslogPriority(0),
            0,
            id="set via text (OK, missing WARN)",
        ),
    ],
)
def test_rewrite_event_state(
    event_server: EventServer, state: ec.State, priority: ec.SyslogPriority, expected: int
) -> None:
    rule = _make_rule(state)
    ec.compile_rule(rule)
    event = new_event(
        ec.Event(
            host=HostName("heute"),
            text='Und das Lamm schrie: "Hurz!"',
            core_host=HostName("heute"),
            priority=priority.value,
        )
    )
    assert "state" not in event

    event_server.rewrite_event(rule=rule, event=event, match_groups=MatchGroups())

    assert event["state"] == expected


def test_compiling_the_rules_keeps_the_rule_packs_for_replication_intact(
    event_server: EventServer,
) -> None:
    rule_packs = [ec.default_rule_pack([_make_rule(("text_pattern", {"2": "ERR.*"}))])]

    event_server.compile_rules(rule_packs)

    assert rule_packs == [ec.default_rule_pack([_make_rule(("text_pattern", {"2": "ERR.*"}))])]


def _reload_configuration(
    event_server: EventServer,
    settings: ec.Settings,
    config: Config,
    rule_packs: Sequence[ec.ECRulePack],
) -> None:
    config_rule_packs = config | {"rule_packs": rule_packs}
    history = create_history(
        settings,
        config_rule_packs,
        logging.getLogger("cmk.mkeventd"),
        StatusTableEvents.columns,
        StatusTableHistory.columns,
    )
    event_server.reload_configuration(config_rule_packs, history=history)


def test_rule_which_cannot_be_compiled_does_not_match(
    event_server: EventServer, event_status: EventStatus, settings: ec.Settings, config: Config
) -> None:
    # The rule would match any message, only one of its state patterns is an invalid regex.
    rule = _make_rule(("text_pattern", {"2": "(("}))
    _reload_configuration(event_server, settings, config, [ec.default_rule_pack([rule])])

    event_server.process_potential_event(new_event(ec.Event(text="Something happened")))

    assert event_status.events() == []


def _rule(
    rule_id: str, *, disabled: bool = False, drop: bool | Literal["skip_pack"] = False
) -> ec.Rule:
    """Returns a rule which matches any message"""
    rule = _make_rule(0)
    rule["id"] = rule_id
    rule["disabled"] = disabled
    rule["drop"] = drop
    return rule


def _rule_pack(pack_id: str, *rules: ec.Rule, disabled: bool = False) -> ec.ECRulePackSpec:
    return ec.ECRulePackSpec(id=pack_id, title=pack_id, disabled=disabled, rules=list(rules))


def _rule_ids_of_events(event_status: EventStatus) -> list[str | None]:
    return [event["rule_id"] for event in event_status.events()]


def test_disabled_rule_packs_and_rules_are_ignored(
    event_server: EventServer, event_status: EventStatus, settings: ec.Settings, config: Config
) -> None:
    rule_packs = [
        _rule_pack("disabled", _rule("in_disabled_pack"), disabled=True),
        _rule_pack("enabled", _rule("disabled", disabled=True), _rule("enabled")),
    ]
    _reload_configuration(event_server, settings, config, rule_packs)

    event_server.process_potential_event(new_event(ec.Event(text="Something happened")))

    assert _rule_ids_of_events(event_status) == ["enabled"]


def test_rules_of_a_rule_pack_without_the_option_to_disable_it_are_applied(
    event_server: EventServer, event_status: EventStatus, settings: ec.Settings, config: Config
) -> None:
    # Like a rule pack written by hand, without the option the GUI always sets
    rule_pack = ec.ECRulePackSpec(id="pack", title="pack", rules=[_rule("rule")])
    _reload_configuration(event_server, settings, config, [rule_pack])

    event_server.process_potential_event(new_event(ec.Event(text="Something happened")))

    assert _rule_ids_of_events(event_status) == ["rule"]


def test_a_rule_which_skips_its_rule_pack_skips_its_other_rules(
    event_server: EventServer, event_status: EventStatus, settings: ec.Settings, config: Config
) -> None:
    rule_packs = [
        _rule_pack("skipped", _rule("skipping", drop="skip_pack"), _rule("skipped")),
        _rule_pack("next", _rule("next")),
    ]
    _reload_configuration(event_server, settings, config, rule_packs)

    event_server.process_potential_event(new_event(ec.Event(text="Something happened")))

    assert _rule_ids_of_events(event_status) == ["next"]


def test_a_rule_which_drops_the_message_stops_processing_it(
    event_server: EventServer, event_status: EventStatus, settings: ec.Settings, config: Config
) -> None:
    rule_packs = [_rule_pack("pack", _rule("dropping", drop=True), _rule("matching"))]
    _reload_configuration(event_server, settings, config, rule_packs)

    event_server.process_potential_event(new_event(ec.Event(text="Something happened")))

    assert _rule_ids_of_events(event_status) == []


def test_a_cancelling_match_cancels_the_events_of_the_rule(
    event_server: EventServer, event_status: EventStatus, settings: ec.Settings, config: Config
) -> None:
    rule = _rule("disk")
    rule["match"] = "disk failed"
    rule["match_ok"] = "disk ok"
    _reload_configuration(event_server, settings, config, [_rule_pack("pack", rule)])
    event_server.process_potential_event(new_event(ec.Event(text="disk failed")))
    assert _rule_ids_of_events(event_status) == ["disk"]

    event_server.process_potential_event(new_event(ec.Event(text="disk ok")))

    assert _rule_ids_of_events(event_status) == []


def test_a_host_name_which_cannot_be_translated_is_empty(
    event_server: EventServer, event_status: EventStatus, settings: ec.Settings, config: Config
) -> None:
    # Nobody validates settings written by hand.
    config_with_translation = config | {"hostname_translation": {"regex": [("((", "x")]}}
    _reload_configuration(
        event_server, settings, config_with_translation, [_rule_pack("pack", _rule("matching"))]
    )

    event_server.process_potential_event(new_event(ec.Event(text="Something happened")))

    assert [event["host"] for event in event_status.events()] == [""]


def _fds_open_on(path: Path) -> int:
    """Counts the file descriptors of this process which are open on the given file"""
    targets = []
    for fd in Path("/proc/self/fd").iterdir():
        with contextlib.suppress(FileNotFoundError):  # closed in the meantime
            targets.append(os.readlink(fd))
    return targets.count(str(path.resolve()))


def _make_serving_fail(event_server: EventServer, settings: ec.Settings) -> None:
    """Creates the event pipe, and a directory in the spool directory, which makes serve() fail"""
    settings.paths.event_pipe.value.parent.mkdir(parents=True)
    event_server.create_pipe()
    (settings.paths.spool_dir.value / "directory").mkdir(parents=True)


def _serve_until_failing(event_server: EventServer) -> None:
    with pytest.raises(IsADirectoryError):
        event_server.serve()


def _terminate_without_serving(event_server: EventServer) -> None:
    """Lets run() only clean up, i.e. close the event pipe"""
    event_server.terminate()
    event_server.start()
    event_server.join()


def test_a_restarted_event_server_opens_the_event_pipe_only_once(
    event_server: EventServer, settings: ec.Settings
) -> None:
    _make_serving_fail(event_server, settings)
    _serve_until_failing(event_server)
    event_server.terminate()  # So that the restarted serve() returns at once

    event_server.serve()

    fds = _fds_open_on(settings.paths.event_pipe.value)
    _terminate_without_serving(event_server)
    assert fds == 1


def test_a_restarted_event_server_keeps_a_partly_read_message_from_the_event_pipe(
    event_server: EventServer, event_status: EventStatus, settings: ec.Settings, config: Config
) -> None:
    _reload_configuration(event_server, settings, config, [_rule_pack("pack", _rule("matching"))])
    _make_serving_fail(event_server, settings)
    # Unlike one opened only for writing, it needs no reader to open it.
    writer = os.open(settings.paths.event_pipe.value, os.O_RDWR | os.O_NONBLOCK)
    try:
        os.write(writer, b"before the restart\nthe start of a message")
        _serve_until_failing(event_server)
        os.write(writer, b" and its rest\n")

        _serve_until_failing(event_server)
    finally:
        os.close(writer)
        _terminate_without_serving(event_server)

    assert [event["text"] for event in event_status.events()] == [
        "before the restart",
        "the start of a message and its rest",
    ]


def test_a_terminating_event_server_closes_the_event_pipe(
    event_server: EventServer, settings: ec.Settings
) -> None:
    _make_serving_fail(event_server, settings)
    _serve_until_failing(event_server)

    _terminate_without_serving(event_server)

    assert _fds_open_on(settings.paths.event_pipe.value) == 0


def test_a_spool_file_failing_to_be_processed_is_not_processed_again(
    event_server: EventServer, settings: ec.Settings, config: Config
) -> None:
    # A file instead of the history directory makes adding the event's history entry fail.
    settings.paths.history_dir.value.parent.mkdir(parents=True, exist_ok=True)
    settings.paths.history_dir.value.touch()
    _reload_configuration(
        event_server,
        settings,
        config | {"archive_mode": "file"},
        [_rule_pack("pack", _rule("matching"))],
    )
    settings.paths.event_pipe.value.parent.mkdir(parents=True)
    event_server.create_pipe()
    spool_dir = settings.paths.spool_dir.value
    spool_dir.mkdir(parents=True)
    (spool_dir / "spooled").write_bytes(b"Something happened\n")

    with pytest.raises(OSError):
        event_server.serve()

    _terminate_without_serving(event_server)
    assert list(spool_dir.iterdir()) == []


def _counting_rule_without_options(count: int) -> ec.Rule:
    """Like a counting rule written by hand, without the options the GUI always sets"""
    rule = _rule("counting")
    rule["match"] = r"disk (\S+) full"
    rule["count"] = ec.Count(count=count, period=3600)
    return rule


def _phases_and_counts(event_status: EventStatus) -> list[tuple[str, int]]:
    return [(event["phase"], event["count"]) for event in event_status.events()]


@pytest.mark.parametrize(
    "other_message",
    [
        pytest.param(ec.Event(host=HostName("nas")), id="other host"),
        pytest.param(ec.Event(application="smartd"), id="other application"),
        pytest.param(ec.Event(text="disk /home full"), id="other match groups"),
    ],
)
def test_differing_messages_are_counted_separately_without_the_options(
    event_server: EventServer,
    event_status: EventStatus,
    settings: ec.Settings,
    config: Config,
    other_message: ec.Event,
) -> None:
    rule_packs = [_rule_pack("pack", _counting_rule_without_options(3))]
    _reload_configuration(event_server, settings, config, rule_packs)
    event_server.process_potential_event(new_event(ec.Event(text="disk /var full")))

    event_server.process_potential_event(new_event(ec.Event(text="disk /var full") | other_message))

    assert _phases_and_counts(event_status) == [("counting", 1), ("counting", 1)]


def test_messages_are_not_counted_for_acknowledged_events_without_the_option(
    event_server: EventServer,
    event_status: EventStatus,
    status_server: StatusServer,
    settings: ec.Settings,
    config: Config,
) -> None:
    rule_packs = [_rule_pack("pack", _counting_rule_without_options(1))]
    _reload_configuration(event_server, settings, config, rule_packs)
    event_server.process_potential_event(new_event(ec.Event(text="disk /var full")))
    status_server.handle_client(FakeStatusSocket(b"COMMAND UPDATE;1;harry;1;;"), True, "127.0.0.1")

    event_server.process_potential_event(new_event(ec.Event(text="disk /var full")))

    assert _phases_and_counts(event_status) == [("ack", 1), ("open", 1)]


def _rule_without_options() -> ec.Rule:
    """Like a rule written by hand, without the options the GUI always sets"""
    return ec.Rule(id="without_options")


def test_a_loaded_rule_without_the_options_is_applied(
    event_server: EventServer, event_status: EventStatus, settings: ec.Settings, config: Config
) -> None:
    # Like a rule written by hand, without the options the GUI always sets, e.g. a service level
    rules_file = settings.paths.active_config_dir.value / "conf.d" / "rules.mk"
    rules_file.parent.mkdir(parents=True)
    rule_pack = ec.default_rule_pack([_rule_without_options()])
    rules_file.write_text(f"rule_packs = [{rule_pack!r}]\n")
    rule_packs = load_active_config(settings)["rule_packs"]
    _reload_configuration(event_server, settings, config, rule_packs)

    event_server.process_potential_event(new_event(ec.Event(sl=10)))

    assert [event["sl"] for event in event_status.events()] == [10]


def test_event_gets_its_state_from_the_priority_without_the_option(
    event_server: EventServer, event_status: EventStatus, settings: ec.Settings, config: Config
) -> None:
    rule_packs = [_rule_pack("pack", _rule_without_options())]
    _reload_configuration(event_server, settings, config, rule_packs)

    event_server.process_potential_event(new_event(ec.Event(priority=4)))  # warning

    assert [event["state"] for event in event_status.events()] == [1]


@pytest.mark.parametrize(
    "rule",
    [
        pytest.param(_rule_without_options(), id="without a service level"),
        pytest.param(
            _rule("sl") | ec.Rule(sl=ec.ServiceLevel(value=20)), id="without a precedence"
        ),
    ],
)
def test_event_keeps_the_service_level_of_its_message_without_the_option(
    event_server: EventServer,
    event_status: EventStatus,
    settings: ec.Settings,
    config: Config,
    rule: ec.Rule,
) -> None:
    _reload_configuration(event_server, settings, config, [_rule_pack("pack", rule)])

    event_server.process_potential_event(new_event(ec.Event(sl=10)))

    assert [event["sl"] for event in event_status.events()] == [10]


def test_event_gets_no_service_level_without_the_option(
    event_server: EventServer, event_status: EventStatus, settings: ec.Settings, config: Config
) -> None:
    rule_packs = [_rule_pack("pack", _rule_without_options())]
    _reload_configuration(event_server, settings, config, rule_packs)

    event_server.process_potential_event(new_event(ec.Event()))

    assert [event["sl"] for event in event_status.events()] == [0]


def test_event_gets_the_contact_groups_of_its_rule_without_the_options(
    event_server: EventServer, event_status: EventStatus, settings: ec.Settings, config: Config
) -> None:
    # Like in a rule written by hand, without the options the GUI always sets
    contact_groups = ec.ContactGroups(groups=["storage"])
    rule = _rule("contact_groups") | ec.Rule(contact_groups=contact_groups)
    _reload_configuration(event_server, settings, config, [_rule_pack("pack", rule)])

    event_server.process_potential_event(new_event(ec.Event(text="disk full")))

    assert (
        ec.Event(
            contact_groups=["storage"], contact_groups_notify=True, contact_groups_precedence="host"
        ).items()
        <= event_status.events()[0].items()
    )


def test_reached_rule_limit_without_an_action_notifies(
    event_server: EventServer,
    settings: ec.Settings,
    config: Config,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    notification = tmp_path / "notification"
    fake_cmk = tmp_path / "bin" / "cmk"
    fake_cmk.parent.mkdir()
    fake_cmk.write_text(f"#!/bin/sh\ncat > {shlex.quote(str(notification))}\n")
    fake_cmk.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake_cmk.parent}{os.pathsep}{os.environ['PATH']}")
    # Like in a rule written by hand, without the action the GUI always sets
    rule = _rule("limited") | ec.Rule(event_limit=ec.RuleEventLimit(limit=1))
    _reload_configuration(event_server, settings, config, [_rule_pack("pack", rule)])

    event_server.process_potential_event(new_event(ec.Event(text="disk full")))

    # Only the GUI's default action, "stop_overflow_notify", notifies.
    assert notification.exists()
