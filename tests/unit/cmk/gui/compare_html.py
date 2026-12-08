#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import json
import re

from bs4 import BeautifulSoup, Tag
from bs4.element import NavigableString

from cmk.web.utils.html import HTML


def prettify(html_text: str) -> str:
    txt = BeautifulSoup("%s" % html_text, "lxml").prettify()
    return re.sub("\n{2,}", "\n", re.sub(">", ">\n", txt))


def encode_attribute(value: str) -> str:
    return (
        value.replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;").replace(">", "&gt;")
    )


def undo_encode_attribute(value: str) -> str:
    return (
        value.replace("&quot;", '"').replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")
    )


def subber(value: str) -> str:
    return re.sub(
        ">",
        " ",
        re.sub(
            "<",
            " ",
            re.sub(
                "\\\\", "", re.sub("'", "&quot;", re.sub('"', "&quot;", re.sub("\n", "", value)))
            ),
        ),
    )


def compare_soup(html1: str, html2: str) -> None:
    s1 = BeautifulSoup(prettify(html1), "lxml")
    s2 = BeautifulSoup(prettify(html2), "lxml")

    def unify_attrs(x: str) -> str:
        return encode_attribute(undo_encode_attribute(subber(x)))

    for d1, d2 in zip(s1.descendants, s2.descendants):
        if isinstance(d1, NavigableString) and isinstance(d2, NavigableString):
            set1 = {x for x in subber(d1).split(" ") if x}
            set2 = {x for x in subber(d2).split(" ") if x}
            assert set1 == set2, f"\n{set1}\n{set2}\n"

        elif isinstance(d1, Tag) and isinstance(d2, Tag):
            assert len(list(d1.children)) == len(list(d2.children)), f"{html1}\n{html2}"
            attrs1 = {
                k: [x for x in (v) if x != ""]  #
                for k, v in d1.attrs.items()
                if isinstance(v, list) and len(v) > 0
            }
            attrs2 = {
                k: [x for x in (v) if x != ""]  #
                for k, v in d2.attrs.items()
                if isinstance(v, list) and len(v) > 0
            }

            for key in attrs1:
                assert key in attrs2, f"{key}\n{d1}\n\n{d2}"
                if key.startswith("on") or key == "style":
                    value1 = attrs1.pop(key, "")
                    assert isinstance(value1, str)
                    value2 = attrs2.pop(key, "")
                    assert isinstance(value2, str)

                    val1 = [unify_attrs(x).strip(" ") for x in value1.split(";") if x]
                    val2 = [unify_attrs(x).strip(" ") for x in value2.split(";") if x]
                    assert val1 == val2, f"\n{val1}\n{val2}"

            assert attrs1 == attrs2, f"\n{html1}\n{html2}"
        else:
            assert False, f"\n{type(d1)}\n{type(d2)}"


def compare_html(html1: HTML | str, html2: HTML | str) -> bool:
    html1 = "%s" % html1
    html2 = "%s" % html2

    # compare tags
    opening_1 = re.findall(r"<[^<]*>", html1)
    opening_2 = re.findall(r"<[^<]*>", html2)
    closing_1 = re.findall(r"</\s*\w+\s*>", html1)
    closing_2 = re.findall(r"</\s*\w+\s*>", html2)

    for x, y in zip(opening_1, opening_2):
        compare_soup(x, y)
    assert closing_1 == closing_2, f"\n{closing_1}\n{closing_2}"

    # compare soup structure
    compare_soup(html1, html2)

    return True


def _select_one(html_text: HTML | str, selector: str) -> Tag:
    tag = BeautifulSoup(str(html_text), "lxml").select_one(selector)
    if tag is None:
        raise AssertionError(f"No element matches {selector!r} in {str(html_text)!r}")
    return tag


def click_handling(html_text: HTML | str, selector: str) -> tuple[object, object, object]:
    """The inline onclick handler, the click action and its arguments of an element"""
    tag = _select_one(html_text, selector)
    arguments = tag.get("data-cmk_on_click_arguments")
    return (
        tag.get("onclick"),
        tag.get("data-cmk_on_click"),
        None if arguments is None else json.loads(str(arguments)),
    )


def ts_function_call(html_text: HTML | str, selector: str) -> tuple[object, object]:
    """The TypeScript function called on an element and its arguments"""
    tag = _select_one(html_text, selector)
    arguments = tag.get("data-cmk_call_ts_arguments")
    return (
        tag.get("data-cmk_call_ts_function"),
        None if arguments is None else json.loads(str(arguments)),
    )


def count_matches(html_text: HTML | str, selector: str) -> int:
    """The number of elements matching a CSS selector"""
    return len(BeautifulSoup(str(html_text), "lxml").select(selector))


def enter_submit_button(html_text: HTML | str, selector: str) -> object:
    """The ID of the button an input field clicks when Enter is pressed in it"""
    return _select_one(html_text, selector).get("data-cmk_enter_submit")


def inline_event_handlers(html_text: HTML | str) -> list[str]:
    """All inline event handler attributes (onclick, onchange, ...) of all elements"""
    return [
        f"{tag.name}.{name}"
        for tag in BeautifulSoup(str(html_text), "lxml").find_all(True)
        for name in tag.attrs
        if name.startswith("on")
    ]
