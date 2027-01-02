"""Finished videos the owner added to the rotation go out as they are, in turn, once each."""
import datetime
from contextlib import closing
from zoneinfo import ZoneInfo

import pytest

from backend import buffer_publisher, campaign_editor, growth_api, growth_plan as growth, growth_youtube, kitchen_push, ready_tips, scoreboard
from backend import photo_video_api as studio

ZONE = ZoneInfo("America/Los_Angeles")


@pytest.fixture
def site(tmp_path, monkeypatch):
    monkeypatch.setattr(studio, "storage", lambda: tmp_path)
    monkeypatch.setattr(growth_api.stock_media, "configured", lambda: True)
    monkeypatch.setattr(campaign_editor, "verified", lambda folder, kind: True)
    with closing(growth_youtube.database()) as db, db:
        scoreboard.tables(db)
        db.execute("INSERT INTO settings VALUES ('start','2026-11-26')")
        db.execute("INSERT INTO assignments VALUES ('2026-12-26',43,'before')")
        for job in ready_tips.JOBS.values():
            db.execute("INSERT INTO videos VALUES (?,NULL,'ready','[]','2026-12-26T17:00')", (job,))
    return tmp_path


def test_the_four_go_out_first_two_a_day_and_nothing_is_rendered(site, monkeypatch):
    sent, made = [], []

    def hand_off(day, job):
        sent.append((day, job))
        with closing(growth_api.database()) as db, db:
            assert db.execute("SELECT day FROM videos WHERE id=?", (job,)).fetchone()[0] == day
            db.execute("INSERT INTO shorts VALUES (?,?,?)", (day, job, "2026-12-27"))
    monkeypatch.setattr(growth_api, "hand_off", hand_off)
    monkeypatch.setattr(growth_api, "start_stock", lambda day, job, lines=None: made.append(day))
    for date in (27, 28):
        monkeypatch.setattr(growth_api, "today", lambda date=date: datetime.date(2026, 12, date))
        for hour in (0, 1, 15, 16, 17):
            growth_api.make_todays_video()
            growth_api.make_second_video(datetime.datetime(2026, 12, date, hour, 5, tzinfo=ZONE))
    assert sent == list(ready_tips.JOBS.items()) and made == []
    monkeypatch.setattr(growth_api, "today", lambda: datetime.date(2026, 12, 29))
    growth_api.make_todays_video()
    assert made == [43]                                  # then the kitchen push carries on


def test_tips_left_after_the_push_still_go_out(site):
    with closing(growth_youtube.database()) as db, db:
        days = []
        for n in range(19):
            date = datetime.date(2026, 12, 27) + datetime.timedelta(days=n)
            days.append(scoreboard.pick(db, 30, date.isoformat()))
            if kitchen_push.on(date):
                days.append(scoreboard.second_pick(db, date.isoformat()))
            db.executemany("INSERT OR IGNORE INTO shorts VALUES (?,'v',?)", [(day, date.isoformat()) for day in days])
    assert set(days) >= set(ready_tips.DAYS) | set(kitchen_push.DAYS)


def test_captions_and_links(site, monkeypatch):
    monkeypatch.setattr(growth, "product_link", lambda day: ("https://www.amazon.com/dp/B000000000?tag=keepitreal039-20", True))
    monkeypatch.setenv("BUFFER_API_KEY", "x")
    monkeypatch.setattr(buffer_publisher, "start", lambda: None)
    monkeypatch.setattr(buffer_publisher, "channels", lambda fresh=False: ("org", [
        {"id": "t", "service": "tiktok"}, {"id": "x", "service": "twitter"},
        {"id": "p", "service": "pinterest", "metadata": {"boards": [
            {"serviceId": "1", "name": "Parenting Help"}, {"serviceId": "2", "name": "Kitchen Finds"}]}}]))
    for day, job in ready_tips.JOBS.items():
        item = growth.stock_entry(day)
        assert {c["check"] for c in growth.review(item) if not c["ok"]} <= {"Ending invites, without bait"}
        assert len(item["caption"]) <= 150 and 3 <= len(item["hashtags"]) <= 5
        assert buffer_publisher.after_tip(day, job) == ["TikTok", "Pinterest"]
        assert buffer_publisher.after_tip(day, job) == []
    with closing(buffer_publisher.database()) as db:
        rows = {(r["identifier"], r["service"]): dict(r) for r in db.execute("SELECT * FROM posts")}
    for day, job in ready_tips.JOBS.items():
        for service in ("tiktok", "pinterest"):
            row = rows[(job, service)]
            assert (growth.DISCLOSURE in row["text"]) == (day != 72)
            assert "kitchen tips." not in row["text"]
        assert "http" not in rows[(job, "tiktok")]["text"]
    pin = lambda day: rows[(ready_tips.JOBS[day], "pinterest")]
    assert pin(74)["board"] == "1" and pin(71)["board"] == "2"
    assert pin(71)["url"] == growth.LINKS[71] and pin(72)["url"] == growth.SHOP_URL
    assert growth.link_note(72) == ""


def test_a_missing_video_sends_nothing(site, monkeypatch):
    monkeypatch.setattr(campaign_editor, "verified", lambda folder, kind: False)
    monkeypatch.setattr(growth_api, "hand_off", lambda *a: pytest.fail("sent"))
    assert growth_api.send_finished(71) is True
    assert growth_api.send_finished(44) is False


def test_a_missed_tip_gets_one_more_turn_and_an_older_failure_does_not_stop_it(site, monkeypatch):
    with closing(growth_api.database()) as db, db:
        db.execute("INSERT INTO assignments VALUES ('2026-12-26 second',44,'before')")
        for n in (1, 2):
            db.execute("INSERT INTO videos VALUES (?,44,'held','[]','2026-12-26T16:10')", ("old%d" % n,))
        db.executemany("INSERT INTO shorts VALUES (?,'v','2026-12-28')", [(day,) for day in ready_tips.DAYS])
        assert not {43, 44} & {row["day"] for row in scoreboard.ranked(db, date="2026-12-26")}     # not again the same day
        assert scoreboard.pick(db, 30, "2026-12-29") == 43
        assert scoreboard.second_pick(db, "2026-12-29") == 44
        assert scoreboard.pick(db, 30, "2026-12-30") == 45                # two turns are enough
        db.execute("DELETE FROM assignments WHERE date='2026-12-30'")
    made = []
    monkeypatch.setattr(growth_api, "today", lambda: datetime.date(2026, 12, 29))
    monkeypatch.setattr(growth_api, "start_stock", lambda day, job, lines=None: made.append(day))
    growth_api.make_todays_video()
    growth_api.make_second_video(datetime.datetime(2026, 12, 29, 16, 5, tzinfo=ZONE))
    assert made == [43, 44]


def test_a_first_tip_cut_off_by_a_restart_gets_one_more_try(site, monkeypatch):
    made = []

    def start(day, job, lines=None):
        made.append(day)
        with closing(growth_api.database()) as db, db:
            db.execute("INSERT INTO videos VALUES (?,?,'failed','[]','2026-12-29T08:01')", (job, day))
    monkeypatch.setattr(growth_api, "start_stock", start)
    monkeypatch.setattr(growth_api, "today", lambda: datetime.date(2026, 12, 29))
    with closing(growth_youtube.database()) as db, db:
        db.execute("INSERT INTO assignments VALUES ('2026-12-29',43,'test')")
    for _ in range(4):
        growth_api.make_todays_video()
    assert made == [43, 43]
