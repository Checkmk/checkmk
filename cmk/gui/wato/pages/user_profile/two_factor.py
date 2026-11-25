#!/usr/bin/env python3
# Copyright (C) 2021 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# mypy: disable-error-code="type-arg"

"""The user can change own 2FA related settings on this page"""

import abc
import binascii
import datetime
import http.client as http_client
import json
import time
from base64 import b32decode, b32encode, b64decode
from collections.abc import Sequence
from http import HTTPStatus
from typing import assert_never, Literal, override
from urllib import parse
from uuid import uuid4

import fido2.features
from fido2.server import Fido2Server
from fido2.webauthn import (
    AttestedCredentialData,
    AuthenticationResponse,
    AuthenticatorAssertionResponse,
    AuthenticatorAttachment,
    AuthenticatorAttestationResponse,
    PublicKeyCredentialRpEntity,
    PublicKeyCredentialUserEntity,
    RegistrationResponse,
    UserVerificationRequirement,
)

from cmk.ccc.exceptions import MKGeneralException
from cmk.ccc.jsontype import JsonSerializable
from cmk.ccc.site import omd_site
from cmk.ccc.user import UserId
from cmk.ccc.version import Edition
from cmk.crypto.password import Password
from cmk.crypto.password_hashing import PasswordHash
from cmk.crypto.totp import TOTP
from cmk.gui import forms
from cmk.gui.breadcrumb import Breadcrumb, BreadcrumbItem, make_simple_page_breadcrumb
from cmk.gui.config import Config
from cmk.gui.crash_handler import handle_exception_as_gui_crash_report
from cmk.gui.ctx_stack import g
from cmk.gui.exceptions import HTTPRedirect, MKHTTPException, MKUserError
from cmk.gui.header import make_header
from cmk.gui.htmllib.generator import ClickAction
from cmk.gui.htmllib.html import html
from cmk.gui.http import Request, response
from cmk.gui.i18n import _
from cmk.gui.log import logger
from cmk.gui.logged_in import LoggedInUser, user
from cmk.gui.main_menu import main_menu_registry
from cmk.gui.page_menu import (
    make_simple_form_page_menu,
    make_simple_link,
    PageMenu,
    PageMenuData,
    PageMenuDropdown,
    PageMenuEntry,
    PageMenuTopic,
    PageMenuVue,
)
from cmk.gui.pages import Page, PageContext, PageEndpoint, PageRegistry
from cmk.gui.session import session
from cmk.gui.site_config import has_distributed_setup_remote_sites, is_distributed_setup_remote_site
from cmk.gui.table import Table, table_element
from cmk.gui.type_defs import (
    TotpCredential,
    TwoFactorCredentials,
    WebAuthnActionState,
    WebAuthnCredential,
)
from cmk.gui.user_connection_config_types import UserConnectionConfig
from cmk.gui.userdb import (
    get_user_attributes,
    is_two_factor_backup_code_valid,
    is_two_factor_login_enabled,
    load_two_factor_credentials,
    LoginTimeoutStore,
    make_two_factor_backup_codes,
    on_failed_login,
    user_locked,
    UserAttribute,
    UserSpec,
)
from cmk.gui.userdb.session import (
    active_sessions,
    load_session_infos,
    save_session_infos,
)
from cmk.gui.userdb.store import save_custom_attr, save_two_factor_credentials
from cmk.gui.utils.security_log_events import TwoFactorEvent, TwoFactorEventType, TwoFAFailureEvent
from cmk.gui.utils.transaction_manager import transactions
from cmk.gui.utils.user_errors import user_errors
from cmk.gui.valuespec import Dictionary, FixedValue, TextInput
from cmk.gui.verify_requirements import verify_requirements
from cmk.gui.wato.pages._user_security_message import (
    SecurityNotificationEvent,
    send_security_message,
)
from cmk.gui.watolib.mode import redirect
from cmk.livestatus_client import SiteConfigurations
from cmk.utils.security_event import log_security_event
from cmk.web.utils.confirm_links import make_confirm_delete_link
from cmk.web.utils.doc_references import DocReference
from cmk.web.utils.flashed_messages import flash, get_flashed_messages
from cmk.web.utils.html import HTML
from cmk.web.utils.icons import IconNames, StaticIcon
from cmk.web.utils.urls import makeactionuri, makeuri_contextless

from .page_menu import page_menu_dropdown_user_related

# NOTE: In fido2 >= 2.0.0, this feature has been removed and is enabled per default, see
# https://github.com/Yubico/python-fido2/blob/main/doc/Migration_1-2.adoc#removal-of-featureswebauthn_json_mapping
# TODO: Remove this when we upgraded to fido2 2.0.0.
if _webauthn_json_mapping := getattr(fido2.features, "webauthn_json_mapping", None):
    _webauthn_json_mapping.enabled = True


def make_fido2_server(rp_id: str) -> Fido2Server:
    logger.debug("Using %(rp_id)r as relaying party ID", {"rp_id": rp_id})
    # apparently the browsers allow localhost as a secure domain, but the
    # Fido2Server does not. We do not really care if the rp_id is also the
    # origin sent from the browser. We feel the browser is supposed to check
    # for that. So the verify_origin function should always return True...
    return Fido2Server(
        PublicKeyCredentialRpEntity(name="Checkmk", id=rp_id),
        verify_origin=lambda _o: True,
    )


def _log_event_usermanagement(event: TwoFactorEventType) -> None:
    assert user.id is not None
    log_security_event(
        TwoFactorEvent(
            event=event,
            username=user.id,
        )
    )


def _log_event_auth(remote_ip: str | None, two_factor_method: str) -> None:
    log_security_event(
        TwoFAFailureEvent(
            user_error="Failed two factor authentication",
            two_fa_method=two_factor_method,
            username=user.id,
            remote_ip=remote_ip,
        )
    )


class UserTimedOutError(MKHTTPException):
    """Raised if a user is currently timed out."""


class UserLockedError(MKHTTPException):
    """Raised if a user is locked."""


def _validate_timeout_lockout(
    user_id: UserId,
    user_spec: UserSpec,
    time_based_lock_out_enabled: bool,
    remote_ip: str | None,
    now: datetime.datetime,
) -> None:
    """
    Order here matters to prevent username enumeration. This may change if we choose to remove lockout error on auth request being displayed.
    """
    if time_based_lock_out_enabled and LoginTimeoutStore().timeout_status(user_id, remote_ip, now):
        raise UserTimedOutError
    if user_locked(user_id, user_spec):
        raise UserLockedError


def _handle_failed_auth(
    user_id: UserId,
    user_attributes: Sequence[tuple[str, UserAttribute]],
    lock_on_logon_failures: int | None,
    time_based_lock_out_enabled: bool,
    log_logon_failures: bool,
    user_connections: Sequence[UserConnectionConfig],
    pprint_value: bool,
    now: datetime.datetime,
) -> None:
    on_failed_login(
        user_id,
        user_attributes,
        user_connections,
        now=now,
        lock_on_logon_failures=lock_on_logon_failures,
        time_based_lock_out_enabled=time_based_lock_out_enabled,
        log_logon_failures=log_logon_failures,
        pprint_value=pprint_value,
    )


def _handle_success_auth(user_id: UserId) -> None:
    session.check_and_update_session_state()
    save_custom_attr(user_id, "num_failed_logins", 0)


def _sync_valid_session_2fa_checking() -> None:
    # If 2fa is already enabled then no need force other sessions into a
    # require 2fa state.
    if is_two_factor_login_enabled(session.user.ident):
        return

    all_user_sessions_infos = active_sessions(
        load_session_infos(session.user.ident, lock=True), datetime.datetime.now()
    )

    updated_infos = {}
    for id, session_info in all_user_sessions_infos.items():  # noqa: A001
        if session_info.session_state == "logged_in" and id != session.session_info.session_id:
            session_info.session_state = "second_factor_auth_needed"
        updated_infos[id] = session_info

    save_session_infos(session.user.ident, updated_infos)


def _sec_notification_event_from_2fa_event(
    event: TwoFactorEventType,
) -> SecurityNotificationEvent:
    match event:
        case TwoFactorEventType.totp_add:
            return SecurityNotificationEvent.totp_added
        case TwoFactorEventType.totp_remove:
            return SecurityNotificationEvent.totp_removed
        case TwoFactorEventType.webauthn_add_:
            return SecurityNotificationEvent.webauthn_added
        case TwoFactorEventType.webauthn_remove:
            return SecurityNotificationEvent.webauthn_removed
        case TwoFactorEventType.backup_add:
            return SecurityNotificationEvent.backup_reset
        case TwoFactorEventType.backup_remove:
            return SecurityNotificationEvent.backup_revoked
        case TwoFactorEventType.backup_used:
            return SecurityNotificationEvent.backup_used
        case _:
            assert_never()


def _handle_revoke_all_backup_codes(
    request: Request,
    user: LoggedInUser,
    credentials: TwoFactorCredentials,
    site_configs: SiteConfigurations,
) -> None:
    credentials["backup_codes"] = []
    flash(_("All backup codes have been deleted"))
    _save_credentials_all_sites(
        request,
        user,
        "user_two_factor_overview.py",
        credentials,
        TwoFactorEventType.backup_remove,
        site_configs,
    )


def _save_credentials_all_sites(
    request: Request,
    user: LoggedInUser,
    origtarget: str,
    credentials: TwoFactorCredentials,
    log_event: TwoFactorEventType | Literal["alias_changed"],
    site_configs: SiteConfigurations,
) -> None:
    if (user_id := user.id) is None:
        return

    save_two_factor_credentials(user_id, credentials)
    if log_event != "alias_changed":
        _log_event_usermanagement(log_event)
        send_security_message(user_id, _sec_notification_event_from_2fa_event(log_event))
    if has_distributed_setup_remote_sites(site_configs):
        raise redirect(
            makeuri_contextless(
                request, [("back", origtarget)], filename="user_profile_replicate.py"
            )
        )


overview_page_name: str = "user_two_factor_overview"


def register(edition: Edition, page_registry: PageRegistry) -> None:
    page_registry.register(PageEndpoint(overview_page_name, UserTwoFactorOverview(edition)))
    page_registry.register(PageEndpoint("user_two_factor_enforce", UserTwoFactorEnforce(edition)))
    page_registry.register(PageEndpoint("user_two_factor_edit_credential", EditCredentialAlias()))
    page_registry.register(
        PageEndpoint("user_webauthn_register_begin", UserWebAuthnRegisterBegin())
    )
    page_registry.register(
        PageEndpoint("user_webauthn_register_complete", UserWebAuthnRegisterComplete())
    )
    page_registry.register(PageEndpoint("user_login_two_factor", UserLoginTwoFactor()))
    page_registry.register(PageEndpoint("user_webauthn_login_begin", UserWebAuthnLoginBegin()))
    page_registry.register(
        PageEndpoint("user_webauthn_login_complete", UserWebAuthnLoginComplete())
    )
    page_registry.register(PageEndpoint("user_totp_register", RegisterTotpSecret()))


class UserTwoFactorOverview(Page):
    def __init__(self, edition: Edition) -> None:
        self._edition = edition

    def _page_title(self) -> str:
        return _("Two-factor authentication")

    def _action(self, request: Request, config: Config) -> None:
        assert user.id is not None
        credentials = load_two_factor_credentials(user.id)

        if credential_id := request.get_ascii_input("_delete_credential"):
            if credential_id in credentials["webauthn_credentials"]:
                del credentials["webauthn_credentials"][credential_id]
                flash(_("Selected credential has been deleted"))
                _save_credentials_all_sites(
                    request,
                    user,
                    "user_two_factor_overview.py",
                    credentials,
                    TwoFactorEventType.webauthn_remove,
                    config.sites,
                )
            elif credential_id in credentials["totp_credentials"]:
                del credentials["totp_credentials"][credential_id]
                flash(_("Selected credential has been deleted"))
                _save_credentials_all_sites(
                    request,
                    user,
                    "user_two_factor_overview.py",
                    credentials,
                    TwoFactorEventType.totp_remove,
                    config.sites,
                )
            else:
                return
            if not is_two_factor_login_enabled(user.id) and credentials["backup_codes"]:
                _handle_revoke_all_backup_codes(request, user, credentials, config.sites)

        if request.has_var("_delete_codes"):
            _handle_revoke_all_backup_codes(request, user, credentials, config.sites)

        if request.has_var("_backup_codes"):
            codes = make_two_factor_backup_codes()
            credentials["backup_codes"] = [pwhashed for _password, pwhashed in codes]
            flash(self.flash_new_backup_codes(codes))
            _save_credentials_all_sites(
                request,
                user,
                "user_two_factor_overview.py",
                credentials,
                TwoFactorEventType.backup_add,
                config.sites,
            )

    def flash_new_backup_codes(self, codes: list[tuple[Password, PasswordHash]]) -> HTML:
        backup_codes = "\n".join(pw.raw for pw, _hash in codes)
        success_message = _("Codes copied")
        header_msg = html.render_h3(html.render_b("Successfully generated 10 backup codes"))
        message1 = html.render_p(
            _(
                "Each code may be used only once. Store these backup codes in a safe place. "
                "If you lose access to your authentication device and backup codes, you'll have to "
                "contact your Checkmk admin to recover your account."
            )
        )
        codesdiv = html.render_div(
            HTML.empty().join(
                [html.render_div(code.raw, class_="codelistelement") for code, _v in codes]
            ),
            class_="codelist",
        )
        message2 = html.render_p(_("These codes are only displayed now."))
        copy_button = html.render_input(
            "copy codes",
            type_="button",
            value=_("Copy codes to clipboard"),
            class_=["button buttonlink"],
            **ClickAction(
                action="copy_to_clipboard",
                arguments={"text": backup_codes, "success_msg": success_message},
            ).data_attributes(),
        )
        return HTML.empty().join([header_msg, message1, codesdiv, message2, copy_button])

    def _page_menu(
        self, request: Request, sites: SiteConfigurations, breadcrumb: Breadcrumb
    ) -> PageMenu:
        assert user.id is not None
        credentials = load_two_factor_credentials(user.id)
        registered_credentials = list(credentials["webauthn_credentials"].keys()) + list(
            credentials["totp_credentials"].keys()
        )
        # Take possible page actions into account before they are executed
        backup_codes_given = (
            bool(credentials["backup_codes"])
            or request.has_var("_backup_codes")
            and not request.has_var("_delete_codes")
        )
        enable_backup_codes = any(credentials.values()) and (
            [request.get_ascii_input("_delete_credential")] != registered_credentials
        )

        if backup_codes_given:
            backup_codes_item = make_simple_link(
                make_confirm_delete_link(
                    i18n=_,
                    url=makeactionuri(request, transactions.get(), [("_backup_codes", "SET")]),
                    title=_("Regenerate backup codes"),
                    confirm_button=_("Regenerate codes"),
                    message="Generating backup codes automatically invalidates existing codes",
                ),
            )
        else:
            backup_codes_item = make_simple_link(
                makeactionuri(request, transactions.get(), [("_backup_codes", "SET")]),
            )

        page_menu: PageMenu = PageMenu(
            dropdowns=[
                PageMenuDropdown(
                    name="actions",
                    title=_("Actions"),
                    topics=[
                        PageMenuTopic(
                            title=_("Actions"),
                            entries=[
                                PageMenuEntry(
                                    title=_("Register authenticator app"),
                                    icon_name=StaticIcon(IconNames.twofa),
                                    item=make_simple_link("user_totp_register.py"),
                                    is_shortcut=True,
                                    is_suggested=True,
                                    description=_(
                                        "Make use of an authenicator app to generate time-based one-time validation codes."
                                    ),
                                ),
                                PageMenuEntry(
                                    title=_("Register security token"),
                                    icon_name=StaticIcon(IconNames.twofa),
                                    item=PageMenuVue(
                                        component_name="cmk-webauthn-register-button",
                                        data=PageMenuData(),
                                    ),
                                    is_shortcut=True,
                                    is_suggested=True,
                                    description=_(
                                        "Make use of Web Authentication also known as WebAuthn to "
                                        "register cryptographic keys generated by authentication "
                                        "devices such as YubiKey."
                                    ),
                                ),
                                PageMenuEntry(
                                    title=(
                                        _("Regenerate backup codes")
                                        if backup_codes_given
                                        else _("Generate backup codes")
                                    ),
                                    icon_name=StaticIcon(IconNames.twofa_backup_codes),
                                    item=backup_codes_item,
                                    is_enabled=enable_backup_codes,
                                    is_shortcut=True,
                                    is_suggested=True,
                                    disabled_tooltip=_(
                                        "Register an authentication device before generating "
                                        "backup codes."
                                    ),
                                ),
                            ],
                        ),
                    ],
                ),
                page_menu_dropdown_user_related(
                    self._edition, sites, page_name=overview_page_name, show_shortcuts=False
                ),
            ],
            breadcrumb=breadcrumb,
        )
        page_menu.add_doc_reference(title=self._page_title(), doc_ref=DocReference.WATO_USER_2FA)
        return page_menu

    def _render_credentials_table_rows(
        self,
        request: Request,
        credentials: dict[str, TotpCredential] | dict[str, WebAuthnCredential],
        what: Literal["totp", "webauthn"],
        table: Table,
    ) -> None:
        name = _("authenticator app") if what == "totp" else _("security token")
        title = _("Authenticator apps") if what == "totp" else _("Security tokens")

        table.groupheader(title + (f" ({len(credentials)})" if credentials else ""))
        if credentials:
            self._show_registered_credentials(request, credentials, what, table)
        else:
            table.row()
            table.cell(
                "",
                html.render_i(
                    _(
                        "Click on 'Register %(name)s' to enable two-factor authentication via %(name)s."
                    )
                    % {"name": name}
                ),
                colspan=2,
            )

    def _render_backup_codes_table_rows(
        self, request: Request, backup_codes: list[PasswordHash], table: Table
    ) -> None:
        table.groupheader(
            _("Backup codes") + (f" ({len(backup_codes)}/10)" if backup_codes else "")
        )
        table.row()
        if backup_codes:
            backup_codes_content = html.render_div(
                html.render_div(
                    _("Backup codes left:") + html.render_span("." * 200, class_=["dots"]),
                    class_="legend",
                )
                + html.render_div(f" {len(backup_codes)}/10", class_="inline"),
                class_="backup_codes",
            )
            backup_codes_info = html.render_div(
                _(
                    "If you lose access to your authentication app / security token, you can use "
                    "any of these codes to login. Generating backup codes automatically "
                    "invalidates existing codes."
                ),
            )

            invalidate_codes_link = make_confirm_delete_link(
                i18n=_,
                url=makeactionuri(request, transactions.get(), [("_delete_codes", "")]),
                title=_("Invalidate all backup codes"),
                confirm_button=_("Invalidate all"),
            )
            invalidate_codes_button = html.render_div(
                html.render_input(
                    "invalidate_codes",
                    type_="button",
                    value=_("Invalidate all codes"),
                    class_=["button buttonlink"],
                    **ClickAction.confirm(invalidate_codes_link).data_attributes(),
                ),
            )
        else:
            backup_codes_content = html.render_i(_("No backup codes generated yet."))
            backup_codes_info = html.render_div(
                _(
                    "If you lose access to your authentication device, you can use any of the "
                    "generated backup codes to login."
                )
            )

        table.cell(
            "",
            backup_codes_content
            + backup_codes_info
            + (invalidate_codes_button if backup_codes else ""),  # type: ignore[possibly-undefined]
        )

    def _show_form(self, request: Request, config: Config) -> None:
        assert user.id is not None

        if is_distributed_setup_remote_site(config.sites):
            html.user_error(
                MKUserError(
                    None,
                    _(
                        "Changes to a user's two-factor settings within remote sites will "
                        "be overritten by changes to the user's settings in the central site."
                    ),
                ),
                True,
            )

        credentials = load_two_factor_credentials(user.id)
        webauthn_credentials = credentials["webauthn_credentials"]
        backup_codes = credentials["backup_codes"]
        totp_credentials = credentials["totp_credentials"]

        html.div("", id_="webauthn_message")
        html.open_div(class_="two_factor_overview")

        with table_element(
            sortable=False,
            omit_headers=not bool(totp_credentials),
            limit=config.table_row_limit,
        ) as table:
            self._render_credentials_table_rows(request, totp_credentials, "totp", table)
            if totp_credentials and webauthn_credentials:  # render both in one table
                self._render_credentials_table_rows(
                    request, webauthn_credentials, "webauthn", table
                )

        if not (totp_credentials and webauthn_credentials):
            with table_element(
                sortable=False,
                omit_headers=(not bool(webauthn_credentials)),
                limit=config.table_row_limit,
            ) as table:
                self._render_credentials_table_rows(
                    request, webauthn_credentials, "webauthn", table
                )

        with table_element(
            sortable=False, omit_headers=True, limit=config.table_row_limit
        ) as table:
            self._render_backup_codes_table_rows(request, backup_codes, table)

        html.close_div()
        html.footer()

    @override
    def page(self, ctx: PageContext) -> None:
        verify_requirements(
            ctx.user_permissions,
            "general.manage_2fa",
            ctx.config.wato_enabled,
        )
        title = self._page_title()
        breadcrumb = make_simple_page_breadcrumb(main_menu_registry.menu_user(), self._page_title())
        make_header(
            html,
            title=title,
            breadcrumb=breadcrumb,
            page_menu=self._page_menu(ctx.request, ctx.config.sites, breadcrumb),
            debug=ctx.config.debug,
            lang=user.language,
            inject_js_profiling_code=ctx.config.inject_js_profiling_code,
            load_frontend_vue=ctx.config.load_frontend_vue,
            custom_style_sheet=ctx.config.custom_style_sheet,
            screenshotmode=ctx.config.screenshotmode,
            inline_help_as_text=user.inline_help_as_text,
            hide_suggestions=not user.get_tree_state("suggestions", "all", True),
            user_role_ids=user.role_ids,
        )

        if transactions.check_transaction(ctx.request):
            try:
                self._action(ctx.request, ctx.config)
            except MKUserError as e:
                user_errors.add(e)

        for message in get_flashed_messages():
            html.show_message(message.msg)

        html.show_user_errors()

        self._show_form(ctx.request, ctx.config)

    @classmethod
    def _show_registered_credentials(
        cls,
        request: Request,
        two_factor_credentials: (dict[str, TotpCredential] | dict[str, WebAuthnCredential]),
        what: Literal["totp", "webauthn"],
        table: Table,
    ) -> None:
        name = _("authenticator app") if what == "totp" else _("security token")
        for credential in two_factor_credentials.values():
            table.row()
            table.cell(_("Actions"), css=["buttons"])

            html.icon_button(
                makeuri_contextless(
                    request,
                    [("_edit", credential["credential_id"])],
                    filename="user_two_factor_edit_credential.py",
                ),
                _("Edit this credential"),
                StaticIcon(IconNames.edit),
            )

            delete_title = (
                _("Delete authentication via ")
                + name
                + (f" '{alias}'" if (alias := credential["alias"]) else "")
            )
            delete_url = make_confirm_delete_link(
                i18n=_,
                url=makeactionuri(
                    request,
                    transactions.get(),
                    [("_delete_credential", credential["credential_id"])],
                ),
                title=delete_title,
                message=_("Registered at ")
                + time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(credential["registered_at"])),
            )
            html.icon_button(delete_url, delete_title, StaticIcon(IconNames.delete))

            table.cell(_("Alias"), credential["alias"])
            table.cell(
                _("Registered at"),
                time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(credential["registered_at"])),
            )


class UserTwoFactorEnforce(Page):
    def __init__(self, edition: Edition) -> None:
        self._edition = edition

    def _page_title(self) -> str:
        return _("Two-factor authentication")

    def _action(self) -> None:
        assert user.id is not None

    def _page_menu(self, sites: SiteConfigurations, breadcrumb: Breadcrumb) -> PageMenu:
        assert user.id is not None

        page_menu: PageMenu = PageMenu(
            dropdowns=[
                PageMenuDropdown(
                    name="actions",
                    title=_("Actions"),
                    topics=[
                        PageMenuTopic(
                            title=_("Actions"),
                            entries=[
                                PageMenuEntry(
                                    title=_("Register authenticator app"),
                                    icon_name=StaticIcon(IconNames.twofa),
                                    item=make_simple_link("user_totp_register.py"),
                                    is_shortcut=True,
                                    is_suggested=True,
                                    description=_(
                                        "Make use of an authenicator app to generate time-based one-time validation codes."
                                    ),
                                ),
                                PageMenuEntry(
                                    title=_("Register security token"),
                                    icon_name=StaticIcon(IconNames.twofa),
                                    item=PageMenuVue(
                                        component_name="cmk-webauthn-register-button",
                                        data=PageMenuData(),
                                    ),
                                    is_shortcut=True,
                                    is_suggested=True,
                                    description=_(
                                        "Make use of Web Authentication also known as WebAuthn to "
                                        "register cryptographic keys generated by authentication "
                                        "devices such as YubiKey."
                                    ),
                                ),
                            ],
                        ),
                    ],
                ),
                page_menu_dropdown_user_related(
                    self._edition, sites, page_name=overview_page_name, show_shortcuts=False
                ),
            ],
            breadcrumb=breadcrumb,
        )
        page_menu.add_doc_reference(title=self._page_title(), doc_ref=DocReference.WATO_USER_2FA)
        return page_menu

    def _render_credentials_table_rows(
        self,
        credentials: dict[str, TotpCredential] | dict[str, WebAuthnCredential],
        what: Literal["totp", "webauthn"],
        table: Table,
    ) -> None:
        name = _("authenticator app") if what == "totp" else _("security token")
        title = _("Authenticator apps") if what == "totp" else _("Security tokens")

        table.groupheader(title + (f" ({len(credentials)})" if credentials else ""))
        table.row()
        table.cell(
            "",
            html.render_i(
                _("Click on 'Register %(name)s' to enable two-factor authentication via %(name)s.")
                % {"name": name}
            ),
            colspan=2,
        )

    def _show_form(self, config: Config) -> None:
        assert user.id is not None

        if is_distributed_setup_remote_site(config.sites):
            html.user_error(
                MKUserError(
                    None,
                    _(
                        "Changes to a user's two-factor settings within remote sites will "
                        "be overritten by changes to the user's settings in the central site."
                    ),
                ),
                True,
            )

        credentials = load_two_factor_credentials(user.id)
        webauthn_credentials = credentials["webauthn_credentials"]
        totp_credentials = credentials["totp_credentials"]

        html.div("", id_="webauthn_message")
        html.show_warning(
            _(
                "Your administrator has enforced two-factor authentication for your account. Kindly register one of the following two-factor mechanisms:"
            )
        )
        html.open_div(class_="two_factor_overview")

        with table_element(
            sortable=False,
            omit_headers=not bool(totp_credentials),
            limit=config.table_row_limit,
        ) as table:
            self._render_credentials_table_rows(totp_credentials, "totp", table)
            self._render_credentials_table_rows(webauthn_credentials, "webauthn", table)

        html.close_div()
        html.footer()

    @override
    def page(self, ctx: PageContext) -> None:
        verify_requirements(
            ctx.user_permissions,
            "general.manage_2fa",
            ctx.config.wato_enabled,
        )
        title = self._page_title()
        breadcrumb = make_simple_page_breadcrumb(main_menu_registry.menu_user(), self._page_title())
        make_header(
            html,
            title=title,
            breadcrumb=breadcrumb,
            page_menu=self._page_menu(ctx.config.sites, breadcrumb),
            show_main_navigation=False,
            debug=ctx.config.debug,
            lang=user.language,
            inject_js_profiling_code=ctx.config.inject_js_profiling_code,
            load_frontend_vue=ctx.config.load_frontend_vue,
            custom_style_sheet=ctx.config.custom_style_sheet,
            screenshotmode=ctx.config.screenshotmode,
            inline_help_as_text=user.inline_help_as_text,
            hide_suggestions=not user.get_tree_state("suggestions", "all", True),
            user_role_ids=user.role_ids,
        )

        if transactions.check_transaction(ctx.request):
            try:
                self._action()
            except MKUserError as e:
                user_errors.add(e)

        for message in get_flashed_messages():
            html.show_message(message.msg)

        html.show_user_errors()

        self._show_form(ctx.config)


class RegisterTotpSecret(Page):
    def _page_title(self) -> str:
        return _("Register authenticator app")

    def _breadcrumb(self) -> Breadcrumb:
        breadcrumb = make_simple_page_breadcrumb(main_menu_registry.menu_user(), self._page_title())
        breadcrumb.insert(
            -1,
            BreadcrumbItem(
                title=_("Two-factor authentication"),
                url="user_two_factor_overview.py",
                id="user_two_factor_overview",
            ),
        )
        return breadcrumb

    def _page_menu(self, breadcrumb: Breadcrumb) -> PageMenu:
        return make_simple_form_page_menu(
            _("Profile"),
            breadcrumb,
            form_name="register_totp",
            button_name="_save",
            add_cancel_link=True,
        )

    def _action(self, request: Request, config: Config, secret: bytes) -> None:
        auth_code_vs = TextInput(allow_empty=False)
        auth_code = auth_code_vs.from_html_vars("auth_code")
        auth_code_vs.validate_value(auth_code, "auth_code")

        assert user.id is not None
        credentials = load_two_factor_credentials(user.id, lock=True)

        otp = TOTP(secret)

        alias = TextInput().from_html_vars("alias")
        now_time = otp.calculate_generation(datetime.datetime.now())
        if otp.check_totp(auth_code, now_time):
            totp_uuid = str(uuid4())
            credentials["totp_credentials"][totp_uuid] = {
                "credential_id": totp_uuid,
                "secret": secret,
                "version": 1,
                "registered_at": int(time.time()),
                "alias": alias or "",
            }
            if not session.session_info.two_factor_required:
                # This will trigger when a user is adding a new TOTP secret from the overview page.
                # We redirect the user back as TOTP is added through a seperate page they are sent to.
                origtarget = "user_two_factor_overview.py"
            else:
                # When a user has added TOTP as part of Two Factor Enforcement the user will have
                # been forwarded to a enforcement page based on the below session boolean being
                # set at login. We want them to then enter the main site after a successful TOTP add.
                session.session_info.two_factor_required = False
                origtarget = "index.py"
            flash(_("Registration successful"))
            _sync_valid_session_2fa_checking()
            session.check_and_update_session_state()
            _save_credentials_all_sites(
                request,
                user,
                origtarget,
                credentials,
                TwoFactorEventType.totp_add,
                config.sites,
            )

            raise redirect(origtarget)
        flash(_("Failed"))

    def _show_registration_form(self, secret: bytes) -> None:
        assert user.id is not None
        assert user.alias is not None

        base32_secret = b32encode(secret).decode()

        with html.form_context("register_totp", method="POST"):
            html.prevent_password_auto_completion()
            html.open_div(class_="wato")

            forms.header("1. %s" % _("Scan QR-Code or enter secret manually"), foldable=False)
            forms.section(legend=False)

            html.call_ts_function(
                container="div",
                function_name="render_qr_code",
                arguments={
                    "qrcode": "otpauth://totp/%s?secret=%s&issuer=%s"
                    % (
                        parse.quote(user.alias, safe=""),
                        base32_secret,
                        parse.quote("checkmk " + omd_site(), safe=""),
                    ),
                },
            )

            html.open_div()
            html.span("Secret: ")
            html.a(
                html.render_span(base32_secret)
                + html.render_static_icon(StaticIcon(IconNames.insert)),
                href="#",
                title=_("Copy secret to clipboard"),
                class_="copy_to_clipboard",
                **ClickAction(
                    action="copy_to_clipboard",
                    arguments={
                        "text": base32_secret,
                        "success_msg": _("Successfully copied to clipboard"),
                    },
                ).data_attributes(),
            )
            html.close_div()

            forms.header("2. %s" % _("Enter one-time password (OTP)"), foldable=False, css="wide")
            forms.section(legend=False)
            html.span(
                _(
                    "Open the two-factor authenticator app on your device and enter the shown "
                    "one-time password (OTP) below."
                )
            )
            forms.section(_("One-time password (OTP / TOTP)"), is_required=True)
            TextInput().render_input("auth_code", "")

            forms.header("3. %s" % _("Enter alias (optional)"), foldable=False, css="wide")
            forms.section("Alias")
            TextInput().render_input("alias", "")
            forms.section(legend=False)
            html.span(_("Click ‘Save’ to enable the two-factor authentication."))

            forms.end()
            html.close_div()
            html.hidden_field("_totp_secret", base32_secret)
            html.hidden_fields()
        html.footer()

    @override
    def page(self, ctx: PageContext) -> None:
        verify_requirements(
            ctx.user_permissions,
            "general.manage_2fa",
            ctx.config.wato_enabled,
        )
        title = self._page_title()
        breadcrumb = self._breadcrumb()
        make_header(
            html,
            title=title,
            breadcrumb=breadcrumb,
            page_menu=self._page_menu(breadcrumb),
            debug=ctx.config.debug,
            lang=user.language,
            inject_js_profiling_code=ctx.config.inject_js_profiling_code,
            load_frontend_vue=ctx.config.load_frontend_vue,
            custom_style_sheet=ctx.config.custom_style_sheet,
            screenshotmode=ctx.config.screenshotmode,
            inline_help_as_text=user.inline_help_as_text,
            hide_suggestions=not user.get_tree_state("suggestions", "all", True),
            user_role_ids=user.role_ids,
        )

        previous_secret: bytes | None = None
        if transactions.check_transaction(ctx.request):
            try:
                previous_secret = b32decode(ctx.request.get_ascii_input_mandatory("_totp_secret"))
                self._action(ctx.request, ctx.config, previous_secret)
            except binascii.Error:
                user_errors.add(MKUserError("_totp_secret", _("Invalid secret")))
            except MKUserError as e:
                user_errors.add(e)

        for message in get_flashed_messages():
            html.show_message(message.msg)

        html.show_user_errors()

        # Keep the previous secret in case of a failed attempt (scanned but wrong code entered).
        # Don't store secrets in the page instance, as that is reused across requests (VULNM-166).
        self._show_registration_form(previous_secret or TOTP.generate_secret())


class EditCredentialAlias(Page):
    def _page_title(self) -> str:
        return _("Edit credential")

    def _breadcrumb(self) -> Breadcrumb:
        breadcrumb = make_simple_page_breadcrumb(main_menu_registry.menu_user(), self._page_title())
        breadcrumb.insert(
            -1,
            BreadcrumbItem(
                title=_("Two-factor authentication"),
                url="user_two_factor_overview.py",
                id="user_two_factor_overview",
            ),
        )
        return breadcrumb

    def _page_menu(self, breadcrumb: Breadcrumb) -> PageMenu:
        return make_simple_form_page_menu(
            _("Profile"),
            breadcrumb,
            form_name="profile",
            button_name="_save",
            add_cancel_link=True,
        )

    def _action(self, request: Request, config: Config) -> None:
        assert user.id is not None
        credentials = load_two_factor_credentials(user.id, lock=True)

        credential_id = request.get_ascii_input_mandatory("_edit")
        if credential_id in credentials["webauthn_credentials"]:
            credential: TotpCredential | WebAuthnCredential = credentials["webauthn_credentials"][
                credential_id
            ]
        elif credential_id in credentials["totp_credentials"]:
            credential = credentials["totp_credentials"][credential_id]
        else:
            raise MKUserError("_edit", _("The credential does not exist"))

        vs = self._valuespec(credential)
        settings = vs.from_html_vars("profile")
        vs.validate_value(settings, "profile")

        credential["alias"] = settings["alias"]

        flash(_("Successfully changed the credential."))
        _save_credentials_all_sites(
            request,
            user,
            "user_two_factor_overview.py",
            credentials,
            "alias_changed",
            config.sites,
        )

        raise redirect("user_two_factor_overview.py")

    def _show_form(self, request: Request) -> None:
        assert user.id is not None
        credentials = load_two_factor_credentials(user.id)

        credential_id = request.get_ascii_input_mandatory("_edit")
        if credential_id in credentials["webauthn_credentials"]:
            credential: TotpCredential | WebAuthnCredential = credentials["webauthn_credentials"][
                credential_id
            ]
        elif credential_id in credentials["totp_credentials"]:
            credential = credentials["totp_credentials"][credential_id]
        else:
            raise MKUserError("_edit", _("The credential does not exist"))

        with html.form_context("profile", method="POST"):
            html.prevent_password_auto_completion()
            html.open_div(class_="wato")

            self._valuespec(credential).render_input(
                "profile",
                {
                    "registered_at": self._display_time(credential["registered_at"]),
                    "alias": credential["alias"],
                },
            )

            forms.end()
            html.close_div()
            html.hidden_field("_edit", credential_id)
            html.hidden_fields()
        html.footer()

    @override
    def page(self, ctx: PageContext) -> None:
        verify_requirements(
            ctx.user_permissions,
            "general.manage_2fa",
            ctx.config.wato_enabled,
        )
        title = self._page_title()
        breadcrumb = self._breadcrumb()
        make_header(
            html,
            title=title,
            breadcrumb=breadcrumb,
            page_menu=self._page_menu(breadcrumb),
            debug=ctx.config.debug,
            lang=user.language,
            inject_js_profiling_code=ctx.config.inject_js_profiling_code,
            load_frontend_vue=ctx.config.load_frontend_vue,
            custom_style_sheet=ctx.config.custom_style_sheet,
            screenshotmode=ctx.config.screenshotmode,
            inline_help_as_text=user.inline_help_as_text,
            hide_suggestions=not user.get_tree_state("suggestions", "all", True),
            user_role_ids=user.role_ids,
        )

        if transactions.check_transaction(ctx.request):
            try:
                self._action(ctx.request, ctx.config)
            except MKUserError as e:
                user_errors.add(e)

        for message in get_flashed_messages():
            html.show_message(message.msg)

        html.show_user_errors()

        self._show_form(ctx.request)

    def _display_time(self, epoch_time: int) -> str:
        return time.strftime(
            "%Y-%m-%d %H:%M:%S", time.localtime(epoch_time)
        )  # In future consider UTC aligned time.

    def _valuespec(self, credential: TotpCredential | WebAuthnCredential) -> Dictionary:
        return Dictionary(
            title=_("Edit credential"),
            optional_keys=False,
            render="form",
            elements=[
                (
                    "registered_at",
                    FixedValue(
                        value=self._display_time(credential["registered_at"]),
                        title=_("Registered at"),
                    ),
                ),
                (
                    "alias",
                    TextInput(title=_("Alias")),
                ),
            ],
        )


class JsonPage(Page, abc.ABC):
    @override
    def handle_page(self, ctx: PageContext) -> None:
        try:
            response.set_content_type("application/json")
            response.set_data(json.dumps(self.page(ctx)))
        except MKGeneralException as e:
            response.status_code = http_client.BAD_REQUEST
            response.set_data(str(e))
        except Exception as e:
            response.status_code = http_client.INTERNAL_SERVER_ERROR
            handle_exception_as_gui_crash_report(
                plain_error=True,
                show_crash_link=getattr(g, "may_see_crash_reports", False),
                debug=ctx.config.debug,
                inject_js_profiling_code=ctx.config.inject_js_profiling_code,
                load_frontend_vue=ctx.config.load_frontend_vue,
                custom_style_sheet=ctx.config.custom_style_sheet,
                screenshotmode=ctx.config.screenshotmode,
            )
            response.set_data(str(e))

    @abc.abstractmethod
    @override
    def page(self, ctx: PageContext) -> JsonSerializable:
        """Override this to implement the page functionality"""
        raise NotImplementedError


def _serialize_webauthn_state(state: dict) -> WebAuthnActionState:
    """the fido2 lib used to use native types and we use literal_eval. Now the
    fido2 lib uses enums and dataclasses, so we need to convert between the
    literal_eval world and the fido2 world..."""

    if "challenge" in state and "user_verification" in state:
        return WebAuthnActionState(
            challenge=state["challenge"],
            user_verification=state["user_verification"].value,
        )
    raise NotImplementedError


class UserWebAuthnRegisterBegin(JsonPage):
    @override
    def page(self, ctx: PageContext) -> JsonSerializable:
        assert user.id is not None

        if not session.two_factor_enforced(
            user.ident,
            ctx.user_permissions,
        ):
            user.need_permission("general.manage_2fa")

        registration_data, state = make_fido2_server(ctx.request.host).register_begin(
            PublicKeyCredentialUserEntity(
                name=user.id,
                id=user.id.encode("utf-8"),
                display_name=user.alias,
            ),
            [
                AttestedCredentialData.unpack_from(v["credential_data"])[0]
                for v in load_two_factor_credentials(user.id)["webauthn_credentials"].values()
            ],
            user_verification=UserVerificationRequirement.DISCOURAGED,
            authenticator_attachment=AuthenticatorAttachment.CROSS_PLATFORM,
        )

        session.session_info.webauthn_action_state = _serialize_webauthn_state(state)
        logger.debug(
            "Registration data: %(registration_data)r",
            {"registration_data": registration_data},
        )
        return dict(registration_data)


class UserWebAuthnRegisterComplete(JsonPage):
    @override
    def page(self, ctx: PageContext) -> JsonSerializable:
        assert user.id is not None

        if not session.two_factor_enforced(
            user.ident,
            ctx.user_permissions,
        ):
            user.need_permission("general.manage_2fa")

        raw_data = ctx.request.get_data()
        logger.debug("Raw request: %(raw_data)r", {"raw_data": raw_data})
        json_data = json.loads(raw_data)
        data = AuthenticatorAttestationResponse.from_dict(json_data)
        logger.debug("Client data: %(client_data)r", {"client_data": data.client_data})
        logger.debug(
            "Attestation object: %(attestation_object)r",
            {"attestation_object": data.attestation_object},
        )
        try:
            auth_data = make_fido2_server(ctx.request.host).register_complete(
                state=session.session_info.webauthn_action_state,
                response=RegistrationResponse(
                    raw_id=b64decode(json_data["credentialId"]), response=data
                ),
            )
        except ValueError as e:
            if "Invalid origin in ClientData" in str(e):
                raise MKGeneralException(
                    "The origin %r is not valid. You need to access the UI via HTTPS "
                    "and you need to use a valid host or domain name. See werk #13325 for "
                    "further information" % data.client_data.origin
                ) from e
            raise

        assert auth_data.credential_data is not None
        ident = auth_data.credential_data.credential_id.hex()
        credentials = load_two_factor_credentials(user.id, lock=True)

        if ident in credentials["webauthn_credentials"]:
            raise MKGeneralException(_("Your WebAuthn credential is already in use"))

        credentials["webauthn_credentials"][ident] = WebAuthnCredential(
            {
                "credential_id": ident,
                "registered_at": int(time.time()),
                "alias": "",
                "credential_data": bytes(auth_data.credential_data),
            }
        )
        save_two_factor_credentials(user.id, credentials)
        _log_event_usermanagement(TwoFactorEventType.webauthn_add_)
        send_security_message(user.id, SecurityNotificationEvent.webauthn_added)
        _sync_valid_session_2fa_checking()
        session.check_and_update_session_state()
        flash(_("Registration successful"))
        navigation_json = {"status": "OK", "redirect": False, "replicate": False}
        if has_distributed_setup_remote_sites(ctx.config.sites):
            navigation_json["replicate"] = True
        if session.session_info.two_factor_required:
            session.session_info.two_factor_required = False
            navigation_json["redirect"] = True
        return navigation_json  # type: ignore[return-value]


class UserLoginTwoFactor(Page):
    @override
    def handle_page(self, ctx: PageContext) -> None:
        """Override to handle both HTML and JSON responses"""
        if ctx.request.has_var("_totp_code") or ctx.request.has_var("_backup_code"):
            self._handle_json_verification(ctx)
        else:
            self.page(ctx)

    def _set_json_response(self, status_code: int, data: dict) -> None:
        response.status_code = status_code
        response.set_data(json.dumps(data))

    def _handle_json_verification(self, ctx: PageContext) -> None:
        """Handle JSON API request for code verification"""
        response.set_content_type("application/json")
        try:
            credentials = self._get_credentials()
            self._check_totp_and_backup(
                ctx.request,
                self._get_available_methods(credentials),
                credentials,
                ctx.config.sites,
                get_user_attributes(ctx.config.wato_user_attrs),
                ctx.config.lock_on_logon_failures,
                ctx.config.time_based_lock_out_enabled,
                ctx.config.log_logon_failures,
                ctx.config.user_connections,
                ctx.config.wato_pprint_config,
            )
            self._set_json_response(
                http_client.UNAUTHORIZED,
                {"message": _("Invalid code provided"), "reason": "invalid_code"},
            )
        except HTTPRedirect as e:
            self._set_json_response(http_client.OK, {"status": "OK", "redirect": e.url})
        except UserTimedOutError:
            self._set_json_response(
                http_client.UNAUTHORIZED, {"message": _("User is timed out"), "reason": "timed_out"}
            )
        except UserLockedError:
            self._set_json_response(
                http_client.UNAUTHORIZED, {"message": _("User is locked"), "reason": "locked"}
            )
        except MKUserError as e:
            status_code = getattr(e, "status", http_client.BAD_REQUEST)
            self._set_json_response(status_code, {"message": str(e), "reason": "invalid_code"})
        except Exception as e:
            self._set_json_response(http_client.INTERNAL_SERVER_ERROR, {"message": str(e)})

    def _get_credentials(self) -> TwoFactorCredentials:
        assert user.id is not None
        return load_two_factor_credentials(user.id)

    def _get_available_methods(self, credentials: TwoFactorCredentials | None = None) -> set[str]:
        if credentials is None:
            credentials = self._get_credentials()
        return {method_name for method_name, m in credentials.items() if m}

    @classmethod
    def _check_totp_and_backup(
        cls,
        request: Request,
        available_methods: set[str],
        credentials: TwoFactorCredentials,
        site_configs: SiteConfigurations,
        user_attributes: Sequence[tuple[str, UserAttribute]],
        lock_on_logon_failures: int | None,
        time_based_lock_out_enabled: bool,
        log_logon_failures: bool,
        user_connections: Sequence[UserConnectionConfig],
        pprint_value: bool,
    ) -> None:
        assert user.id is not None
        _validate_timeout_lockout(
            user.id,
            user.attributes,
            time_based_lock_out_enabled,
            request.remote_ip,
            datetime.datetime.now(),
        )
        if "totp_credentials" in available_methods and (
            totp_code := request.get_validated_type_input(Password, "_totp_code")
        ):
            totp_credential = credentials["totp_credentials"]
            for credential in totp_credential:
                otp = TOTP(totp_credential[credential]["secret"])
                if otp.check_totp(
                    totp_code.raw_bytes.decode(),
                    otp.calculate_generation(datetime.datetime.now()),
                ):
                    _handle_success_auth(user.id)
                    raise redirect(request.get_url_input("_origtarget", "index.py"))
            _log_event_auth(request.remote_ip, "Authenticator application (TOTP)")
            _handle_failed_auth(
                user.id,
                user_attributes,
                lock_on_logon_failures,
                time_based_lock_out_enabled,
                log_logon_failures,
                user_connections,
                pprint_value,
                datetime.datetime.now(),
            )
            raise MKUserError(None, _("Invalid code provided"), HTTPStatus.UNAUTHORIZED)

        if "backup_codes" in available_methods and (
            backup_code := request.get_validated_type_input(Password, "_backup_code")
        ):
            if is_two_factor_backup_code_valid(user.id, backup_code):
                _log_event_usermanagement(TwoFactorEventType.backup_used)
                send_security_message(user.id, SecurityNotificationEvent.backup_used)
                _handle_success_auth(user.id)
                if has_distributed_setup_remote_sites(site_configs):
                    raise redirect(
                        makeuri_contextless(
                            request,
                            [("back", "dashboard.py")],
                            filename="user_profile_replicate.py",
                        )
                    )
                raise redirect(request.get_url_input("_origtarget", "index.py"))
            _log_event_auth(request.remote_ip, "Backup code")
            _handle_failed_auth(
                user.id,
                user_attributes,
                lock_on_logon_failures,
                time_based_lock_out_enabled,
                log_logon_failures,
                user_connections,
                pprint_value,
                datetime.datetime.now(),
            )
            raise MKUserError(None, _("Invalid code provided"), HTTPStatus.UNAUTHORIZED)

    @override
    def page(self, ctx: PageContext) -> None:
        assert user.id is not None

        html.render_headfoot = False
        html.add_body_css_class("login")
        html.add_body_css_class("two_factor")
        make_header(
            html,
            title=_("Two-factor authentication"),
            breadcrumb=Breadcrumb(),
            debug=ctx.config.debug,
            lang=user.language,
            inject_js_profiling_code=ctx.config.inject_js_profiling_code,
            show_main_navigation=False,
            load_frontend_vue=ctx.config.load_frontend_vue,
            custom_style_sheet=ctx.config.custom_style_sheet,
            screenshotmode=ctx.config.screenshotmode,
            inline_help_as_text=user.inline_help_as_text,
            hide_suggestions=not user.get_tree_state("suggestions", "all", True),
            user_role_ids=user.role_ids,
        )

        if not is_two_factor_login_enabled(user.id):
            raise MKGeneralException(_("Two-factor authentication not enabled"))

        credentials = load_two_factor_credentials(user.id)
        available_methods = {method_name for method_name, m in credentials.items() if m}

        available_methods_data = {
            "totp_credentials": "totp_credentials" in available_methods,
            "webauthn_credentials": "webauthn_credentials" in available_methods,
            "backup_codes": "backup_codes" in available_methods,
        }

        html.open_div(id_="login")
        html.open_div(id_="login_window")

        html.vue_component(
            "cmk-two-factor-authentication",
            data={"availableMethods": available_methods_data},
        )

        html.close_div()
        html.close_div()

        # Handle authentication attempts
        try:
            self._check_totp_and_backup(
                ctx.request,
                available_methods,
                credentials,
                ctx.config.sites,
                get_user_attributes(ctx.config.wato_user_attrs),
                ctx.config.lock_on_logon_failures,
                ctx.config.time_based_lock_out_enabled,
                ctx.config.log_logon_failures,
                ctx.config.user_connections,
                ctx.config.wato_pprint_config,
            )
        except UserTimedOutError:
            raise MKUserError(None, _("User is timed out"), HTTPStatus.UNAUTHORIZED)
        except UserLockedError:
            raise MKUserError(None, _("User is locked"), HTTPStatus.UNAUTHORIZED)

        html.footer()


class UserWebAuthnLoginBegin(JsonPage):
    @override
    def page(self, ctx: PageContext) -> JsonSerializable:
        assert user.id is not None

        if not is_two_factor_login_enabled(user.id):
            raise MKGeneralException(_("Two-factor authentication not enabled"))
        auth_data, state = make_fido2_server(ctx.request.host).authenticate_begin(
            [
                AttestedCredentialData.unpack_from(v["credential_data"])[0]
                for v in load_two_factor_credentials(user.id)["webauthn_credentials"].values()
            ],
            user_verification=UserVerificationRequirement.DISCOURAGED,
        )

        session.session_info.webauthn_action_state = _serialize_webauthn_state(state)
        logger.debug("Authentication data: %(auth_data)r", {"auth_data": auth_data})
        return dict(auth_data)


class UserWebAuthnLoginComplete(JsonPage):
    @override
    def page(self, ctx: PageContext) -> JsonSerializable:
        assert user.id is not None

        if not is_two_factor_login_enabled(user.id):
            raise MKGeneralException(_("Two-factor authentication not enabled"))
        try:
            _validate_timeout_lockout(
                user.id,
                user.attributes,
                ctx.config.time_based_lock_out_enabled,
                ctx.request.remote_ip,
                datetime.datetime.now(),
            )
            json_data = json.loads(ctx.request.get_data())
            data = AuthenticatorAssertionResponse.from_dict(json_data)
            logger.debug("ClientData: %(client_data)r", {"client_data": data.client_data})
            logger.debug(
                "AuthenticatorData: %(authenticator_data)r",
                {"authenticator_data": data.authenticator_data},
            )
            make_fido2_server(ctx.request.host).authenticate_complete(
                state=session.session_info.webauthn_action_state,
                credentials=[
                    AttestedCredentialData.unpack_from(v["credential_data"])[0]
                    for v in load_two_factor_credentials(user.id)["webauthn_credentials"].values()
                ],
                response=AuthenticationResponse(
                    raw_id=b64decode(json_data["credentialId"]), response=data
                ),
            )
        except UserTimedOutError:
            raise MKUserError(None, _("User is timed out"), HTTPStatus.UNAUTHORIZED)
        except UserLockedError:
            raise MKUserError(None, _("User is locked"), HTTPStatus.UNAUTHORIZED)
        except ValueError:
            _log_event_auth(ctx.request.remote_ip, "Webauthn")
            _handle_failed_auth(
                user.id,
                get_user_attributes(ctx.config.wato_user_attrs),
                ctx.config.lock_on_logon_failures,
                ctx.config.time_based_lock_out_enabled,
                ctx.config.log_logon_failures,
                ctx.config.user_connections,
                ctx.config.wato_pprint_config,
                datetime.datetime.now(),
            )
            raise MKUserError(None, _("WebAuthn login failed"), HTTPStatus.UNAUTHORIZED)

        session.session_info.webauthn_action_state = None
        session.check_and_update_session_state()
        save_custom_attr(user.id, "num_failed_logins", 0)
        return {"status": "OK"}
