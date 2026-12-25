"""The daily auto-blog: one attempt a day, publishes only a draft that passes every check."""
import datetime
from contextlib import closing

import pytest

from backend import auto_blog, blog_assistant as assistant, blog_writer as blog, pilot_budget as budget
from backend.tests.test_blog_writer import draft, Site

MORNING = datetime.datetime(2026, 12, 20, 6, 30, tzinfo=auto_blog.ZONE)


@pytest.fixture
def ready(tmp_path, monkeypatch):
    monkeypatch.setenv("TRAFFICLIFT_FREE_VIDEO", "1")
    monkeypatch.delenv("TRAFFICLIFT_HOSTED_VIDEO", raising=False)
    monkeypatch.setattr(budget.studio, "storage", lambda: tmp_path)
    monkeypatch.setattr(budget.time, "time", lambda: budget.START + 100)
    monkeypatch.setenv("OPENAI_API_KEY", "test")
    monkeypatch.setenv("TAVILY_API_KEY", "test")
    monkeypatch.setenv("TRAFFICLIFT_WEBSITE_KEY", "key")
    with budget.database() as db:
        db.execute("INSERT INTO policy VALUES(1,1)")
    monkeypatch.setattr(blog, "picture_address", lambda n: blog.SITE + "/wp-content/uploads/2026/12/family.jpg")
    monkeypatch.setattr(assistant, "internal_links", lambda *args: [{"title": "School", "url": blog.SITE + "/tell-school-child-bullied-group-chat/"}])
    monkeypatch.setattr(assistant.pdf_ideas, "search", lambda q: [
        {"title": "One", "url": "https://example.org/one", "snippet": "a"},
        {"title": "Two", "url": "https://example.org/two", "snippet": "b"}])
    monkeypatch.setattr(auto_blog, "pictures", lambda q: [7, 8])
    site = Site()
    monkeypatch.setattr(blog.requests, "post", site)
    return site


def writer(monkeypatch, calls):
    def write(context):
        with closing(blog.database()) as db:
            row = blog.find(db, 2)
        calls.append(context)
        return blog.Draft(**draft(row["link"], '<p>See <a href="https://example.org/one">source one</a>.</p>'))
    monkeypatch.setattr(assistant, "write_article", write)


def test_publishes_next_topic_once_a_day(ready, monkeypatch):
    calls = []
    writer(monkeypatch, calls)
    assert auto_blog.tick(MORNING) == "published"
    with closing(blog.database()) as db:
        assert blog.find(db, 2)["status"] == "published"
    assert auto_blog.tick(MORNING + datetime.timedelta(hours=1)) is None      # once a day
    assert len(calls) == 1 and len(ready.calls) == 1
    assert "Published" in auto_blog.report_lines()[1]


def test_waits_before_run_time_and_when_switched_off(ready, monkeypatch):
    monkeypatch.setattr(assistant, "write_article", lambda c: pytest.fail("no writing"))
    assert auto_blog.tick(MORNING.replace(hour=5)) is None
    with closing(auto_blog.database()) as db, db:
        db.execute("INSERT INTO auto_blog_settings VALUES ('on','0')")
    assert auto_blog.tick(MORNING) is None


def test_failed_draft_is_not_published_or_retried(ready, monkeypatch):
    calls = []
    def bad(context):
        calls.append(context)
        with closing(blog.database()) as db:
            row = blog.find(db, 2)
        data = draft(row["link"])          # no source cited: fails the quality report
        return blog.Draft(**data)
    monkeypatch.setattr(assistant, "write_article", bad)
    assert auto_blog.tick(MORNING) == "needs you"
    with closing(blog.database()) as db:
        assert blog.find(db, 2)["status"] == "to write"
    assert ready.calls == []
    # A weak draft gets one more try; after a second stop it moves on instead of paying again.
    with closing(auto_blog.database()) as db:
        assert auto_blog.next_topic(db)["n"] == 2
    with closing(assistant.database()) as db, db:
        db.execute("INSERT INTO drafts VALUES('again',2,'needs_attention','{}')")
    with closing(auto_blog.database()) as db:
        assert auto_blog.next_topic(db)["n"] != 2


def test_health_topics_are_skipped_and_no_pictures_means_no_paid_call(ready, monkeypatch):
    with closing(auto_blog.database()) as db:
        assert all(not assistant.BLOCKED.search(row["question"]) or row["n"] != auto_blog.next_topic(db)["n"]
                   for row in db.execute("SELECT * FROM blog_posts"))
    monkeypatch.setattr(auto_blog, "pictures", lambda q: None)
    monkeypatch.setattr(assistant, "write_article", lambda c: pytest.fail("no writing"))
    assert auto_blog.tick(MORNING) == "needs you"


def test_keeps_writing_allowance_for_pdf_guides(ready, monkeypatch):
    for _ in range((budget.LIMITS["writing"] - auto_blog.KEEP_CENTS) // 100):
        budget.reserve("writing", 100, "pdf-guide")
    monkeypatch.setattr(assistant, "write_article", lambda c: pytest.fail("no writing"))
    assert auto_blog.tick(MORNING) == "waiting"


def test_stopped_topic_gets_one_more_try(tmp_path, monkeypatch):
    from contextlib import closing
    from backend import blog_assistant as a, auto_blog
    monkeypatch.setattr(a, "database", lambda: __import__("sqlite3").connect(tmp_path / "d.sqlite"))
    with closing(a.database()) as db, db:
        db.execute("CREATE TABLE drafts(id TEXT, n INT, state TEXT, payload TEXT)")
        db.execute("INSERT INTO drafts VALUES('a',2,'needs_attention','{}')")
        db.execute("INSERT INTO drafts VALUES('b',3,'review','{}')")
    assert auto_blog.tried() == {3}
    with closing(a.database()) as db, db:
        db.execute("INSERT INTO drafts VALUES('c',2,'needs_attention','{}')")
    assert auto_blog.tried() == {2, 3}


def test_link_preflight_stop_is_not_reported_as_a_saved_draft(ready, monkeypatch):
    monkeypatch.setattr(assistant, "internal_links", lambda *args: [])
    monkeypatch.setattr(assistant, "write_article", lambda c: pytest.fail("no writing when preflight stops"))
    assert auto_blog.tick(MORNING) == "needs you"
    assert "Stopped before a complete draft" in auto_blog.report_lines()[1]
    assert ready.calls == []
