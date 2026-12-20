"""Trending Now ranks this month's busy posts, keeps them six hours and sends picks to PDF Ideas. No network."""
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend import pdf_ideas, trending


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("TRAFFICLIFT_VIDEO_DIR", str(tmp_path))
    monkeypatch.setattr(trending.studio, "video_guard", lambda request: None)
    app = FastAPI()
    app.include_router(trending.router)
    return TestClient(app)


class Reply:
    def __init__(self, status, body):
        self.status_code, self.body = status, body

    def json(self):
        return self.body


def reddit_body(now):
    post = lambda title, score, comments, age, **extra: {"data": dict(
        title=title, score=score, num_comments=comments, created_utc=now - age, subreddit="Parenting",
        permalink="/r/Parenting/comments/abc/x/", **extra)}
    return {"data": {"children": [
        post("How do I get my 9 year old to read?", 900, 300, 3 * 86400),
        post("Small win today", 50, 2, 86400),
        post("Old thread", 9999, 999, 40 * 86400),
        post("Spicy", 999, 99, 86400, over_18=True),
    ]}}


def test_month_only_ranked_and_cached(client, monkeypatch):
    calls = []
    now = time.time()

    def fake_get(url, **kwargs):
        calls.append(url)
        return Reply(200, reddit_body(now))

    monkeypatch.setattr(trending.requests, "get", fake_get)
    monkeypatch.setattr(trending, "youtube", lambda topic: None)
    result = client.post("/api/v1/trending", json={"topic": "getting my kid to read"}).json()
    titles = [item["title"] for item in result["items"]]
    assert titles == ["How do I get my 9 year old to read?", "Small win today"]
    assert result["items"][0]["question"] and result["items"][0]["heat"] > result["items"][1]["heat"]
    assert result["sources"] == {"Reddit": True, "YouTube": False}
    client.post("/api/v1/trending", json={"topic": "Getting my kid  to read"})
    assert len(calls) == 1  # kept for six hours


def test_no_source_answers_is_a_clear_error(client, monkeypatch):
    monkeypatch.setattr(trending, "reddit", lambda topic: None)
    monkeypatch.setattr(trending, "youtube", lambda topic: None)
    response = client.post("/api/v1/trending", json={"topic": "pets"})
    assert response.status_code == 502 and "try again" in response.json()["detail"]


def test_pick_goes_to_pdf_ideas_once(client):
    pick = {"topic": "reading", "title": "How do I get my 9 year old to read?",
            "url": "https://www.reddit.com/r/Parenting/comments/abc/x/", "proof": "900 upvotes · 300 comments"}
    assert client.post("/api/v1/trending/to-pdf-ideas", json=pick).json() == {"saved": True, "already": False}
    assert client.post("/api/v1/trending/to-pdf-ideas", json=pick).json()["already"] is True
    with pdf_ideas.database() as db:
        row = db.execute("SELECT status, proof FROM pdf_ideas").fetchone()
    assert row["status"] == "saved" and "Trending this month on Reddit" in row["proof"]


def test_other_sites_are_refused(client):
    pick = {"topic": "x", "title": "Some title here", "url": "https://evil.example/x"}
    assert client.post("/api/v1/trending/to-pdf-ideas", json=pick).status_code == 422


def test_off_topic_titles_are_dropped():
    assert trending.on_topic("getting my kid to read", "These Parents Found a Clever Way to Get Their Kids to Read")
    assert not trending.on_topic("getting my kid to read", "Rocky Relationships | Reading Reddit Stories")


def test_reddit_blocked_falls_back_to_search(monkeypatch):
    monkeypatch.setattr(trending.requests, "get", lambda *a, **k: Reply(403, {}))
    monkeypatch.setattr(trending.pdf_ideas, "search_key", lambda: "k")
    monkeypatch.setattr(trending.requests, "post", lambda *a, **k: Reply(200, {"results": [
        {"url": "https://www.reddit.com/r/Parenting/comments/abc/how_do_i/", "title": "How do I get my kid to read more? : r/Parenting", "score": 0.9},
        {"url": "https://www.reddit.com/r/funny/comments/xyz/cat/", "title": "Look at my cat", "score": 0.9}]}))
    found = trending.reddit("getting my kid to read")
    assert [item["title"] for item in found] == ["How do I get my kid to read more?"]


def test_breakout_is_measured_against_the_channels_usual():
    usual = trending.usual_views([{"id": "a", "statistics": {"viewCount": "1000", "videoCount": "10"}},
                                  {"id": "b", "statistics": {"viewCount": "0", "videoCount": "0"}}])
    assert usual == {"a": 100.0}


def test_why_it_works_needs_gemini_then_answers(client, monkeypatch):
    ask = {"topic": "getting my kid to read", "title": "Stop doing this when your kid reads", "where": "Parenting"}
    from backend import gemini_media
    monkeypatch.setattr(gemini_media, "key", lambda: "")
    assert client.post("/api/v1/trending/why", json=ask).status_code == 503
    monkeypatch.setattr(gemini_media, "key", lambda: "k")
    text = '{"pattern": "Mistake you are making", "formula": "Name a habit. Say it backfires.", "opening": "You might be making reading harder for your kid without knowing it, so what should you do?"}'
    monkeypatch.setattr(trending.requests, "post", lambda *a, **k: Reply(200, {"candidates": [{"content": {"parts": [{"text": text}]}}]}))
    answer = client.post("/api/v1/trending/why", json=ask).json()
    assert answer["pattern"] == "Mistake you are making" and answer["opening"].startswith("You")
    monkeypatch.setattr(trending.requests, "post", lambda *a, **k: Reply(200, {"candidates": []}))
    assert client.post("/api/v1/trending/why", json=ask).status_code == 502
