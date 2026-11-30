# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""Bazel credential helper: the login for the remote executor of --config=qemu-remote.

The executor (Buildbarn in the CI cluster) lets in who shows a registry token of
our Harbor that grants "pull" on one private project. The helper asks Harbor for
such a token with the login `docker login` stored. Harbor checks the password
against LDAP on every request and signs a token that is valid for half an hour.

Bazel runs it as `buildbarn-login get` (bazel/rc/qemu-remote.rc), writes
{"uri": ...} to stdin and reads {"headers": ..., "expires": ...} from stdout.
It allows ten seconds and gives no terminal, so the helper never asks for
anything: it says what to run instead.

Bazel starts it when it connects, not as a build action, and finds it by name:
it is a tool of bazel_env (//bazel/tools:bazel_env), built there with the
repository's Python.
"""

import base64
import binascii
import fcntl
import hashlib
import json
import math
import os
import re
import secrets
import stat
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import asdict, dataclass, field
from http import HTTPStatus
from http.client import HTTPMessage
from pathlib import Path
from typing import IO, override, Protocol

REGISTRY = "int-registry.lan.checkmk.net"
# Who may pull from this private Harbor project may use the executor. Harbor
# decides by project: the repository need not exist.
REPOSITORY = "ci-qemu/buildbarn"

# A token must still be good for this long to be handed out again ...
MIN_REMAINING = 600
# ... and Bazel is told to come back this long before it runs out.
EXPIRY_MARGIN = 300
# Harbor's tokens are good for half an hour. One for more than this is not one
# of Harbor's.
MAX_LIFETIME = 24 * 60 * 60
# A login Harbor did not accept is not tried again for this long: every try
# is a failed login in LDAP, and Bazel asks once per service of the executor.
REFUSAL_MEMORY = 300
# Bazel fails the build when a helper takes more than ten seconds
# (--credential_helper_timeout). The helper gives up before that, with a
# message of its own.
BUDGET = 8.0
# More than a token is: an answer beyond this is no token.
MAX_ANSWER = 64 * 1024


class UrlOpen(Protocol):
    """urllib.request.urlopen, as far as it is used here"""

    def __call__(
        self, url: urllib.request.Request, /, *, timeout: float
    ) -> AbstractContextManager[IO[bytes]]: ...


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    @override
    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: HTTPMessage,
        newurl: str,
    ) -> None:
        return None


def open_without_redirects(
    url: urllib.request.Request, /, *, timeout: float
) -> AbstractContextManager[IO[bytes]]:
    """urlopen that takes a redirect as an error.

    The request carries the developer's password, and urllib would send it on to
    wherever a redirect points. Harbor's token service does not redirect.
    """
    response: AbstractContextManager[IO[bytes]] = urllib.request.build_opener(_NoRedirects).open(
        url, timeout=timeout
    )
    return response


class LoginError(Exception):
    """Why there is no token, in words for the developer"""


class _Refused(LoginError):
    """Harbor did not accept the login: asking again with it soon changes nothing"""


def _host(key: str) -> str:
    """The registry of an entry in Docker's config: also stored as a URL by some versions"""
    return key.rsplit("://", maxsplit=1)[-1].split("/", maxsplit=1)[0]


def _entry(section: object) -> object:
    """What a section of Docker's config holds for the registry"""
    if not isinstance(section, dict):
        return None
    return next((value for key, value in section.items() if _host(str(key)) == REGISTRY), None)


def _docker_login(environ: Mapping[str, str], left: Callable[[], float]) -> tuple[str, str] | None:
    """The login `docker login` stored: in its credential store, or in the config file"""
    # As Docker does: DOCKER_CONFIG in place of ~/.docker, not in addition.
    directory = Path(environ.get("DOCKER_CONFIG") or Path(environ.get("HOME", "/")) / ".docker")
    try:
        config = json.loads((directory / "config.json").read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(config, dict):
        return None

    store = _entry(config.get("credHelpers")) or config.get("credsStore")
    if isinstance(store, str) and store:
        # As Docker does: with a store, a password left in the file is not used.
        return _login_from_store(store, environ, left)
    entry = _entry(config.get("auths"))
    auth = entry.get("auth") if isinstance(entry, dict) else None
    if not isinstance(auth, str):
        return None
    try:
        user, _, password = base64.b64decode(auth).decode().partition(":")
    except (binascii.Error, UnicodeDecodeError):
        return None
    return (user, password) if user and password else None


def _login_from_store(
    store: str, environ: Mapping[str, str], left: Callable[[], float]
) -> tuple[str, str] | None:
    program = f"docker-credential-{store}"
    # Stores file a login under the name it was given at `docker login`.
    for name in (REGISTRY, f"https://{REGISTRY}"):
        try:
            answer = subprocess.run(
                [program, "get"],
                input=name.encode(),
                capture_output=True,
                timeout=max(0.1, min(3.0, left())),
                check=False,
                env=dict(environ),
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            # Not "no login": a new `docker login` would not help.
            raise LoginError(
                f"Docker's credential store {program} did not answer ({error})"
            ) from error
        output = answer.stdout.decode(errors="replace")
        if answer.returncode != 0:
            # A store without the login fails, too, and says so on either
            # stream. Only what it wrote as an error is shown: its output may
            # hold a password.
            complaint = answer.stderr.decode(errors="replace").strip()
            if "not found" in output + complaint or not complaint:
                continue
            raise LoginError(
                f"Docker's credential store {program} failed: {complaint.splitlines()[0]}"
            )
        try:
            entry = json.loads(output)
        except (ValueError, RecursionError):
            continue
        if isinstance(entry, dict) and entry.get("Username") and entry.get("Secret"):
            return str(entry["Username"]), str(entry["Secret"])
    return None


def _claims(token: str) -> Mapping[str, object]:
    try:
        payload = token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except (IndexError, ValueError, RecursionError):
        return {}
    return claims if isinstance(claims, dict) else {}


def _number(value: object) -> float | None:
    """A time or a span of time, as far as it is one that can be reckoned with"""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value) if math.isfinite(value) and abs(value) < 1e11 else None


def _lifetime(claims: Mapping[str, object]) -> float | None:
    """How long Harbor made the token good for, by Harbor's own clock"""
    issued, expires = _number(claims.get("iat")), _number(claims.get("exp"))
    return None if issued is None or expires is None else expires - issued


def _grants_pull(claims: Mapping[str, object]) -> bool:
    access = claims.get("access")
    return isinstance(access, list) and any(
        isinstance(entry, dict)
        and entry.get("type") == "repository"
        and entry.get("name") == REPOSITORY
        and isinstance(actions := entry.get("actions"), list)
        and "pull" in actions
        for entry in access
    )


def _answer(request: urllib.request.Request, urlopen: UrlOpen, left: Callable[[], float]) -> bytes:
    """Harbor's answer, or the error of asking, within the time that is left.

    urlopen's own timeout is per step of the connection, not for the whole.
    """
    outcome: list[bytes | BaseException] = []

    def ask() -> None:
        try:
            with urlopen(request, timeout=max(0.1, left())) as response:
                outcome.append(response.read(MAX_ANSWER + 1))
        except (urllib.error.URLError, OSError, ValueError) as error:
            outcome.append(error)

    thread = threading.Thread(target=ask, daemon=True)
    thread.start()
    thread.join(max(0.1, left()))
    if not outcome:
        raise LoginError(f"https://{REGISTRY} did not answer in time")
    if isinstance(outcome[0], BaseException):
        raise outcome[0]
    return outcome[0]


def _new_token(login: tuple[str, str], urlopen: UrlOpen, left: Callable[[], float]) -> str:
    query = urllib.parse.urlencode(
        {"service": "harbor-registry", "scope": f"repository:{REPOSITORY}:pull"}
    )
    request = urllib.request.Request(f"https://{REGISTRY}/service/token?{query}")
    basic = base64.b64encode(":".join(login).encode()).decode()
    request.add_header("Authorization", f"Basic {basic}")
    refused = (
        f"{REGISTRY} did not accept the login of {login[0]} (or could not reach LDAP)."
        f" Run: docker login {REGISTRY}"
    )
    try:
        body = _answer(request, urlopen, left)
        answer = json.loads(body) if len(body) <= MAX_ANSWER else None
    except urllib.error.HTTPError as error:
        if error.code in (HTTPStatus.UNAUTHORIZED, HTTPStatus.FORBIDDEN):
            raise _Refused(refused) from error
        raise LoginError(f"no token from https://{REGISTRY}: {error}") from error
    except RecursionError:
        answer = None
    except (urllib.error.URLError, OSError, ValueError) as exception:
        raise LoginError(f"no token from https://{REGISTRY}: {exception}") from exception

    token = answer.get("token") if isinstance(answer, dict) else None
    claims = _claims(token) if isinstance(token, str) and token.count(".") == 2 else {}
    if not isinstance(token, str) or not claims:
        raise LoginError(f"the answer of https://{REGISTRY} is not a token")
    # Today Harbor answers a wrong password with a token as well: one for nobody.
    if not claims.get("sub"):
        raise _Refused(refused)
    user = str(claims["sub"])
    if "+" in user or user.startswith(("robot$", "robot-")):
        raise LoginError(
            f"{user} is a robot account, which the remote executor does not let in."
            f" Log in with your own account: docker login {REGISTRY}"
        )
    if not _grants_pull(claims):
        project = REPOSITORY.split("/", maxsplit=1)[0]
        # Not remembered: the login was good, and access may be given any minute.
        raise LoginError(
            f"{user} may not pull from the Harbor project {project}, which is what"
            " gives access to the remote executor. Ask Team CI."
        )
    return token


@dataclass(frozen=True)
class _State:
    """What is kept between calls. A token and a refusal belong to one login."""

    # For the hash of the login: one that is slow to guess against.
    salt: str = field(default_factory=lambda: secrets.token_hex(16))
    login: str = ""
    token: str = ""
    fetched_at: float = 0.0
    good_until: float = 0.0
    refused_login: str = ""
    refused_at: float = 0.0
    refused_why: str = ""

    @classmethod
    def read(cls, text: str) -> "_State":
        """The state in a file, or a new one if anything in the file is not as written here"""
        try:
            raw = json.loads(text)
        except (ValueError, RecursionError):
            return cls()
        if not isinstance(raw, dict) or set(raw) != set(asdict(cls())):
            return cls()
        texts = [raw[name] for name in ("salt", "login", "token", "refused_login", "refused_why")]
        times = [_number(raw[name]) for name in ("fetched_at", "good_until", "refused_at")]
        if (
            not all(isinstance(value, str) for value in texts)
            or any(value is None for value in times)
            or not re.fullmatch("[0-9a-f]{32}", texts[0])
        ):
            return cls()
        return cls(
            salt=str(texts[0]),
            login=str(texts[1]),
            token=str(texts[2]),
            refused_login=str(texts[3]),
            refused_why=str(texts[4]),
            fetched_at=times[0] or 0.0,
            good_until=times[1] or 0.0,
            refused_at=times[2] or 0.0,
        )

    def hashed(self, login: tuple[str, str]) -> str:
        return hashlib.scrypt(
            "\0".join(login).encode(), salt=bytes.fromhex(self.salt), n=2**14, r=8, p=1
        ).hex()


def _state_directory(environ: Mapping[str, str]) -> Path:
    # XDG_RUNTIME_DIR often outlives its directory (tmux, su): then the home.
    if runtime := environ.get("XDG_RUNTIME_DIR"):
        try:
            status = os.stat(runtime)
        except OSError:
            status = None
        if status and stat.S_ISDIR(status.st_mode) and status.st_uid == os.getuid():
            return Path(runtime) / "cmk-buildbarn-login"
    if home := environ.get("HOME"):
        return Path(home) / ".cache/cmk-buildbarn-login"
    raise LoginError("neither XDG_RUNTIME_DIR nor HOME is usable: nowhere to keep the token")


def _token(
    environ: Mapping[str, str],
    urlopen: UrlOpen,
    now: Callable[[], float],
    sleep: Callable[[float], None],
    left: Callable[[], float],
) -> tuple[str, float]:
    """A token that is good for a while yet, and until when.

    Bazel asks once per service of the executor, several at once: the file and
    its lock make that one request to Harbor.

    Until when is counted here, from when the token arrived and for as long
    as Harbor made it good: this machine's clock need not agree with Harbor's.
    """
    directory = _state_directory(environ)
    try:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        # Also when they were there before, with other modes.
        directory.chmod(0o700)
        descriptor = os.open(directory / "state.json", os.O_RDWR | os.O_CREAT, 0o600)
        os.fchmod(descriptor, 0o600)
    except OSError as error:
        raise LoginError(f"cannot keep the token in {directory}: {error}") from error
    with os.fdopen(descriptor, "r+") as file:
        while True:
            try:
                fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError as error:
                if left() <= 0:
                    raise LoginError(
                        f"another buildbarn-login holds {directory} for too long"
                    ) from error
                sleep(0.05)
            except OSError as error:
                raise LoginError(f"cannot lock the token in {directory}: {error}") from error
        state = _State.read(file.read())

        login = _docker_login(environ, left)
        if not login:
            raise LoginError(f"no login for {REGISTRY} found. Run: docker login {REGISTRY}")
        # After a new `docker login` Harbor is asked at once.
        tried = state.hashed(login)

        if (
            state.token
            and state.login == tried
            # Not before it was fetched: then the clock was set back.
            and state.fetched_at <= now() < state.good_until - MIN_REMAINING
        ):
            return state.token, state.good_until
        if (
            state.refused_login == tried
            and state.refused_at <= now() < state.refused_at + REFUSAL_MEMORY
        ):
            raise LoginError(
                f"{state.refused_why} (Harbor is asked again"
                f" {REFUSAL_MEMORY // 60} minutes after a refusal.)"
            )

        try:
            token = _new_token(login, urlopen, left)
            lifetime = _lifetime(_claims(token))
            if lifetime is None or not MIN_REMAINING < lifetime <= MAX_LIFETIME:
                raise LoginError(
                    f"the token of https://{REGISTRY} is good for "
                    + ("an unknown time" if lifetime is None else f"{lifetime:.0f} s")
                    + f", not for between {MIN_REMAINING} and {MAX_LIFETIME} s"
                )
            fetched_at = now()
            state = _State(
                salt=state.salt,
                login=tried,
                token=token,
                fetched_at=fetched_at,
                good_until=fetched_at + lifetime,
            )
        except _Refused as refusal:
            state = _State(
                salt=state.salt, refused_login=tried, refused_at=now(), refused_why=str(refusal)
            )
            raise
        finally:
            file.seek(0)
            file.truncate()
            json.dump(asdict(state), file)

        # The executor allows no leeway on "not before", which is the second
        # Harbor signed the token in: let that second pass, if there is time.
        if left() > 1.5:
            sleep(1)
        return state.token, state.good_until


def main(
    argv: Sequence[str] = tuple(sys.argv[1:]),
    stdin: IO[str] = sys.stdin,
    stdout: IO[str] = sys.stdout,
    stderr: IO[str] = sys.stderr,
    environ: Mapping[str, str] = os.environ,
    urlopen: UrlOpen = open_without_redirects,
    now: Callable[[], float] = time.time,
    sleep: Callable[[float], None] = time.sleep,
    budget: float = BUDGET,
) -> int:
    if list(argv) != ["get"]:
        print("usage: buildbarn-login get  (Bazel's request on stdin)", file=stderr)
        return 2
    stdin.read()  # the URI: every service of the executor takes the same token

    started = time.monotonic()
    try:
        token, good_until = _token(
            environ, urlopen, now, sleep, lambda: budget - (time.monotonic() - started)
        )
    except LoginError as error:
        print(f"Login to the remote executor: {error}", file=stderr)
        return 1

    expires = time.gmtime(good_until - EXPIRY_MARGIN)
    json.dump(
        {
            "headers": {"Authorization": [f"Bearer {token}"]},
            # Without fractions of a second: Bazel rejects them.
            "expires": time.strftime("%Y-%m-%dT%H:%M:%SZ", expires),
        },
        stdout,
    )
    return 0
