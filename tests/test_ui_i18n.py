"""The interface speaks two languages; this checks that both are real.

The risk with a hand-maintained dictionary is silence: a key added in one
language and forgotten in the other renders as the raw key, and nobody notices
because nobody reads the other language.  So the gate is (a) key parity, (b) the
page actually rendering English end to end, (c) the switch persisting.
"""

from __future__ import annotations

import re

import pytest

from jdreport.ui.i18n import LANGS, MESSAGES, message, missing_keys, table


def _page(client, path: str = "/") -> str:
    status, body, _ = client.request("GET", path, session=False)
    assert status == 200, body[:300]
    return body.decode("utf-8")


def test_both_languages_have_the_same_keys() -> None:
    gaps = missing_keys()
    assert gaps["zh-CN"] == [] and gaps["en-US"] == [], gaps


def test_no_key_is_empty_or_says_its_own_name() -> None:
    for lang in LANGS:
        for key, value in MESSAGES[lang].items():
            assert value.strip(), f"{lang}:{key} is empty"
            # keys are dotted ("step.files"); a short one may legitimately be the
            # word itself ("yes"), but a dotted key that renders as itself is a typo
            if "." in key:
                assert value != key, f"{lang}:{key} still says its own key"


def test_table_falls_back_to_the_default_language() -> None:
    assert table("en-US")["step.files"] == "Files"
    assert table("zh-CN")["step.files"] == "选择文件"
    assert table("fr-FR")["step.files"] == "选择文件"


def test_message_formats_values_and_survives_a_bad_one() -> None:
    assert message("en-US", "checks.unresolved", n=2) == "2 finding(s) still need a confirmation"
    assert message("zh-CN", "checks.unresolved", n=2) == "还有 2 条必须确认的问题"
    assert "{n}" in message("en-US", "checks.unresolved")  # a forgotten value must not crash


def test_placeholders_agree_between_languages() -> None:
    pattern = re.compile(r"\{(\w+)\}")
    for key, zh in MESSAGES["zh-CN"].items():
        assert set(pattern.findall(zh)) == set(pattern.findall(MESSAGES["en-US"][key])), key


def test_the_page_renders_in_the_chosen_language(client) -> None:
    zh = _page(client)
    assert "选择文件" in zh and 'lang="zh-CN"' in zh
    client.open()  # sets client.session, which every later call carries
    client.json("POST", "/api/lang", body={"lang": "en-US"})
    en = _page(client, f"/?session={client.session}")
    assert "Choose the exports" in en
    assert "选择文件" not in en
    assert 'lang="en-US"' in en
    # the script gets the same table, not Chinese labels with English ones on top
    assert "window.__LANG__" in en


def test_the_switch_is_a_session_fact_not_a_page_fact(client) -> None:
    client.open()
    assert client.json("GET", "/api/snapshot")["lang"] == "zh-CN"
    switched = client.json("POST", "/api/lang", body={"lang": "en-US"})
    assert switched["lang"] == "en-US"
    assert switched["locales"] == ["en-US"]
    page = _page(client, f"/?session={client.session}")
    assert "Step 1" in page
    back = client.json("POST", "/api/lang", body={"lang": "zh-CN"})
    assert back["locales"] == ["zh-CN"]


def test_an_unknown_language_is_refused(client) -> None:
    client.open()
    status, body, _ = client.request("POST", "/api/lang", body={"lang": "fr-FR"})
    assert status == 400
    assert "语言" in body.decode("utf-8")


def test_bilingual_keeps_the_chosen_language_first(client) -> None:
    client.open()
    client.json("POST", "/api/lang", body={"lang": "en-US"})
    both = client.json("POST", "/api/bilingual", body={"bilingual": True})
    assert both["locales"] == ["en-US", "zh-CN"]
    assert both["bilingual"] is True
    off = client.json("POST", "/api/bilingual", body={"bilingual": False})
    assert off["locales"] == ["en-US"]


@pytest.mark.parametrize("lang", LANGS)
def test_the_header_offers_both_languages(lang, client) -> None:
    client.open()
    client.json("POST", "/api/lang", body={"lang": lang})
    page = _page(client, f"/?session={client.session}")
    assert 'id="lang"' in page
    assert '<option value="zh-CN"' in page and '<option value="en-US"' in page
    assert 'id="bilingual"' in page
