"""Comment auto-answer: only simple buy/thank-you comments get an answer; the rest go to the owner."""
from contextlib import closing

import pytest

from backend import comment_replies as cr

DESC = "Get it here https://keepitrealnow.com/go/comic-book and more."


def test_decide():
    assert cr.decide("How much is this?", DESC) == ("reply", "Thanks for asking! You can find it here: https://keepitrealnow.com/go/comic-book")
    assert cr.decide("Where can I buy it", "Buy https://amzn.to/abc")[1].endswith("(As an Amazon Associate, I earn from qualifying purchases.)")
    assert cr.decide("Love this! 🔥", DESC)[0] == "reply"
    assert cr.decide("Is this safe for my son with allergies?", DESC) == ("owner", None)
    assert cr.decide("This is a scam, I want a refund", DESC) == ("owner", None)
    assert cr.decide("Does it come in blue?", DESC) == ("owner", None)
    assert cr.decide("check out my channel https://spam.example", DESC) == ("owner", None)
    assert cr.decide("ok", DESC) == ("skip", None)
    assert cr.decide("Link?", "no links here")[1].endswith("https://keepitrealnow.com/")


@pytest.fixture
def db(tmp_path, monkeypatch):
    from backend import campaign_api
    monkeypatch.setattr(campaign_api, "root", lambda: tmp_path)
    with closing(cr.database()) as connection, connection:
        yield connection


def test_handle_answers_once_and_respects_permission_and_daily_cap(db):
    sent = []
    assert cr.handle(db, "youtube", "c1", "Ann", "How much?", "v", DESC, True, sent.append) == "replied"
    assert cr.handle(db, "youtube", "c1", "Ann", "How much?", "v", DESC, True, sent.append) is None
    assert cr.handle(db, "youtube", "c2", "Bo", "How much?", "v", DESC, False, sent.append) == "owner"
    assert len(sent) == 1
    for n in range(cr.MAX_A_DAY):
        cr.handle(db, "youtube", "x%d" % n, "A", "price?", "v", DESC, True, sent.append)
    assert cr.handle(db, "youtube", "late", "A", "price?", "v", DESC, True, sent.append) == "owner"
    assert len(sent) == cr.MAX_A_DAY


def test_failed_send_goes_to_owner(db):
    def boom(_):
        raise RuntimeError()
    assert cr.handle(db, "facebook", "f1", "C", "Where can I get one?", "p", DESC, True, boom) == "owner"


def test_youtube_run_reads_and_answers(db, monkeypatch):
    from backend import youtube_publisher as yt
    import datetime
    now = datetime.datetime.now(datetime.timezone.utc).isoformat().replace("+00:00", "Z")
    connection = {"channel_id": "ME", "access_token": "t", "scopes": cr.YT_REPLY_SCOPE}
    monkeypatch.setattr(yt, "credentials", lambda slot="owner", grant_id=None: connection if slot == "owner" else {})
    def api_get(resource, conn, **params):
        if resource == "videos":
            return {"items": [{"snippet": {"description": DESC}}]}
        def thread(i, text, author="X", replies=0):
            return {"id": i, "snippet": {"videoId": "v1", "totalReplyCount": replies, "canReply": True, "topLevelComment": {
                "snippet": {"publishedAt": now, "authorChannelId": {"value": author}, "authorDisplayName": author, "textOriginal": text}}}}
        return {"items": [thread("t1", "How much is it?"), thread("t2", "my own", "ME"), thread("t3", "price?", replies=1),
                          thread("t4", "Is it good for kids under 3?")]}
    posts = []
    monkeypatch.setattr(yt, "api_get", api_get)
    monkeypatch.setattr(yt, "call", lambda method, url, **kw: posts.append(kw["json"]) or type("R", (), {"status_code": 200, "json": lambda self: {}})())
    cr.youtube_run(db)
    assert [p["snippet"]["parentId"] for p in posts] == ["t1"]
    assert {r["id"]: r["action"] for r in db.execute("SELECT id, action FROM comments")} == {"t1": "replied", "t4": "owner"}
