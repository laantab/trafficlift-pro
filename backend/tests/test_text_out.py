import pathlib
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend import photo_video_api, pinterest_queue, text_out


def client(tmp_path, monkeypatch):
    monkeypatch.setattr(photo_video_api, "storage", lambda: pathlib.Path(tmp_path))
    app = FastAPI()
    app.include_router(text_out.router)
    app.dependency_overrides[pinterest_queue.owner] = lambda: None
    return TestClient(app)


def test_phone_numbers_are_cleaned():
    assert text_out.phone_number("(916) 555-1234") == "+19165551234"
    assert text_out.phone_number("1-916-555-1234") == "+19165551234"
    assert text_out.phone_number("+44 20 7946 0958") == "+442079460958"
    assert text_out.phone_number("555-1234") is None


def test_list_skips_duplicates_and_remembers_who_got_what(tmp_path, monkeypatch):
    c = client(tmp_path, monkeypatch)
    r = c.post("/api/v1/text-out/contacts", json={"people": [
        {"name": "Jane Smith", "phone": "916-555-1234"}, {"name": "Jane", "phone": "9165551234"}, {"name": "x", "phone": "12"}]}).json()
    assert r == {"added": 1, "duplicates": 1, "unusable": 1}
    c.post("/api/v1/text-out/sent", json={"product": "Book", "phones": ["+19165551234"]})
    state = c.get("/api/v1/text-out").json()
    assert state["contacts"] == [{"phone": "+19165551234", "name": "Jane Smith"}]
    assert state["sent"] == {"Book": ["+19165551234"]}
    c.delete("/api/v1/text-out/contacts/+19165551234")
    assert c.get("/api/v1/text-out").json()["sent"] == {}


def test_book_has_ready_words_and_others_get_a_counted_link():
    assert "amazon.com/dp/B0HWZNXDS1" in text_out.starter("The AI Economic Shift")
    assert "{link}" in text_out.starter("Some Product")


def test_marks_can_be_taken_back(tmp_path, monkeypatch):
    c = client(tmp_path, monkeypatch)
    c.post("/api/v1/text-out/sent", json={"product": "Book", "phones": ["+19165551234", "+19165550000"]})
    c.request("DELETE", "/api/v1/text-out/sent", json={"product": "Book", "phones": ["+19165551234"]})
    assert c.get("/api/v1/text-out").json()["sent"] == {"Book": ["+19165550000"]}


def test_a_stop_is_kept_even_when_contacts_are_added_again(tmp_path, monkeypatch):
    c = client(tmp_path, monkeypatch)
    jane = {"people": [{"name": "Jane", "phone": "9165551234"}]}
    c.post("/api/v1/text-out/contacts", json=jane)
    c.post("/api/v1/text-out/stop", json={"phone": "+19165551234", "stop": True})
    c.delete("/api/v1/text-out/contacts/+19165551234")
    c.post("/api/v1/text-out/contacts", json=jane)
    assert c.get("/api/v1/text-out").json()["stopped"] == ["+19165551234"]
    c.post("/api/v1/text-out/stop", json={"phone": "+19165551234", "stop": False})
    assert c.get("/api/v1/text-out").json()["stopped"] == []
    assert c.post("/api/v1/text-out/stop", json={"phone": "12", "stop": True}).status_code == 422


def test_no_amazon_commission_link_goes_into_a_text(tmp_path, monkeypatch):
    from backend import product_results
    tagged = "https://www.amazon.com/dp/B0HT84WN6B?tag=me-20"
    monkeypatch.setattr(product_results, "safe_catalog", lambda: [("Book", tagged, True)])
    monkeypatch.setattr(product_results, "counted_link", lambda store, *rest: store)
    c = client(tmp_path, monkeypatch)
    c.put("/api/v1/text-out/message", json={"product": "Book", "text": "See %s now" % tagged})
    book = c.get("/api/v1/text-out").json()["products"][0]
    assert book["link"] == "https://www.amazon.com/dp/B0HT84WN6B"
    assert book["text"] == "See https://www.amazon.com/dp/B0HT84WN6B now"
    for other in ("https://shop.example/x?tag=a", "https://www.amazon.com/s?k=lamp"):
        assert text_out.plain_amazon(other) == other
