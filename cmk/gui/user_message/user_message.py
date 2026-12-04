#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import json
import time
from collections.abc import Iterator
from typing import override

from cmk.gui import forms, message
from cmk.gui.breadcrumb import Breadcrumb, make_simple_page_breadcrumb
from cmk.gui.exceptions import MKUserError
from cmk.gui.header import make_header
from cmk.gui.htmllib.generator import ClickAction
from cmk.gui.htmllib.html import html
from cmk.gui.http import request
from cmk.gui.i18n import _, ungettext
from cmk.gui.logged_in import user
from cmk.gui.main_menu import main_menu_registry
from cmk.gui.page_menu import (
    make_simple_link,
    PageMenu,
    PageMenuDropdown,
    PageMenuEntry,
    PageMenuTopic,
)
from cmk.gui.pages import AjaxPage, Page, PageContext, PageResult
from cmk.gui.utils.session import session
from cmk.gui.utils.transaction_manager import transactions
from cmk.web.utils.confirm_links import make_confirm_delete_link
from cmk.web.utils.csrf_token import check_csrf_token
from cmk.web.utils.flashed_messages import get_flashed_messages
from cmk.web.utils.html import HTML
from cmk.web.utils.icons import IconNames, StaticIcon
from cmk.web.utils.urls import makeactionuri


class PageUserMessage(Page):
    def page_menu(self, breadcrumb: Breadcrumb) -> PageMenu:
        return PageMenu(
            dropdowns=[
                PageMenuDropdown(
                    name="messages",
                    title=_("Messages"),
                    topics=[
                        PageMenuTopic(
                            title=_("Received messages"),
                            entries=list(_page_menu_entries_ack_all_messages()),
                        ),
                    ],
                ),
                PageMenuDropdown(
                    name="related",
                    title=_("Related"),
                    topics=[
                        PageMenuTopic(
                            title=_("User"),
                            entries=list(_page_menu_entries_related()),
                        ),
                    ],
                ),
            ],
            breadcrumb=breadcrumb,
        )

    @override
    def page(self, ctx: PageContext) -> None:
        breadcrumb = make_simple_page_breadcrumb(main_menu_registry.menu_user(), _("Messages"))
        make_header(
            html,
            title=_("Your messages"),
            breadcrumb=breadcrumb,
            page_menu=self.page_menu(breadcrumb),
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

        for flashed_msg in get_flashed_messages():
            html.show_message(flashed_msg.msg)

        _handle_ack_all()

        html.open_div(class_="wato user_messages")
        show_user_messages()
        html.close_div()

        html.footer()


def _handle_ack_all() -> None:
    if not transactions.check_transaction(request):
        return

    if request.var("_ack_all"):
        num = len([msg for msg in message.get_gui_messages() if not msg.get("acknowledged")])
        message.acknowledge_all_gui_messages()
        html.show_message(
            _("%(count)d %(message)s.")
            % {
                "count": num,
                "message": ungettext(
                    "received message has been acknowledged",
                    "received messages have been acknowledged",
                    num,
                ),
            }
        )


def _page_menu_entries_ack_all_messages() -> Iterator[PageMenuEntry]:
    yield PageMenuEntry(
        title=_("Acknowledge all"),
        icon_name=StaticIcon(IconNames.werk_ack),
        is_shortcut=True,
        is_suggested=True,
        item=make_simple_link(
            make_confirm_delete_link(
                i18n=_,
                url=makeactionuri(request, transactions.get(), [("_ack_all", "1")]),
                title=_("Acknowledge all received messages"),
                confirm_button=_("Acknowledge all"),
            )
        ),
        is_enabled=bool([msg for msg in message.get_gui_messages() if not msg.get("acknowledged")]),
    )


def _page_menu_entries_related() -> Iterator[PageMenuEntry]:
    yield PageMenuEntry(
        title=_("Change password"),
        icon_name=StaticIcon(IconNames.topic_change_password),
        item=make_simple_link("user_change_pw.py"),
    )

    yield PageMenuEntry(
        title=_("Edit profile"),
        icon_name=StaticIcon(IconNames.topic_profile),
        item=make_simple_link("user_profile.py"),
    )

    if user.may("general.edit_notifications"):
        yield PageMenuEntry(
            title=_("Notification rules"),
            icon_name=StaticIcon(IconNames.topic_events),
            item=make_simple_link("wato.py?mode=user_notifications_p"),
        )


def show_user_messages() -> None:
    html.open_div()

    if not (messages := [m for m in message.get_gui_messages() if "gui_hint" in m["methods"]]):
        html.show_message(_("Currently you have no received messages"))
        html.close_div()
        return

    security_count = 0
    for num, entry in enumerate(
        sorted(messages, key=lambda e: (bool(e.get("security")), e["time"]), reverse=True)
    ):
        if entry.get("security"):
            security_count = num + 1
            forms.header(
                _("Security message #%(security_count)d") % {"security_count": security_count}
            )
        else:
            forms.header(_("Message #%(nr)d") % {"nr": num + 1 - security_count})
        forms.container()
        html.open_div(class_="container")
        msg_text = entry["text"]
        match msg_text["content_type"]:
            case "text":
                html.div(msg_text["content"].replace("\n", "<br>"), class_="text")
            case "html":
                html.div(HTML(msg_text["content"], escape=False), class_="text")

        html.open_div(class_="footer")
        html.open_div(class_="actions")
        show_message_actions(
            "gui_hint",
            entry["id"],
            is_acknowledged=bool(entry.get("acknowledged")),
            must_expire=bool(entry.get("security")),
        )
        html.close_div()

        html.open_div(class_="details")
        html.write_text(
            _("Sent on: %(sent_on)s, expires on: %(expires_on)s")
            % {
                "sent_on": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(entry["time"])),
                "expires_on": (
                    "-"
                    if (valid_till := entry["valid_till"]) is None
                    else time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(valid_till))
                ),
            }
        )
        html.close_div()
        html.close_div()
        html.close_div()
        forms.end()

    html.close_div()


def show_message_actions(
    what: str,
    msg_id: str,
    is_acknowledged: bool,
    must_expire: bool,
) -> None:
    if is_acknowledged:
        html.static_icon(StaticIcon(IconNames.checkmark), title=_("Acknowledged"))
    else:
        html.icon_button(
            "",
            _("Acknowledge message"),
            StaticIcon(IconNames.werk_ack),
            click_action=ClickAction(action="user_message_acknowledge", arguments={"id": msg_id}),
        )

    if must_expire:
        html.static_icon(
            StaticIcon(IconNames.delete),
            title=_("Cannot be deleted manually, must expire"),
            css_classes=["colorless"],
        )
    else:
        html.icon_button(
            "",
            _("Delete"),
            StaticIcon(IconNames.delete),
            click_action=ClickAction(
                action="user_message_delete",
                arguments={"id": msg_id, "reload": "true" if what == "gui_hint" else "false"},
            ),
        )


def ajax_delete_user_message(ctx: PageContext) -> None:  # noqa: ARG001
    check_csrf_token(session, request, i18n=_)
    msg_id = request.get_str_input_mandatory("id")
    message.delete_gui_message(msg_id)


def ajax_acknowledge_user_message(ctx: PageContext) -> None:  # noqa: ARG001
    check_csrf_token(session, request, i18n=_)
    msg_id = request.get_str_input_mandatory("id")
    message.acknowledge_gui_message(msg_id)


class AjaxUserMessageAction(AjaxPage):
    @classmethod
    def ident(cls) -> str:
        return "ajax_user_message_action"

    @override
    def page(self, ctx: PageContext) -> PageResult:
        check_csrf_token(ctx.session, ctx.request, i18n=_)
        request_body = json.loads(request.get_ascii_input_mandatory("request"))
        msg_id = request_body.get("msg_id")
        if not isinstance(msg_id, str) or not msg_id:
            raise MKUserError("msg_id", _("Missing the ID of the message."))
        match request_body.get("action_type"):
            case "acknowledge":
                message.acknowledge_gui_message(msg_id)
            case "delete":
                message.delete_gui_message(msg_id)
            case _:
                pass
        return {}


class AjaxGetUserMessages(AjaxPage):
    @classmethod
    def ident(cls) -> str:
        return "ajax_get_user_messages"

    @override
    def page(self, ctx: PageContext) -> PageResult:
        return sorted(message.get_gui_messages(), key=lambda e: e["time"], reverse=True)
