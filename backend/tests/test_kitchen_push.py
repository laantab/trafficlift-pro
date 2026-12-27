"""The two-week kitchen push: 28 checked tips, two a day, shared on TikTok and Pinterest once each."""
import datetime
from contextlib import closing
from zoneinfo import ZoneInfo

import pytest

from backend import buffer_publisher, campaigns, growth_api, growth_plan as growth, growth_youtube, kitchen_push, scoreboard
from backend import photo_video_api as studio

ZONE = ZoneInfo("America/Los_Angeles")


@pytest.fixture
def site(tmp_path, monkeypatch):
    monkeypatch.setattr(studio, "storage", lambda: tmp_path)
    with closing(growth_youtube.database()) as db, db:
        scoreboard.tables(db)
        db.execute("INSERT INTO settings VALUES ('start','2026-11-26')")
        db.execute("INSERT INTO assignments VALUES ('2026-12-25',21,'before')")
        for day in [*range(31, 43), *growth.ready_tips.DAYS]:       # the product and added tips have all gone out
            db.execute("INSERT INTO shorts VALUES (?,?,?)", (day, "v%d" % day, "2026-12-20"))
    return tmp_path


def test_every_kitchen_tip_passes_the_plans_checks_and_has_a_link():
    tips = growth.kitchen_tips()
    assert len(tips) == 28 == ((kitchen_push.END - kitchen_push.START).days + 1) * 2
    old = growth.plan() + growth.product_tips()
    for field in ("topic", "hook"):
        assert len({t[field].casefold() for t in tips + old}) == len(tips) + len(old)
    for tip in tips:
        item = growth.stock_entry(tip["day"])
        assert [c for c in growth.review(item) if not c["ok"]] == [], tip["topic"]
        assert len(item["searches"]) == 4 and len(item["cover_text"]) <= 28
        assert item["scenes"][-1]["say"].endswith("for more kitchen tips.") != (tip["day"] in kitchen_push.NO_ENDING)
        if tip["day"] in kitchen_push.TESTED:
            assert "you" in item["scenes"][0]["say"].casefold(), "the first line is about the viewer"
        assert growth.link_note(tip["day"]).endswith(growth.DISCLOSURE)
        assert " I " not in " ".join(s["say"] for s in item["scenes"])     # never a personal trial


def test_two_different_tips_a_day_for_two_weeks_then_the_plan_carries_on(site):
    seen = []
    with closing(growth_youtube.database()) as db, db:
        for n in range(14):
            date = (kitchen_push.START + datetime.timedelta(days=n)).isoformat()
            pair = [scoreboard.pick(db, 30, date), scoreboard.second_pick(db, date)]
            assert pair == [scoreboard.pick(db, 30, date), scoreboard.second_pick(db, date)]    # never changes
            seen += pair
            db.executemany("INSERT INTO shorts VALUES (?,'v',?)", [(day, date) for day in pair])
        assert sorted(seen) == list(kitchen_push.DAYS)
        assert scoreboard.second_pick(db, "2027-01-09") is None
        assert scoreboard.pick(db, 30, "2027-01-09") <= 30


def test_second_video_waits_for_the_afternoon_and_the_dates(site, monkeypatch):
    made = []

    def start(day, job, lines=None):
        made.append(day)
        with closing(growth_api.database()) as db, db:
            db.execute("INSERT INTO videos VALUES (?,?,?,?,?)", (job, day, "failed", "[]", "2026-12-26T16:05"))
    monkeypatch.setattr(growth_api, "start_stock", start)
    monkeypatch.setattr(growth_api.stock_media, "configured", lambda: True)
    monkeypatch.setattr(growth_api, "today", lambda: datetime.date(2026, 12, 26))
    at = lambda d, h, m=12: datetime.datetime(2026, m, d, h, 5, tzinfo=ZONE)
    growth_api.make_second_video(at(25, 20))
    growth_api.make_second_video(at(26, 15))
    assert made == []
    for _ in range(4):
        growth_api.make_second_video(at(26, 16))
    assert len(made) == 2 and made[0] == made[1]        # a failed video gets one more try, no more


def test_tip_goes_to_tiktok_and_pinterest_once_with_the_disclosure(site, monkeypatch):
    monkeypatch.setenv("BUFFER_API_KEY", "x")
    monkeypatch.setattr(buffer_publisher, "start", lambda: None)
    monkeypatch.setattr(buffer_publisher, "channels", lambda fresh=False: ("org", [
        {"id": "t", "service": "tiktok"}, {"id": "x", "service": "twitter"},
        {"id": "p", "service": "pinterest", "metadata": {"boards": [
            {"serviceId": "1", "name": "Gift Ideas"}, {"serviceId": "2", "name": "Baking Tools & Kitchen Finds"}]}}]))
    night = datetime.datetime(2026, 12, 26, 0, 10, tzinfo=ZONE)
    day = kitchen_push.DAYS[0]
    assert buffer_publisher.after_tip(day, "job1", night) == ["TikTok", "Pinterest"]
    assert buffer_publisher.after_tip(day, "job1", night) == []
    assert buffer_publisher.after_tip(6, "job2", night) == []            # only the push tips
    with closing(buffer_publisher.database()) as db:
        rows = {r["service"]: dict(r) for r in db.execute("SELECT * FROM posts")}
    assert datetime.datetime.fromtimestamp(rows["tiktok"]["due"], ZONE).strftime("%H:%M") == "10:30"
    assert "http" not in rows["tiktok"]["text"] and growth.DISCLOSURE in rows["tiktok"]["text"]
    assert "Follow 4your Good Health" in rows["tiktok"]["text"]
    assert rows["pinterest"]["board"] == "2" and rows["pinterest"]["url"] == growth.LINKS[day]
    assert growth.DISCLOSURE in rows["pinterest"]["text"]
    afternoon = night.replace(hour=16)
    assert buffer_publisher.tip_share_time(afternoon) == afternoon.timestamp()


def test_the_day_we_met_openings_run_only_in_season():
    paper = {"name": "What Happened on the Day I Was Born", "feature": "f", "affiliate": False, "destination": "https://a.b/c"}
    lines = ["h", "f", "m", "To get it, tap my name."]
    before, _ = campaigns.with_next_up(paper, lines, [], datetime.date(2027, 1, 1))
    assert "day we met" not in str(before).casefold()
    used = []
    for _ in campaigns.DAY_WE_MET:
        new, out = campaigns.with_next_up(paper, lines, used, datetime.date(2027, 1, 2))
        assert out[0] not in used and "The Day We Met" in out[1] and new["next_up"]
        used.append(out[0])
    assert campaigns.day_we_met(paper, used, datetime.date(2027, 1, 20)) is None
    assert campaigns.day_we_met({"name": "Comic Book Creator"}, [], datetime.date(2027, 1, 20)) is None


def test_half_the_tips_drop_the_follow_line_spread_over_the_products():
    assert len(kitchen_push.NO_ENDING) == 14 and set(kitchen_push.NO_ENDING) <= set(kitchen_push.TESTED)
    assert len(kitchen_push.TESTED) == 28
    kinds = {}
    for day, product, *_ in kitchen_push._TIPS:
        if day in kitchen_push.TESTED:
            kinds.setdefault(product, []).append(day in kitchen_push.NO_ENDING)
    assert all(set(found) == {True, False} for found in kinds.values())
    # Only these tips may skip the invitation. Every other script still needs it.
    item = growth.stock_entry(kitchen_push.DAYS[0])
    assert not growth.ready(item, [*[s["say"] for s in item["scenes"][:3]], "Cook them from frozen."])


def test_the_two_endings_are_compared_once_videos_have_had_two_days(site):
    now = datetime.datetime.now()
    with closing(growth_youtube.database()) as db, db:
        rows = [(45, 300, 5), (46, 100, 5), (47, 50, 5), (48, 9000, 0), (6, 7000, 9)]   # 48 is new, 6 is not a push tip
        for day, views, age in rows:
            db.execute("INSERT INTO shorts VALUES (?,?,?)", (day, "v", (now - datetime.timedelta(days=age)).isoformat()))
            db.execute("INSERT INTO metrics VALUES (?,?,0,'')", (day, views))
        assert scoreboard.ending_test(db) == {"follow": {"videos": 1, "average": 50}, "none": {"videos": 2, "average": 200}}
    assert any("50 views a video with the follow line (1 made), 200 without it (2 made)" in line
               for line in scoreboard.report_lines())
