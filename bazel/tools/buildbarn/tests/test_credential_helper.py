#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import base64
import calendar
import email.message
import fcntl
import http.server
import io
import json
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from http import HTTPStatus
from pathlib import Path

import pytest
from credential_helper import main, open_without_redirects

NOW = 1_800_000_000.0
REGISTRY = "int-registry.lan.checkmk.net"
REPOSITORY = "ci-qemu/buildbarn"


def _token(
    *,
    sub: str | None = "some.developer",
    actions: Sequence[str] | str = ("pull",),
    name: str = REPOSITORY,
    issued: float = NOW - 10,
    lifetime: int | None = 1800,
    exp: float | None = None,
    serial: int = 0,
) -> str:
    """A token shaped like Harbor's. The helper does not check the signature: the executor does."""
    claims: dict[str, object] = {
        "iss": "harbor-token-issuer",
        "aud": "harbor-registry",
        "iat": int(issued),
        "nbf": int(issued),
        "jti": str(serial),
        "access": [
            {
                "type": "repository",
                "name": name,
                "actions": actions if isinstance(actions, str) else list(actions),
            }
        ],
    }
    if sub is not None:
        claims["sub"] = sub
    if exp is not None:
        claims["exp"] = exp
    elif lifetime is not None:
        claims["exp"] = int(issued) + lifetime
    header, payload = (
        base64.urlsafe_b64encode(json.dumps(part).encode()).rstrip(b"=").decode()
        for part in ({"alg": "RS256", "typ": "JWT"}, claims)
    )
    return f"{header}.{payload}.c2lnbmF0dXJl"


@dataclass
class _Harbor:
    """Harbor's token service, which keeps the requests.

    It answers every request with `token`, or with a token of its own for each
    request (`fresh`), or with `body` as it is.
    """

    token: str | None = field(default_factory=_token)
    fresh: bool = False
    body: bytes | None = None
    reachable: bool = True
    status: HTTPStatus = HTTPStatus.OK
    # Set, it holds every answer back until the event is set.
    hold: threading.Event | None = None
    requests: list[urllib.request.Request] = field(default_factory=list)

    def urlopen(self, request: urllib.request.Request, **_kwargs: object) -> io.BytesIO:
        self.requests.append(request)
        serial = len(self.requests)
        if self.hold:
            self.hold.wait(10)
        if not self.reachable:
            raise urllib.error.URLError("connection refused")
        if self.status != HTTPStatus.OK:
            raise urllib.error.HTTPError(
                request.full_url, self.status, "no", email.message.Message(), None
            )
        if self.body is not None:
            return io.BytesIO(self.body)
        token = _token(serial=serial) if self.fresh else self.token
        return io.BytesIO(json.dumps({"token": token}).encode())


@dataclass
class _Run:
    code: int
    stdout: str
    stderr: str

    @property
    def bearer(self) -> str:
        (header,) = json.loads(self.stdout)["headers"]["Authorization"]
        return str(header)


@dataclass
class _Laptop:
    """A developer's home directory, and the helper as Bazel runs it there"""

    home: Path
    now: float = NOW
    slept: list[float] = field(default_factory=list)
    environ: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.environ = {"HOME": str(self.home), "PATH": f"{self.home}/bin:/usr/bin:/bin"}

    @property
    def state(self) -> Path:
        return self.home / ".cache/cmk-buildbarn-login/state.json"

    def docker_config(self, config: object, directory: Path | None = None) -> None:
        directory = directory or self.home / ".docker"
        directory.mkdir(exist_ok=True)
        (directory / "config.json").write_text(json.dumps(config))

    def docker_login(self, user: str = "some.developer", password: str = "secret") -> None:
        self.docker_config({"auths": {REGISTRY: {"auth": _basic(user, password)}}})

    def credential_store(self, name: str, answer: str, known_as: str = REGISTRY) -> None:
        """A docker-credential-<name> on PATH that answers `get` for the registry"""
        store = self.home / f"bin/docker-credential-{name}"
        store.parent.mkdir(exist_ok=True)
        store.write_text(
            f'#!/bin/sh\n[ "$1" = get ] && [ "$(cat)" = {known_as} ] || exit 1\n{answer}\n'
        )
        store.chmod(0o755)

    def get(
        self,
        harbor: _Harbor,
        argv: Sequence[str] = ("get",),
        budget: float = 8.0,
        sleep: Callable[[float], None] | None = None,
    ) -> _Run:
        stdout, stderr = io.StringIO(), io.StringIO()
        code = main(
            argv=argv,
            stdin=io.StringIO('{"uri": "https://buildbarn.example:443/service"}'),
            stdout=stdout,
            stderr=stderr,
            environ=self.environ,
            urlopen=harbor.urlopen,
            now=lambda: self.now,
            sleep=sleep or self.slept.append,
            budget=budget,
        )
        return _Run(code, stdout.getvalue(), stderr.getvalue())


def _basic(user: str, password: str) -> str:
    return base64.b64encode(f"{user}:{password}".encode()).decode()


def _stored(user: str, password: str) -> str:
    """What a credential store prints for a login it has"""
    return "echo '" + json.dumps({"Username": user, "Secret": password}) + "'"


@pytest.fixture(name="laptop")
def fixture_laptop(tmp_path: Path) -> _Laptop:
    return _Laptop(tmp_path)


def test_a_logged_in_member_gets_harbors_token_as_bearer(laptop: _Laptop) -> None:
    laptop.docker_login()
    harbor = _Harbor()

    run = laptop.get(harbor)

    assert run.code == 0
    assert run.bearer == f"Bearer {harbor.token}"


def test_harbor_is_asked_with_the_stored_login_whether_it_may_pull(laptop: _Laptop) -> None:
    laptop.docker_login("some.developer", "secret")
    harbor = _Harbor()

    laptop.get(harbor)

    (request,) = harbor.requests
    assert request.full_url == (
        f"https://{REGISTRY}/service/token"
        "?service=harbor-registry&scope=repository%3Aci-qemu%2Fbuildbarn%3Apull"
    )
    assert request.get_header("Authorization") == "Basic " + _basic("some.developer", "secret")


def test_bazel_is_told_to_come_back_before_the_token_runs_out(laptop: _Laptop) -> None:
    laptop.docker_login()
    harbor = _Harbor(_token(issued=1_800_000_000))

    run = laptop.get(harbor)

    # 30 minutes of life, less a margin of 5, and no fractions of a second
    assert json.loads(run.stdout)["expires"] == "2027-01-15T08:25:00Z"


def test_a_token_is_reused_while_it_is_good_for_a_while_yet(laptop: _Laptop) -> None:
    laptop.docker_login()
    harbor = _Harbor(fresh=True)
    first = laptop.get(harbor)
    laptop.now += 15 * 60

    second = laptop.get(harbor)

    assert second.bearer == first.bearer


def test_a_new_docker_login_does_not_get_the_token_of_the_login_before(laptop: _Laptop) -> None:
    laptop.docker_login("other.developer")
    harbor = _Harbor(_token(sub="other.developer"))
    laptop.get(harbor)
    laptop.docker_login("some.developer")
    harbor.token = _token()

    run = laptop.get(harbor)

    assert run.bearer == f"Bearer {harbor.token}"


def test_a_token_reused_at_the_last_moment_leaves_bazel_five_minutes(laptop: _Laptop) -> None:
    laptop.docker_login()
    harbor = _Harbor()
    laptop.get(harbor)
    # 30 minutes of life, and reused while more than 10 are left
    laptop.now += 20 * 60 - 1

    run = laptop.get(harbor)

    expires = calendar.timegm(
        time.strptime(json.loads(run.stdout)["expires"], "%Y-%m-%dT%H:%M:%SZ")
    )
    assert expires - laptop.now >= 5 * 60


def test_a_token_about_to_run_out_is_replaced(laptop: _Laptop) -> None:
    laptop.docker_login()
    harbor = _Harbor()
    laptop.get(harbor)
    laptop.now += 25 * 60
    harbor.token = _token(issued=laptop.now - 10)

    run = laptop.get(harbor)

    assert run.bearer == f"Bearer {harbor.token}"


def test_a_new_token_is_held_back_for_the_second_it_was_signed_in(laptop: _Laptop) -> None:
    laptop.docker_login()

    laptop.get(_Harbor())

    assert laptop.slept == [1]


def test_a_clock_ahead_of_harbors_still_gives_bazel_the_tokens_whole_life(
    laptop: _Laptop,
) -> None:
    laptop.docker_login()
    laptop.now = 1_800_000_000 + 25 * 60

    run = laptop.get(_Harbor(_token(issued=1_800_000_000)))

    # 30 minutes from now here, less the margin of 5
    assert json.loads(run.stdout)["expires"] == "2027-01-15T08:50:00Z"


def test_a_clock_behind_harbors_does_not_keep_a_token_past_its_life(laptop: _Laptop) -> None:
    laptop.docker_login()
    laptop.now = NOW - 60 * 60
    harbor = _Harbor(fresh=True)
    first = laptop.get(harbor)
    laptop.now += 25 * 60

    second = laptop.get(harbor)

    assert second.bearer != first.bearer


def test_a_token_is_not_reused_after_the_clock_was_set_back(laptop: _Laptop) -> None:
    laptop.docker_login()
    harbor = _Harbor(fresh=True)
    first = laptop.get(harbor)
    laptop.now -= 60 * 60

    second = laptop.get(harbor)

    assert second.bearer != first.bearer


@pytest.mark.parametrize("exp", [float("inf"), float("nan"), 1e20, NOW + 30 * 24 * 60 * 60])
def test_a_token_with_an_end_nobody_can_reckon_with_is_not_handed_on(
    laptop: _Laptop, exp: float
) -> None:
    laptop.docker_login()

    run = laptop.get(_Harbor(_token(exp=exp)))

    assert run.code == 1
    assert run.stdout == ""
    assert "is good for" in run.stderr


def test_an_answer_too_long_for_a_token_is_not_taken_for_one(laptop: _Laptop) -> None:
    laptop.docker_login()
    padded = json.dumps({"token": _token(), "padding": "x" * 70_000}).encode()

    run = laptop.get(_Harbor(body=padded))

    assert run.code == 1
    assert "is not a token" in run.stderr


def test_a_harbor_that_takes_too_long_is_given_up_on_before_bazel_does(laptop: _Laptop) -> None:
    laptop.docker_login()
    harbor = _Harbor(hold=threading.Event())

    run = laptop.get(harbor, budget=0.3)

    assert harbor.hold
    harbor.hold.set()
    assert run.code == 1
    assert "did not answer in time" in run.stderr


@pytest.mark.parametrize("lifetime", [None, 300])
def test_a_token_bazel_could_not_use_for_long_is_not_handed_on(
    laptop: _Laptop, lifetime: int | None
) -> None:
    laptop.docker_login()

    run = laptop.get(_Harbor(_token(lifetime=lifetime)))

    assert run.code == 1
    assert run.stdout == ""
    assert "is good for" in run.stderr


def test_without_a_stored_login_it_says_how_to_log_in(laptop: _Laptop) -> None:
    harbor = _Harbor()

    run = laptop.get(harbor)

    assert run.code == 1
    assert run.stdout == ""
    assert f"Run: docker login {REGISTRY}" in run.stderr
    assert not harbor.requests


@pytest.mark.parametrize(
    ["token", "message"],
    [
        pytest.param(
            _token(sub=None, actions=()),
            "did not accept the login of some.developer",
            id="wrong password: Harbor signs a token for nobody",
        ),
        pytest.param(
            _token(actions=()),
            "some.developer may not pull from the Harbor project ci-qemu",
            id="not a member of the project",
        ),
        pytest.param(
            _token(name="library/hello-world"),
            "some.developer may not pull from the Harbor project ci-qemu",
            id="a token for another repository",
        ),
        pytest.param(
            _token(actions="pullover"),
            "some.developer may not pull from the Harbor project ci-qemu",
            id="actions that are no list",
        ),
    ],
)
def test_a_token_that_would_not_be_let_in_is_not_handed_to_bazel(
    laptop: _Laptop, token: str, message: str
) -> None:
    laptop.docker_login()

    run = laptop.get(_Harbor(token))

    assert run.code == 1
    assert run.stdout == ""
    assert message in run.stderr
    assert "secret" not in run.stderr


@pytest.mark.parametrize(
    "name",
    [
        pytest.param("robot-ci-qemu+push", id="a project's robot here"),
        pytest.param("robot-scanner", id="a robot of the whole Harbor here"),
        pytest.param("robot$scanner", id="Harbor's own prefix"),
        pytest.param("other+name", id="any name with a plus"),
    ],
)
def test_a_robot_account_is_told_to_log_in_as_a_person(laptop: _Laptop, name: str) -> None:
    laptop.docker_login(name)

    run = laptop.get(_Harbor(_token(sub=name)))

    assert run.code == 1
    assert "robot account" in run.stderr


def test_a_refused_login_is_not_tried_again_right_away(laptop: _Laptop) -> None:
    laptop.docker_login()
    harbor = _Harbor(_token(sub=None, actions=()))
    laptop.get(harbor)
    laptop.now += 60

    run = laptop.get(harbor)

    assert run.code == 1
    assert "did not accept the login" in run.stderr
    assert len(harbor.requests) == 1


def test_who_may_not_pull_is_asked_about_again_at_once(laptop: _Laptop) -> None:
    laptop.docker_login()
    harbor = _Harbor(_token(actions=()))
    laptop.get(harbor)
    harbor.token = _token()

    run = laptop.get(harbor)

    assert run.code == 0


def test_a_refused_login_is_tried_again_after_a_few_minutes(laptop: _Laptop) -> None:
    laptop.docker_login()
    harbor = _Harbor(_token(sub=None, actions=()))
    laptop.get(harbor)
    laptop.now += 6 * 60
    harbor.token = _token(issued=laptop.now - 10)

    run = laptop.get(harbor)

    assert run.code == 0


@pytest.mark.parametrize("status", [HTTPStatus.UNAUTHORIZED, HTTPStatus.FORBIDDEN])
def test_a_login_harbor_turns_away_outright_is_not_tried_again_right_away(
    laptop: _Laptop, status: HTTPStatus
) -> None:
    laptop.docker_login()
    harbor = _Harbor(status=status)
    laptop.get(harbor)

    run = laptop.get(harbor)

    assert "did not accept the login" in run.stderr
    assert len(harbor.requests) == 1


def test_an_error_of_harbor_is_asked_about_again_next_time(laptop: _Laptop) -> None:
    laptop.docker_login()
    harbor = _Harbor(status=HTTPStatus.INTERNAL_SERVER_ERROR)
    laptop.get(harbor)

    laptop.get(harbor)

    assert len(harbor.requests) == 2


@pytest.mark.parametrize(
    "harbor",
    [
        pytest.param(_Harbor(status=HTTPStatus.INTERNAL_SERVER_ERROR), id="an error of Harbor"),
        pytest.param(_Harbor(reachable=False), id="Harbor unreachable"),
        pytest.param(_Harbor(_token(sub=None, actions=())), id="a refused login"),
    ],
)
def test_no_message_gives_the_password_away(laptop: _Laptop, harbor: _Harbor) -> None:
    laptop.docker_login(password="hunter2hunter2")

    run = laptop.get(harbor)

    assert run.code == 1
    assert "hunter2" not in run.stderr
    assert _basic("some.developer", "hunter2hunter2") not in run.stderr


@pytest.mark.parametrize(
    "harbor",
    [
        pytest.param(_Harbor(), id="after a login Harbor took"),
        pytest.param(_Harbor(_token(sub=None, actions=())), id="after one it refused"),
    ],
)
def test_the_password_is_not_kept_with_the_token(laptop: _Laptop, harbor: _Harbor) -> None:
    laptop.docker_login(password="hunter2hunter2")

    laptop.get(harbor)

    kept = laptop.state.read_text()
    assert "hunter2" not in kept
    assert _basic("some.developer", "hunter2hunter2") not in kept


def test_a_token_after_a_refusal_is_kept_like_any_other(laptop: _Laptop) -> None:
    laptop.docker_login(password="stale")
    harbor = _Harbor(_token(sub=None, actions=()))
    laptop.get(harbor)
    laptop.docker_login(password="fresh")
    harbor.token, harbor.fresh = None, True
    second = laptop.get(harbor)

    third = laptop.get(harbor)

    assert third.bearer == second.bearer


def test_an_answer_that_is_no_token_is_not_taken_for_a_wrong_password(laptop: _Laptop) -> None:
    laptop.docker_login()
    harbor = _Harbor(token=None)
    laptop.get(harbor)

    run = laptop.get(harbor)

    assert run.code == 1
    assert "is not a token" in run.stderr
    assert len(harbor.requests) == 2


def test_a_refusal_remembered_from_a_later_time_does_not_count(laptop: _Laptop) -> None:
    laptop.docker_login()
    harbor = _Harbor(_token(sub=None, actions=()))
    laptop.get(harbor)
    laptop.now -= 60 * 60
    harbor.token = _token(issued=laptop.now - 10)

    run = laptop.get(harbor)

    assert run.code == 0


def test_a_new_docker_login_is_tried_at_once_after_a_refusal(laptop: _Laptop) -> None:
    laptop.docker_login(password="stale")
    harbor = _Harbor(_token(sub=None, actions=()))
    laptop.get(harbor)
    laptop.docker_login(password="fresh")
    harbor.token = _token()

    run = laptop.get(harbor)

    assert run.code == 0


def test_an_unreachable_harbor_is_reported(laptop: _Laptop) -> None:
    laptop.docker_login()

    run = laptop.get(_Harbor(reachable=False))

    assert run.code == 1
    assert f"no token from https://{REGISTRY}" in run.stderr


def test_an_unreachable_harbor_is_asked_again_next_time(laptop: _Laptop) -> None:
    laptop.docker_login()
    harbor = _Harbor(reachable=False)
    laptop.get(harbor)

    laptop.get(harbor)

    assert len(harbor.requests) == 2


def test_the_login_of_a_docker_credential_store_is_used(laptop: _Laptop) -> None:
    laptop.credential_store("fake", _stored("stored.developer", "from-the-store"))
    laptop.docker_config({"credsStore": "fake"})
    harbor = _Harbor()

    laptop.get(harbor)

    (request,) = harbor.requests
    assert request.get_header("Authorization") == "Basic " + _basic(
        "stored.developer", "from-the-store"
    )


def test_a_store_named_for_the_registry_goes_before_the_general_one(laptop: _Laptop) -> None:
    laptop.credential_store("registry", _stored("registry.login", "one"))
    laptop.credential_store("general", _stored("general.login", "two"))
    laptop.docker_config({"credHelpers": {REGISTRY: "registry"}, "credsStore": "general"})
    harbor = _Harbor()

    laptop.get(harbor)

    (request,) = harbor.requests
    assert request.get_header("Authorization") == "Basic " + _basic("registry.login", "one")


def test_with_a_store_a_password_left_in_the_config_file_is_not_used(laptop: _Laptop) -> None:
    laptop.credential_store("empty", "echo 'credentials not found in native keychain'; exit 1")
    laptop.docker_config(
        {"credsStore": "empty", "auths": {REGISTRY: {"auth": _basic("file.login", "three")}}}
    )
    harbor = _Harbor()

    run = laptop.get(harbor)

    assert "no login" in run.stderr
    assert not harbor.requests


def test_a_login_the_store_files_under_the_registrys_url_is_found(laptop: _Laptop) -> None:
    laptop.credential_store(
        "urls", _stored("stored.developer", "from-the-store"), known_as=f"https://{REGISTRY}"
    )
    laptop.docker_config({"credsStore": "urls"})

    run = laptop.get(_Harbor())

    assert run.code == 0


def test_a_credential_store_that_cannot_be_run_is_named(laptop: _Laptop) -> None:
    laptop.docker_config({"credsStore": "gone"})

    run = laptop.get(_Harbor())

    assert run.code == 1
    assert "docker-credential-gone" in run.stderr
    assert "Run: docker login" not in run.stderr


def test_a_credential_store_that_takes_too_long_is_named(laptop: _Laptop) -> None:
    laptop.credential_store("slow", "sleep 5")
    laptop.docker_config({"credsStore": "slow"})

    run = laptop.get(_Harbor(), budget=0.3)

    assert run.code == 1
    assert "docker-credential-slow did not answer" in run.stderr


def test_what_a_failing_credential_store_complains_of_is_passed_on(laptop: _Laptop) -> None:
    laptop.credential_store("locked", "echo 'the keyring is locked' >&2; exit 1")
    laptop.docker_config({"credsStore": "locked"})

    run = laptop.get(_Harbor())

    assert run.code == 1
    assert "the keyring is locked" in run.stderr


def test_what_a_failing_credential_store_printed_is_not_used_or_shown(laptop: _Laptop) -> None:
    laptop.credential_store(
        "failing", _stored("stored.developer", "from-the-store") + "; echo 'oops' >&2; exit 1"
    )
    laptop.docker_config({"credsStore": "failing"})
    harbor = _Harbor()

    run = laptop.get(harbor)

    assert not harbor.requests
    assert "from-the-store" not in run.stderr


def test_a_credential_store_that_prints_no_text_counts_as_no_login(laptop: _Laptop) -> None:
    laptop.credential_store("binary", "printf '\\377\\376'")
    laptop.docker_config({"credsStore": "binary"})

    run = laptop.get(_Harbor())

    assert run.code == 1
    assert "no login" in run.stderr


def test_a_login_stored_under_the_registrys_url_is_found(laptop: _Laptop) -> None:
    laptop.docker_config(
        {"auths": {f"https://{REGISTRY}/v2/": {"auth": _basic("some.developer", "secret")}}}
    )

    run = laptop.get(_Harbor())

    assert run.code == 0


def test_with_docker_config_set_the_home_directory_is_not_searched(
    laptop: _Laptop, tmp_path: Path
) -> None:
    laptop.docker_login()
    (tmp_path / "elsewhere").mkdir()
    laptop.environ["DOCKER_CONFIG"] = str(tmp_path / "elsewhere")

    run = laptop.get(_Harbor())

    assert run.code == 1
    assert "no login" in run.stderr


_KEPT = {
    "salt": "0" * 32,
    "login": "",
    "token": "",
    "fetched_at": 0.0,
    "good_until": 0.0,
    "refused_login": "",
    "refused_at": 0.0,
    "refused_why": "",
}


@pytest.mark.parametrize(
    "kept",
    [
        pytest.param('{"token": "half a fi', id="cut off"),
        pytest.param("[]", id="no object"),
        pytest.param(json.dumps(_KEPT | {"salt": "z" * 32}), id="a salt that is no hex"),
        pytest.param(json.dumps(_KEPT | {"good_until": float("inf")}), id="good for ever"),
        pytest.param(json.dumps(_KEPT | {"fetched_at": "x"}), id="a time that is none"),
        pytest.param(json.dumps(_KEPT | {"token": 7}), id="a token that is none"),
        pytest.param(json.dumps({"token": _token()}), id="of an earlier version"),
    ],
)
def test_a_state_file_that_is_not_as_the_helper_wrote_it_is_started_over(
    laptop: _Laptop, kept: str
) -> None:
    laptop.docker_login()
    laptop.state.parent.mkdir(parents=True)
    laptop.state.write_text(kept)
    harbor = _Harbor(fresh=True)

    run = laptop.get(harbor)

    assert run.code == 0
    assert len(harbor.requests) == 1


def test_without_a_place_to_keep_the_token_it_says_so(laptop: _Laptop) -> None:
    laptop.environ.clear()

    run = laptop.get(_Harbor())

    assert run.code == 1
    assert "HOME" in run.stderr


def test_the_token_is_kept_in_the_runtime_directory_if_there_is_one(
    laptop: _Laptop, tmp_path: Path
) -> None:
    laptop.docker_login()
    (tmp_path / "run").mkdir()
    laptop.environ["XDG_RUNTIME_DIR"] = str(tmp_path / "run")

    laptop.get(_Harbor())

    assert (tmp_path / "run/cmk-buildbarn-login/state.json").exists()
    assert not laptop.state.exists()


def test_a_runtime_directory_that_is_gone_leaves_the_token_to_the_home_directory(
    laptop: _Laptop, tmp_path: Path
) -> None:
    laptop.docker_login()
    laptop.environ["XDG_RUNTIME_DIR"] = str(tmp_path / "gone")

    run = laptop.get(_Harbor())

    assert run.code == 0
    assert laptop.state.exists()


def test_a_new_token_file_is_private_to_the_developer(laptop: _Laptop) -> None:
    """A security property. Where the file is, is the helper's own business."""
    laptop.docker_login()

    laptop.get(_Harbor())

    assert laptop.state.stat().st_mode & 0o077 == 0
    assert laptop.state.parent.stat().st_mode & 0o077 == 0


def test_a_token_file_others_could_read_is_made_private_to_the_developer(laptop: _Laptop) -> None:
    laptop.docker_login()
    laptop.state.parent.mkdir(parents=True, mode=0o755)
    laptop.state.touch(mode=0o644)

    laptop.get(_Harbor())

    assert laptop.state.stat().st_mode & 0o077 == 0
    assert laptop.state.parent.stat().st_mode & 0o077 == 0


def test_calls_at_the_same_time_get_one_token_from_harbor(laptop: _Laptop) -> None:
    laptop.docker_login()
    harbor = _Harbor(fresh=True, hold=threading.Event())
    runs: list[_Run] = []

    def call() -> None:
        runs.append(laptop.get(harbor, sleep=lambda seconds: time.sleep(min(seconds, 0.01))))

    calls = [threading.Thread(target=call) for _ in range(3)]
    for thread in calls:
        thread.start()
    # One call asks Harbor and holds the lock, the others wait for it.
    time.sleep(0.3)
    assert harbor.hold
    harbor.hold.set()
    for thread in calls:
        thread.join()

    assert len({run.bearer for run in runs}) == 1


def test_a_lock_that_is_not_let_go_of_is_given_up_on_before_bazel_does(laptop: _Laptop) -> None:
    laptop.docker_login()
    laptop.state.parent.mkdir(parents=True)
    with laptop.state.open("w") as held:
        fcntl.flock(held, fcntl.LOCK_EX)

        run = laptop.get(_Harbor(), budget=0.2, sleep=time.sleep)

    assert run.code == 1
    assert "for too long" in run.stderr


def test_the_password_does_not_follow_a_redirect() -> None:
    paths: list[str] = []

    class _Redirecting(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            paths.append(self.path)
            self.send_response(302 if self.path == "/service/token" else 200)
            self.send_header("Location", "/elsewhere")
            self.send_header("Content-Length", "0")
            self.end_headers()

    with http.server.HTTPServer(("127.0.0.1", 0), _Redirecting) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        request = urllib.request.Request(f"http://127.0.0.1:{server.server_port}/service/token")
        request.add_header("Authorization", "Basic c2VjcmV0")
        try:
            with pytest.raises(urllib.error.HTTPError, match="302"):
                open_without_redirects(request, timeout=5)
        finally:
            server.shutdown()

    assert paths == ["/service/token"]


def test_anything_but_get_is_a_usage_error(laptop: _Laptop) -> None:
    run = laptop.get(_Harbor(), argv=["store"])

    assert run.code == 2
    assert "usage" in run.stderr
