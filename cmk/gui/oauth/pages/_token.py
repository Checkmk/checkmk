#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import base64
import hashlib
import hmac
import http.client as http_client
import re
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta, UTC
from typing import Literal, override

from cmk.ccc.resulttype import Error, OK
from cmk.ccc.user import UserId
from cmk.gui.http import request, response
from cmk.gui.log import logger
from cmk.gui.oauth.pages._models import OAuthTokenErrorResponse, OAuthTokenResponse
from cmk.gui.oauth.store._auth_code_store import AuthCodeStore
from cmk.gui.oauth.token.active_token import load_serial, user_can_authenticate
from cmk.gui.oauth.token.token_store import get_token_store, UnknownClient
from cmk.gui.pages import Page, PageContext, PageResult
from cmk.gui.scopes import format_scopes, parse_scopes
from cmk.gui.utils.security_log_events import OAuthRefreshTokenReuseEvent, OAuthTokenFailureEvent
from cmk.utils.log.security_event import log_security_event

_FORM_CONTENT_TYPE = "application/x-www-form-urlencoded"

# The parameters this endpoint interprets. RFC 6749 section 3.2 forbids
# repeating request parameters, but it also requires unrecognized ones to be
# ignored, so the duplicate check deliberately covers only this set. Extend
# it before reading further parameters. Rejecting a repeated resource also
# rejects RFC 8707's multi-resource requests on purpose: a code binds
# exactly one resource here.
_KNOWN_PARAMS = (
    "grant_type",
    "code",
    "client_id",
    "code_verifier",
    "redirect_uri",
    "resource",
    "refresh_token",
)

# RFC 7636 section 4.1: 43 to 128 characters from the unreserved set.
_CODE_VERIFIER_RE = re.compile(r"[A-Za-z0-9\-._~]{43,128}")

_TokenError = Literal["invalid_request", "unsupported_grant_type", "invalid_grant"]


def _error(error: _TokenError) -> None:
    """RFC 6749 section 5.2 error response: HTTP 400 with a JSON body."""
    response.status_code = http_client.BAD_REQUEST
    response.set_content_type("application/json")
    response.set_data(OAuthTokenErrorResponse(error=error).model_dump_json())


def _matches_challenge(code_verifier: str, code_challenge: str) -> bool:
    """RFC 7636 section 4.6: base64url(SHA256(ascii(code_verifier))), unpadded.

    Compared in bytes mode: the stored challenge is taken as the client sent
    it to the authorize endpoint, and str-mode compare_digest would raise on
    non-ASCII input instead of just not matching.
    """
    computed = base64.urlsafe_b64encode(
        hashlib.sha256(code_verifier.encode("ascii")).digest()
    ).rstrip(b"=")
    return hmac.compare_digest(computed, code_challenge.encode())


class OAuthTokenPage(Page):
    """RFC 6749 section 3.2 token endpoint for this site.

    Accessed unauthenticated, referenced via the "token_endpoint" field of the
    RFC 8414 authorization server metadata document. Returns 404 while no
    OAuth-consuming feature is enabled for the site (the enabled predicate is
    injected at registration).

    The request shape is validated (POST, form encoding, grant_type, required
    parameters, code_verifier syntax), authorization codes are redeemed
    single-use against the store the authorize endpoint fills, and every
    binding of the redeemed record is enforced: the PKCE S256 challenge, the
    client_id (which must still be registered), and redirect_uri/resource if
    sent. A scope parameter on the token request is ignored; the token's user
    and scope come only from the record, so the scope is the one the user
    approved rather than one the client picks at redemption. It is echoed back
    in the response body, so a client that asked for more than it got finds out
    here instead of on its first rejected write.
    Rejections follow the RFC 6749 section 5.2 error format. The returned
    access and refresh tokens are real, store-backed tokens of a new grant for
    the record's user (see cmk.gui.oauth.token.token_store).

    The refresh_token grant (RFC 6749 section 6) rotates the presented refresh
    token within its grant; presenting an already rotated one revokes the
    grant.
    """

    def __init__(self, enabled: Callable[[], bool]) -> None:
        self._enabled = enabled

    @override
    def page(self, ctx: PageContext) -> PageResult:
        if not self._enabled():
            response.status_code = http_client.NOT_FOUND
            return None

        # RFC 6749 section 5.1/5.2: token endpoint responses carry tokens or
        # error details and MUST NOT be cached. Set up front to cover every
        # exit path below.
        response.headers["Cache-Control"] = "no-store"

        if request.request_method != "POST":
            response.status_code = http_client.METHOD_NOT_ALLOWED
            return None

        if request.mimetype != _FORM_CONTENT_TYPE:
            _error("invalid_request")
            return None

        # Token request parameters travel in the entity-body only (RFC 6749
        # section 4.1.3): request.form, never request.var, which would also
        # accept the query string and thereby leak the code and code_verifier
        # secrets into access logs. An empty value counts as absent
        # (section 3.2).
        form = request.form
        if any(len(form.getlist(name)) > 1 for name in _KNOWN_PARAMS):
            _error("invalid_request")
            return None

        grant_type = form.get("grant_type")
        if not grant_type:
            _error("invalid_request")
            return None
        match grant_type:
            case "authorization_code":
                _redeem_authorization_code(
                    form.get("code"),
                    form.get("client_id"),
                    form.get("code_verifier"),
                    form.get("redirect_uri"),
                    form.get("resource"),
                    ctx.config.oauth_sessions,
                )
            case "refresh_token":
                _refresh(
                    form.get("refresh_token"), form.get("client_id"), ctx.config.oauth_sessions
                )
            case _:
                _error("unsupported_grant_type")
        return None


def _redeem_authorization_code(
    code: str | None,
    client_id: str | None,
    code_verifier: str | None,
    redirect_uri: str | None,
    resource: str | None,
    sessions: Mapping[str, int],
) -> None:
    """RFC 6749 section 4.1.3: exchange an authorization code for tokens."""
    # redirect_uri is deliberately not required here: OAuth 2.1
    # (section 10.2) removed it from the token request; it is only
    # enforced against the stored record if the client sends one.
    if not code or not client_id:
        _error("invalid_request")
        return

    # Absent and malformed count the same: the syntax check runs before
    # the code is consumed, so a bad request never burns a code.
    if code_verifier is None or _CODE_VERIFIER_RE.fullmatch(code_verifier) is None:
        _error("invalid_request")
        return

    # The GETDEL behind consume() burns the code on this first touch, so
    # even concurrent redemption attempts yield at most one success.
    try:
        record = AuthCodeStore().consume(code)
    except Exception:
        # Deliberately also catches the GUI request timeout (MKTimeout):
        # the client should get the OAuth-level error response.
        # RFC 6749 section 5.2 defines no server_error code for the token
        # endpoint (unlike the authorize side), so a plain 500. The
        # security event only carries a static reason; the cause goes to
        # the log.
        logger.exception("failed to redeem OAuth authorization code")
        log_security_event(
            OAuthTokenFailureEvent(
                reason="failed to redeem authorization code",
                client_id=client_id,
                remote_ip=request.remote_ip,
            )
        )
        response.status_code = http_client.INTERNAL_SERVER_ERROR
        return
    if record is None:
        _error("invalid_grant")
        return

    if not _matches_challenge(code_verifier, record.code_challenge):
        # The code is already burned at this point, so a wrong verifier
        # costs the presenter the code: each code allows exactly one
        # verification attempt.
        _error("invalid_grant")
        return

    if client_id != record.client_id:
        # RFC 6749 section 4.1.3: the code must have been issued to the
        # client presenting it.
        _error("invalid_grant")
        return

    # redirect_uri and resource are enforced only if sent: OAuth 2.1
    # (section 10.2) removed redirect_uri from the token request but
    # requires servers to keep verifying it for OAuth 2.0 clients that
    # still send it; resource follows the same if-sent rule (RFC 8707).
    if redirect_uri and redirect_uri != record.redirect_uri:
        _error("invalid_grant")
        return
    if resource and resource != record.resource:
        _error("invalid_grant")
        return

    # Tokens of a deleted or locked user are refused anyway, by active_token()
    # and on refresh. This matters for a user deleted and re-created under the
    # same name within the code's lifetime: their grants were revoked with the
    # deletion, and a grant started now would go to the new user.
    if not user_can_authenticate(UserId(record.user_id)):
        _error("invalid_grant")
        return

    # A password change (or lock, ...) since the user approved ends the code
    # too. Otherwise the grant would start under the new serial and survive.
    serial = load_serial(UserId(record.user_id))
    if record.serial != serial:
        _error("invalid_grant")
        return

    # We assume that parse_scopes will be fine here, as we serialized the previously parsed
    # scopes into the AuthCodeStore ourselves. If it still goes wrong it's not a user error.
    granted_scopes = parse_scopes(record.scope)

    now = datetime.now(UTC)
    with get_token_store() as store:
        match store.start_grant(
            UserId(record.user_id),
            serial=serial,
            resource=record.resource,
            scope=granted_scopes,
            client_id=record.client_id,
            expires_at=now + timedelta(seconds=sessions["grant_lifetime"]),
            refresh_token_expires_at=now + timedelta(seconds=sessions["refresh_token_lifetime"]),
            access_token_expires_at=now + timedelta(seconds=sessions["access_token_lifetime"]),
        ):
            case Error(UnknownClient()):
                # The client was deleted after the code was issued. Its grants
                # died with it (grants.client_id is ON DELETE CASCADE), so the
                # code must not become one either.
                _error("invalid_grant")
                return
            case OK(issued):
                response.set_content_type("application/json")
                response.set_data(
                    OAuthTokenResponse(
                        access_token=issued.access,
                        expires_in=issued.expires_in,
                        refresh_token=issued.refresh,
                        scope=format_scopes(granted_scopes),
                    ).model_dump_json()
                )
                return
            case _:
                assert False


def _refresh(refresh_token: str | None, client_id: str | None, sessions: Mapping[str, int]) -> None:
    """RFC 6749 section 6: exchange a refresh token for a new access and refresh token."""
    if not refresh_token or not client_id:
        _error("invalid_request")
        return

    with get_token_store() as store:
        # The binding is checked before rotating, so a request from the wrong
        # client cannot burn the legitimate client's token. Not revoking on a
        # mismatch: client_id is public, so a thief sends the right one; a
        # mismatch points to a misbehaving client, not to a leak.
        presented = store.get_refresh_token(refresh_token)
        if presented is None or presented.grant.client_id != client_id:
            _error("invalid_grant")
            return

        # Stop refreshing for deleted or locked users. Deleting a user also
        # revokes their grants (see cmk.gui.oauth.user_cleanup), so this is
        # for locked users, and for deleted users whose grants survived until
        # someone is re-created under the same name.
        if not user_can_authenticate(presented.grant.user_id):
            store.revoke_grant(presented.grant.grant_id)
            _error("invalid_grant")
            return

        now = datetime.now(UTC)
        issued = store.rotate(
            refresh_token,
            refresh_token_expires_at=now + timedelta(seconds=sessions["refresh_token_lifetime"]),
            access_token_expires_at=now + timedelta(seconds=sessions["access_token_lifetime"]),
        )
        if issued is None:
            # Re-read rather than reuse `presented`: a concurrent rotation
            # since then is reuse, too. Otherwise the token has expired.
            current = store.get_refresh_token(refresh_token)
            if current is not None and current.rotated_at is not None:
                # A rotated token is presented again: either the client or an
                # attacker holds a copy, and we can't tell which, so the whole
                # grant ends.
                store.revoke_grant(current.grant.grant_id)
                log_security_event(
                    OAuthRefreshTokenReuseEvent(
                        user_id=current.grant.user_id,
                        client_id=current.grant.client_id,
                        remote_ip=request.remote_ip,
                    )
                )
            _error("invalid_grant")
            return

    response.set_content_type("application/json")
    response.set_data(
        OAuthTokenResponse(
            access_token=issued.access,
            expires_in=issued.expires_in,
            refresh_token=issued.refresh,
            scope=format_scopes(presented.grant.scope),
        ).model_dump_json()
    )
