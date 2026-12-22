"""The Text Out page in a phone-sized browser, with made-up contacts. No text can be sent from here."""
import json
import threading
import time
from urllib.parse import parse_qs, unquote, urlsplit

import pytest

sync_api = pytest.importorskip("playwright.sync_api")
uvicorn = pytest.importorskip("uvicorn")
from fastapi import FastAPI

from backend import photo_video_api, pinterest_queue, product_results, text_out

PEOPLE = [("Ann Test", "+15005550001"), ("Bob Test", "+15005550002"), ("Cat Test", "+15005550003")]
LINK = "https://shop.example/go/%s-text"


@pytest.fixture
def phone(tmp_path, monkeypatch):
    monkeypatch.setattr(photo_video_api, "storage", lambda: tmp_path)
    monkeypatch.setattr(product_results, "safe_catalog", lambda: [("Book A", "a", False), ("Book B", "b", False)])
    monkeypatch.setattr(product_results, "counted_link", lambda store, *rest: LINK % store)
    app = FastAPI()
    app.include_router(text_out.router)
    app.dependency_overrides[pinterest_queue.owner] = lambda: None
    server = uvicorn.Server(uvicorn.Config(app, port=0, log_level="error"))
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(.02)
    base = "http://127.0.0.1:%d" % server.servers[0].sockets[0].getsockname()[1]
    text_out.add_contacts(text_out.Import(people=[{"name": n, "phone": p} for n, p in PEOPLE]))
    with sync_api.sync_playwright() as play:
        try:
            browser = play.chromium.launch()
        except sync_api.Error:
            pytest.skip("No browser here")
        context = browser.new_context(**play.devices["iPhone 13"])
        page = context.new_page()
        page.errors, page.opened, page.answers = [], [], [True]
        page.on("pageerror", lambda e: page.errors.append(str(e)))
        page.on("dialog", lambda d: d.accept() if page.answers[0] else d.dismiss())
        cdp = context.new_cdp_session(page)
        cdp.send("Page.enable")
        cdp.on("Page.frameRequestedNavigation", lambda e: page.opened.append(e["url"]))
        page.goto(base + "/textout")
        page.wait_for_selector("#list input")
        yield page
        assert page.errors == []
        browser.close()
    server.should_exit = True


def sent():
    return text_out.state()["sent"]


def pick(page, *names):
    for name in names:
        page.get_by_label(name).check()


def opened(page, count):
    for _ in range(100):
        if len(page.opened) >= count:
            break
        page.wait_for_timeout(20)
    assert len(page.opened) == count
    return page.opened[-1]


def test_opening_a_text_records_nothing_until_confirmed(phone):
    pick(phone, "Ann Test", "Bob Test")
    phone.tap("#next")
    link = opened(phone, 1)
    assert link.startswith("sms:+15005550001") and "Hi Ann!" in unquote(link) and LINK % "a" in unquote(link)
    phone.wait_for_timeout(700)                                   # the old page marked her after 300 ms
    assert sent() == {} and phone.inner_text("#askQ") == "Did you send the text to Ann Test?"
    phone.tap("#askNo")
    phone.wait_for_selector("#next")
    assert sent() == {} and phone.inner_text("#next") == "Text Ann Test"   # still pending
    phone.tap("#next")
    phone.tap("#askYes")
    phone.wait_for_selector("text=Text Bob Test")                 # straight on to the next person
    assert sent() == {"Book A": ["+15005550001"]}


def test_answer_belongs_to_the_product_it_was_opened_for(phone):
    pick(phone, "Ann Test")
    phone.tap("#next")
    phone.select_option("#product", "1")                          # changed before answering
    phone.reload()                                                # and the iPhone reloaded the page
    phone.wait_for_selector("#askYes")
    assert phone.inner_text("#askP") == "About: Book A" and phone.input_value("#product") == "1"
    phone.tap("#askYes")
    phone.wait_for_selector("#ask", state="hidden")
    assert sent() == {"Book A": ["+15005550001"]}
    assert "Texted: Book A" in phone.inner_text("#list") and "(0 texted, 3 to go)" in phone.inner_text("#product option:checked")
    assert phone.inner_text("#next") == "Text Ann Test"           # Book B is still open for her


def test_no_accidental_duplicates(phone):
    pick(phone, "Ann Test", "Bob Test")
    phone.locator("#send a", has_text="Text").first.tap()
    opened(phone, 1)
    phone.locator("#send a").last.dispatch_event("click")         # not answered yet: nothing else opens
    phone.locator("#batch").dispatch_event("click")
    phone.wait_for_timeout(200)
    assert len(phone.opened) == 1
    phone.tap("#askYes")
    phone.wait_for_selector("text=Text Bob Test")
    phone.answers[0] = False
    phone.locator("#send a", has_text="Again").dispatch_event("click")
    phone.wait_for_timeout(200)
    assert len(phone.opened) == 1 and phone.locator("#ask").is_hidden()


def test_batch_all_none_and_some(phone):
    pick(phone, "Ann Test", "Bob Test", "Cat Test")
    phone.locator("#batch").dispatch_event("click")
    url = urlsplit(opened(phone, 1))
    texts = json.loads(parse_qs(url.query)["text"][0])["texts"]
    assert url.scheme == "shortcuts" and [t["to"] for t in texts] == [p for _, p in PEOPLE]
    phone.select_option("#product", "1")
    phone.tap("#askNo")
    phone.wait_for_selector("#ask", state="hidden")
    assert sent() == {}
    phone.select_option("#product", "0")
    phone.locator("#batch").dispatch_event("click")
    phone.tap("#askSome summary")
    phone.locator("#askList label", has_text="Bob Test").tap()
    phone.tap("#askPart")
    phone.wait_for_selector("#ask", state="hidden")
    assert sent() == {"Book A": ["+15005550002"]}
    phone.locator("#batch").dispatch_event("click")               # the next batch leaves Bob out
    texts = json.loads(parse_qs(urlsplit(opened(phone, 3)).query)["text"][0])["texts"]
    assert [t["to"] for t in texts] == ["+15005550001", "+15005550003"]
    phone.tap("#askYes")
    phone.wait_for_selector("#dock", state="hidden")
    assert sorted(sent()["Book A"]) == [p for _, p in PEOPLE]


def test_people_who_said_stop_are_never_offered(phone):
    pick(phone, "Ann Test", "Bob Test")
    phone.locator("[data-stop='+15005550001']").tap()
    phone.wait_for_selector("text=Text Bob Test")
    assert "Ann Test" not in phone.inner_text("#list") and "Ann Test" not in phone.inner_text("#send")
    phone.select_option("#product", "1")
    assert "Ann Test" not in phone.inner_text("#list")
    phone.reload()
    phone.wait_for_selector("text=Text Bob Test")
    phone.select_option("#show", "stop")
    assert "Ann Test" in phone.inner_text("#list")
    phone.locator("[data-allow]").tap()
    phone.wait_for_selector("text=No one matches.")
    assert text_out.state()["stopped"] == []


def test_a_failed_save_keeps_asking_and_words_keep_their_link(phone):
    pick(phone, "Ann Test")
    phone.fill("#msg", "Hi {first}, my new book is out.")
    phone.tap("#addLink")
    assert phone.locator("#noLink").is_hidden() and phone.input_value("#msg").endswith("Get it here: {link}")
    phone.tap("#next")
    assert "Hi Ann, my new book is out." in unquote(opened(phone, 1)) and LINK % "a" in unquote(phone.opened[0])
    phone.route("**/text-out/sent", lambda route: route.abort())
    phone.tap("#askYes")
    phone.wait_for_selector("text=Not saved. Check your connection")
    assert sent() == {} and phone.locator("#ask").is_visible()
    phone.unroute("**/text-out/sent")
    phone.tap("#askYes")
    phone.wait_for_selector("#dock", state="hidden")
    assert sent() == {"Book A": ["+15005550001"]}
