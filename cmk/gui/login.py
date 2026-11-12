#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.


import contextlib
import http.client
import json
from collections.abc import Iterator
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import override
from urllib.parse import unquote

import cmk.ccc.version as cmk_version
import cmk.utils.paths
from cmk.ccc.site import omd_site, url_prefix
from cmk.ccc.user import UserId
from cmk.crypto.password import Password
from cmk.gui import userdb
from cmk.gui.auth import is_site_login
from cmk.gui.breadcrumb import Breadcrumb
from cmk.gui.config import Config, get_page_heading
from cmk.gui.exceptions import FinalizeRequest, HTTPRedirect, MKAuthException, MKUserError
from cmk.gui.header import make_header
from cmk.gui.htmllib.generator import HTMLWriter, TSFunctionCall
from cmk.gui.htmllib.html import html
from cmk.gui.http import Request, response
from cmk.gui.i18n import _, localize, ungettext
from cmk.gui.logged_in import (
    LoggedInNobody,
    LoggedInRemoteSite,
    LoggedInSuperUser,
    user,
)
from cmk.gui.pages import Page, PageContext, PageEndpoint, PageRegistry
from cmk.gui.permissions import all_permissions
from cmk.gui.saml2_login import show_saml2_login
from cmk.gui.session import session
from cmk.gui.session_context import UserContext
from cmk.gui.theme.current_theme import theme
from cmk.gui.type_defs import SessionState
from cmk.gui.userdb import (
    CredentialFailure,
    get_saml_connections_for_current_site,
    get_user_attributes,
    load_two_factor_credentials,
)
from cmk.gui.userdb.session import auth_cookie_name
from cmk.gui.utils import roles
from cmk.gui.utils.mobile import is_mobile
from cmk.gui.utils.roles import UserPermissions
from cmk.gui.utils.security_log_events import AuthenticationFailureEvent, AuthenticationSuccessEvent
from cmk.gui.utils.transaction_manager import transactions
from cmk.gui.utils.user_errors import user_errors
from cmk.licensing.handler import LicenseStateError, RemainingTrialTime
from cmk.licensing.registry import get_remaining_trial_time_rounded
from cmk.shared_typing.login_response import (
    LoginResponse,
    TwoFactorAuth,
)
from cmk.shared_typing.login_response import LoginStatus as LoginResponseStatus
from cmk.utils.security_event import log_security_event
from cmk.web.utils.html import HTML
from cmk.web.utils.urls import is_allowed_url, makeuri, requested_file_name, urlencode


def register(page_registry: PageRegistry) -> None:
    page_registry.register(PageEndpoint("login", LoginPage()))
    page_registry.register(PageEndpoint("logout", LogoutPage()))


@contextlib.contextmanager
def authenticate(user_permissions: UserPermissions) -> Iterator[bool]:
    """Perform the user authentication

    This is called by index.py to ensure user
    authentication and initialization of the user related data structures.

    Initialize the user session with the mod_python provided request object.
    The user may have configured (basic) authentication by the web server. In
    case a user is provided, we trust that user and assume it as authenticated.

    Otherwise, we check / ask for the cookie authentication or eventually the
    automation secret authentication."""
    if isinstance(session.user, LoggedInNobody):
        yield False
    elif isinstance(session.user, LoggedInSuperUser | LoggedInRemoteSite):
        # This is used with the internaltoken auth
        # Let's hope we do not need the transactions for this user...
        yield True
    else:
        assert session.session_info.auth_type
        with TransactionIdContext(session.user.ident, user_permissions):
            yield True


@contextlib.contextmanager
def TransactionIdContext(user_id: UserId, user_permissions: UserPermissions) -> Iterator[None]:
    """Managing context of authenticated user session with cleanup before logout."""
    with UserContext(user_id, user_permissions):
        try:
            yield
        finally:
            transactions.unignore()
            transactions.store_new()


def del_auth_cookie(request: Request) -> None:
    cookie_name = auth_cookie_name()
    if not request.has_cookie(cookie_name):
        return

    response.unset_http_cookie(cookie_name)


# TODO: Needs to be cleaned up. When using HTTP header auth or web server auth it is not
# ensured that a user exists after letting the user in. This is a problem for the following
# code! We need to define a point where the following code can rely on an existing user
# object. userdb.check_credentials() is doing some similar stuff
# - It also calls userdb.is_customer_user_allowed_to_login()
# - It calls userdb.create_non_existing_user() but we don't

LOGIN_BUTTON_ID = "_login"
RESPONSE_FORMAT_VARNAME = "_response"


class LoginPage(Page):
    def __init__(self) -> None:
        super().__init__()
        self._username_varname = LoginAttempt.USERNAME_VARNAME
        self._password_varname = LoginAttempt.PASSWORD_VARNAME

    @override
    def page(self, ctx: PageContext) -> None:
        # Initialize the cmk.gui.i18n for the login dialog. This might be
        # overridden later after user login
        localize(
            ctx.request.var("lang", ctx.config.default_language),
            ctx.config.user_localizations,
        )

        if ctx.request.var(RESPONSE_FORMAT_VARNAME) == "json" and ctx.request.var(LOGIN_BUTTON_ID):
            self._answer_in_json(ctx.request, ctx.config)
            return

        self._do_login(ctx.request, ctx.config)

        if ctx.request.has_var("_plain_error"):
            raise MKAuthException(_("Invalid login credentials."))

        self._render(ctx)

    def _render(self, ctx: PageContext) -> None:
        self._show_login_page(ctx.request, ctx.config)

    def offers_password_login(self) -> bool:
        return True

    def _answer_in_json(self, request: Request, config: Config) -> None:
        response.set_content_type("application/json")
        login_response = LoginAttempt(request, config).run().to_response()
        response.set_data(
            json.dumps(
                {key: value for key, value in asdict(login_response).items() if value is not None}
            )
        )

    def _do_login(self, request: Request, config: Config) -> None:
        if not request.var(LOGIN_BUTTON_ID):
            return
        match LoginAttempt(request, config).run():
            case LoginRejected(error=error):
                user_errors.add(error)
            case LoginRedirect(url=url):
                raise HTTPRedirect(url)

    def _show_login_page(self, request: Request, config: Config) -> None:
        html.render_headfoot = False
        html.add_body_css_class("login")
        make_header(
            html,
            title=get_page_heading(config, omd_site()),
            breadcrumb=Breadcrumb(),
            show_main_navigation=False,
            debug=config.debug,
            lang=user.language,
            inject_js_profiling_code=config.inject_js_profiling_code,
            load_frontend_vue=config.load_frontend_vue,
            custom_style_sheet=config.custom_style_sheet,
            screenshotmode=config.screenshotmode,
            inline_help_as_text=user.inline_help_as_text,
            hide_suggestions=not user.get_tree_state("suggestions", "all", True),
            user_role_ids=user.role_ids,
        )

        default_origtarget = (
            "index.py"
            if requested_file_name(request) in ["login", "logout"]
            else makeuri(request, [])
        )
        origtarget = request.get_url_input("_origtarget", default_origtarget)

        # When someone calls the login page directly and is already authed redirect to main page
        if requested_file_name(request) == "login" and session.user.id:
            raise HTTPRedirect(origtarget)

        html.open_div(id_="login")

        html.open_div(id_="login_window")

        html.open_a(href="https://checkmk.com", class_="login_window_logo_link")
        html.img(
            src=theme.detect_icon_path(
                icon_name="login_logo" if theme.has_custom_logo("login_logo") else "checkmk_logo",
                prefix="",
            ),
            id_="logo",
        )
        html.close_a()

        with contextlib.suppress(LicenseStateError):
            _show_remaining_trial_time(get_remaining_trial_time_rounded(cmk.utils.paths.omd_root))

        with html.form_context(
            "login",
            method="POST",
            add_transid=False,
            action="login.py",
            ts_function=TSFunctionCall(
                function_name="shimmer_button_on_submit", arguments={"button_id": LOGIN_BUTTON_ID}
            ),
        ):
            html.hidden_field(LOGIN_BUTTON_ID, "1")
            html.hidden_field("_origtarget", origtarget)

            saml2_user_error: str | None = None
            if saml_connections := list(get_saml_connections_for_current_site().values()):
                saml2_user_error = show_saml2_login(saml_connections, saml2_user_error, origtarget)

            html.open_table()
            html.open_tr()
            html.td(
                html.render_label(
                    "%s:" % _("Username"),
                    id_="label_user",
                    class_=["legend"],
                    for_=self._username_varname,
                ),
                class_="login_label",
            )
            html.open_td(class_="login_input")
            html.text_input(
                varname=self._username_varname, id_="input_user", autocomplete="username"
            )
            html.close_td()
            html.close_tr()
            html.open_tr()
            html.td(
                html.render_label(
                    "%s:" % _("Password"),
                    id_="label_pass",
                    class_=["legend"],
                    for_=self._password_varname,
                ),
                class_="login_label",
            )
            html.open_td(class_="login_input")
            html.password_input(
                self._password_varname, id_="input_pass", size=None, autocomplete="current-password"
            )
            html.close_td()
            html.close_tr()
            html.close_table()

            html.open_div(id_="button_text")
            html.button(LOGIN_BUTTON_ID, _("Login"), cssclass=None if saml_connections else "hot")
            html.close_div()

            if user_errors and not saml2_user_error:
                html.open_div(id_="login_error")
                html.show_user_errors()
                html.close_div()

        html.close_div()

        html.open_div(id_="foot")

        if config.login_screen.get("login_message"):
            html.open_div(id_="login_message")
            html.show_message(config.login_screen["login_message"])
            html.close_div()

        footer: list[HTML] = []
        for title, url, target in config.login_screen.get("footer_links", []):
            footer.append(HTMLWriter.render_a(title, href=url, target=target))

        if "hide_version" not in config.login_screen:
            footer.append(HTML.with_escaping("Version: %s" % cmk_version.__version__))

        footer.append(
            HTML.without_escaping("&copy; ")
            + HTMLWriter.render_a("Checkmk GmbH", href="https://checkmk.com", target="_blank")
        )

        html.write_html(HTML.without_escaping(" - ").join(footer))

        html.close_div()

        html.set_focus_by_id("input_user")
        html.hidden_fields()
        html.close_div()

        html.footer()


@dataclass(frozen=True)
class LoginRedirect:
    status: SessionState
    url: str
    user_id: UserId | None = None

    def to_response(self) -> LoginResponse:
        return LoginResponse(
            status=LoginResponseStatus(self.status),
            redirect_url=self.url,
            two_factor=self._two_factor_methods(),
        )

    def _two_factor_methods(self) -> TwoFactorAuth | None:
        if self.status != "second_factor_auth_needed" or self.user_id is None:
            return None
        credentials = load_two_factor_credentials(self.user_id)
        return TwoFactorAuth(
            totp_credentials=bool(credentials["totp_credentials"]),
            webauthn_credentials=bool(credentials["webauthn_credentials"]),
            backup_codes=bool(credentials["backup_codes"]),
        )


@dataclass(frozen=True)
class LoginRejected:
    error: MKUserError

    def to_response(self) -> LoginResponse:
        return LoginResponse(
            status=LoginResponseStatus("rejected"),
            message=str(self.error.message),
        )


type LoginOutcome = LoginRedirect | LoginRejected


class LoginAttempt:
    USERNAME_VARNAME = "_username"
    PASSWORD_VARNAME = "_password"

    def __init__(self, request: Request, config: Config) -> None:
        self._request = request
        self._config = config
        self._username: UserId | None = None
        self._failure: CredentialFailure | None = None

    def run(self) -> LoginOutcome:
        try:
            return self._login()
        except MKUserError as e:
            log_security_event(
                AuthenticationFailureEvent(
                    user_error=e.message,
                    auth_method="login_form",
                    username=self._username,
                    remote_ip=self._request.remote_ip,
                    extra_details={"reason": self._failure.value} if self._failure else None,
                )
            )
            return LoginRejected(e)

    @staticmethod
    def default_error_message() -> str:
        return _("Incorrect username or password. Please try again.")

    def _login(self) -> LoginOutcome:
        request = self._request
        config = self._config
        if not config.user_login and not is_site_login():
            raise MKUserError(None, _("Login is not allowed on this site."))

        # Login via the GET method is allowed only after manually
        # enabling the property "Enable login via GET" in the
        # Global Settings. Please refer to the Werk 14261 for
        # more details.
        if request.request_method != "POST" and not config.enable_login_via_get:
            raise MKUserError(None, _("Method not allowed"))

        username_var = request.get_str_input(self.USERNAME_VARNAME, "")
        if not username_var:
            raise MKUserError(
                self.USERNAME_VARNAME, _("No username entered. Please enter a username.")
            )

        password_var = request.get_str_input(self.PASSWORD_VARNAME, "")
        if not password_var:
            raise MKUserError(
                self.PASSWORD_VARNAME, _("No password entered. Please enter a password.")
            )

        try:
            # astrein: disable=request-input
            username = UserId(username_var.rstrip())
            password = Password(password_var)
        except ValueError:
            # If type validation fails the credentials cannot be valid. Show the generic error.
            raise MKUserError(None, self.default_error_message())
        self._username = username

        default_origtarget = url_prefix() + "check_mk/"
        origtarget = request.get_url_input("_origtarget", default_origtarget)

        # Disallow redirections to:
        #  - logout.py: Happens after login
        #  - side.py: Happens when invalid login is detected during sidebar refresh
        if "logout.py" in origtarget or "side.py" in origtarget:
            origtarget = default_origtarget

        result = userdb.check_credentials(
            username,
            password,
            (user_attributes := get_user_attributes(config.wato_user_attrs)),
            config.user_connections,
            (now := datetime.now()),
            config.default_user_profile,
            time_based_lock_out_enabled=config.time_based_lock_out_enabled,
            pprint_value=config.wato_pprint_config,
            debug=config.debug,
        )

        if isinstance(result, CredentialFailure):
            self._failure = result
            if userdb.on_failed_login(
                username,
                user_attributes,
                config.user_connections,
                now=now,
                lock_on_logon_failures=config.lock_on_logon_failures,
                time_based_lock_out_enabled=config.time_based_lock_out_enabled,
                log_logon_failures=config.log_logon_failures,
                pprint_value=config.wato_pprint_config,
            ):
                raise MKUserError(self.PASSWORD_VARNAME, _("User is timed out"))
            raise MKUserError(self.PASSWORD_VARNAME, self.default_error_message())

        # use the username provided by the successful login function, this function
        # might have transformed the username provided by the user. e.g. switched
        # from mixed case to lower case.
        username = result
        self._username = username

        if roles.is_automation_user(username):
            raise MKUserError(None, _("Automation user rejected"))

        session_state = session.login(
            username,
            UserPermissions.from_config(config, all_permissions()),
            request.is_secure,
        )

        # This must happen before the enforced password change is
        # checked in order to have the redirects correct...
        if session_state == "second_factor_auth_needed":
            return LoginRedirect(
                "second_factor_auth_needed",
                "user_login_two_factor.py?_origtarget=%s" % urlencode(makeuri(request, [])),
                user_id=username,
            )

        # Having this before password updating to prevent redirect access issues
        if session_state == "second_factor_setup_needed":
            session.session_info.two_factor_required = True
            return LoginRedirect(
                "second_factor_setup_needed",
                "user_two_factor_enforce.py?_origtarget=%s" % urlencode(makeuri(request, [])),
            )

        log_security_event(
            AuthenticationSuccessEvent(
                auth_method="login_form", username=username, remote_ip=request.remote_ip
            )
        )

        # userdb.need_to_change_pw returns either None or the reason description why the
        # password needs to be changed
        if session_state == "password_change_needed":
            return LoginRedirect(
                "password_change_needed", f"user_change_pw.py?_origtarget={urlencode(origtarget)}"
            )

        # If user pasted e.g. a view to a link in mobile mode, redirect
        # to the correct page
        if is_mobile(request, response) and "start_url" in origtarget:
            url = unquote(origtarget.split("start_url=")[1])
            if not is_allowed_url(url):
                url = default_origtarget
            return LoginRedirect("logged_in", url)

        return LoginRedirect("logged_in", origtarget)


def _show_remaining_trial_time(remaining_trial_time: RemainingTrialTime) -> None:
    # remaining_trial_time has already been adjusted for display purposes
    # so that 29d 23h turns into 30d
    # and 0d 0h 30m turns into 1h
    # Note: Once the actual remaining trial time <= 0 seconds,
    #       this code is not reached anymore (license switch from trial to free)
    remaining_days: int = remaining_trial_time.days
    remaining_hours: int = remaining_trial_time.hours
    remaining_percentage: float = max(min(100, remaining_trial_time.perc), 0)

    html.open_div(class_="trial_expiration_info" + (" warning" if remaining_days < 8 else ""))
    html.span(
        (
            _("%(remaining_days)d days") % {"remaining_days": remaining_days}
            if remaining_days > 1
            else "%d " % remaining_hours + ungettext("hour", "hours", remaining_hours)
        ),
        class_="remaining_time",
    )

    html.span(_(" left in your free trial"))

    html.open_div(class_="time_bar")
    html.div(
        "",
        class_="passed",
        style="width: %d%%;" % (100 - remaining_percentage),
    )
    html.div(
        "",
        class_="remaining",
        style="width: %d%%;" % remaining_percentage,
    )
    html.close_div()

    html.close_div()


class LogoutPage(Page):
    @override
    def page(self, ctx: PageContext) -> None:
        assert user.id is not None

        session.logout()

        if session.session_info.auth_type == "cookie":
            raise HTTPRedirect(url_prefix() + "check_mk/login.py")

        # Implement HTTP logout with cookie hack
        if not ctx.request.has_cookie("logout"):
            response.headers["WWW-Authenticate"] = (
                'Basic realm="OMD Monitoring Site %s"' % omd_site()
            )
            response.set_http_cookie("logout", "1", secure=ctx.request.is_secure)
            raise FinalizeRequest(http.client.UNAUTHORIZED)

        response.delete_cookie("logout")
        raise HTTPRedirect(url_prefix() + "check_mk/")
