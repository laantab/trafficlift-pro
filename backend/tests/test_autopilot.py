import json
import zipfile
from datetime import datetime, timezone

from backend import autopilot, campaign_api, campaign_editor, campaigns, facebook_publisher as fb, hook_check, pinterest_queue as pins, viral_hooks


def ready(job):
    """Stand in for a rendered, editor-approved campaign."""
    folder = campaign_api.root()/job
    (folder/"video.mp4").write_bytes(b"approved video")
    with zipfile.ZipFile(folder/"campaign.zip", "w") as archive:
        archive.writestr("cover-frame.jpg", b"cover")
        archive.writestr("facebook-reels.txt", "A memory for Christmas.\n"+campaign_api.HOLIDAY["destination"])
    campaign_editor.receipt(folder, 10, 4)
    with campaign_api.database() as db:
        db.execute("UPDATE jobs SET status='ready' WHERE id=?", (job,))


def setup(tmp_path, monkeypatch):
    monkeypatch.setenv("TRAFFICLIFT_VIDEO_DIR", str(tmp_path))
    monkeypatch.delenv("TRAFFICLIFT_HOSTED_VIDEO", raising=False)
    monkeypatch.setattr(autopilot, "start", lambda: None)
    monkeypatch.setattr(pins, "boards", lambda: [{"id": "123", "name": "Books"}])
    monkeypatch.setattr(campaign_api, "build", lambda *a, **k: campaign_api.render_lock.release())


def test_one_video_a_day_then_pause_when_editor_holds(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch)
    early = datetime(2026, 11, 26, 16, 30, tzinfo=timezone.utc)   # 8:30 AM Pacific
    rows = autopilot.save(autopilot.Plan(product="holiday", board="123", time="09:00", zone="America/Los_Angeles", enabled=True), now=early)
    assert rows[0]["enabled"] and rows[0]["board_name"] == "Books" and rows[0]["time"] == "09:00"
    due = datetime(2026, 11, 26, 17, 1, tzinfo=timezone.utc)      # 9:01 AM Pacific
    autopilot.tick(early)
    with campaign_api.database() as db:
        assert not db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
    autopilot.tick(due)
    autopilot.tick(due)   # still rendering: no second video
    with campaign_api.database() as db:
        jobs = [r[0] for r in db.execute("SELECT id FROM jobs")]
    assert len(jobs) == 1
    ready(jobs[0])
    monkeypatch.setattr(pins.time, "time", lambda: due.timestamp())
    autopilot.tick(due)
    with pins.database() as db:
        queued = db.execute("SELECT campaign,board,state FROM pins").fetchall()
    assert [tuple(r) for r in queued] == [(jobs[0], "123", "scheduled")]
    autopilot.tick(datetime(2026, 11, 26, 23, 0, tzinfo=timezone.utc))   # same day: nothing new
    with campaign_api.database() as db:
        assert db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 1
    autopilot.tick(datetime(2026, 11, 27, 17, 1, tzinfo=timezone.utc))   # next day
    with campaign_api.database() as db:
        second = [r[0] for r in db.execute("SELECT id FROM jobs") if r[0] != jobs[0]]
        db.execute("UPDATE jobs SET status='held' WHERE id=?", (second[0],))
    autopilot.tick(datetime(2026, 11, 27, 17, 2, tzinfo=timezone.utc))
    plan = autopilot.plans()[0]
    assert not plan["enabled"] and "video editor" in plan["note"]
    with pins.database() as db:
        assert db.execute("SELECT COUNT(*) FROM pins").fetchone()[0] == 1


def test_autopilot_reuses_oldest_opening_but_manual_does_not(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch)
    from uuid import uuid4
    import pytest
    from fastapi import HTTPException
    for _ in range(3):
        campaign_api.launch("holiday", uuid4().hex)
        with campaign_api.database() as db:
            db.execute("UPDATE jobs SET status='ready'")
    with pytest.raises(HTTPException):
        campaign_api.launch("holiday", uuid4().hex)
    campaign_api.launch("holiday", "f"*32, rotate=True)
    with campaign_api.database() as db:
        assert db.execute("SELECT variant FROM jobs WHERE id=?", ("f"*32,)).fetchone()[0] == 0


def test_openings_fit_the_editor_and_ai_hooks_are_screened(monkeypatch):
    product = {"name": "Comic Book Creator", "destination": "https://keepitrealnow.com/#comic-book-creator",
               "feature": "A personalized comic book starring your child", "prompt": "", "affiliate": False}
    assert len(set(campaigns.PRODUCT_HOOKS)) == len(campaigns.PRODUCT_HOOKS) >= 12
    for index in range(len(campaigns.PRODUCT_HOOKS)):
        lines = campaigns.plan(product, index)
        campaign_editor.check_copy(product, lines, campaigns.posts(product, lines))
        short = campaigns.shorts_package(product, lines)
        # A buyer opening brings its own title: short enough for a phone, with a number or a date, sharing no
        # cover words, and still matched back to its product without carrying the product's name.
        assert len(short["title"]) <= 50 and 1 <= len(short["cover_text"].split()) <= 3
        assert any(ch.isdigit() for ch in short["title"]) and short["title"] == campaigns.BUYER_TITLES[lines[0]]
        assert campaigns.titled_product(short["title"]) == "comic book creator"
        assert campaigns.about("Comic Book Creator", short["title"]) and not campaigns.about("Orbit Lamp", short["title"])
    openings = {campaigns.plan(product, index)[0] for index in range(len(campaigns.PRODUCT_HOOKS))}
    assert len(openings) == len(campaigns.PRODUCT_HOOKS) and not any("Comic Book Creator" in hook for hook in openings)
    plain = {**product, "name": "Orbit Lamp"}              # a product with no openings of its own keeps the general ones
    assert campaigns.plan(plain, 3)[0] == "Most people have never seen Orbit Lamp like this."
    assert campaigns.shorts_package(plain, campaigns.plan(plain, 3))["title"] == "Most people have never seen Orbit Lamp like this."
    for name, written in campaigns.BUYER_OPENINGS.items():
        assert len(written) == len(campaigns.PRODUCT_HOOKS) == len({hook for hook, _ in written})
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    assert viral_hooks.write(product) is None
    monkeypatch.setenv("OPENAI_API_KEY", "test")
    monkeypatch.setattr(viral_hooks, "ask", lambda prompt: json.dumps({"hook": "What if your kid was the hero?", "cover": "Meet the hero"}))
    assert viral_hooks.write(product) == {"hook": "What if your kid was the hero?", "cover": "Meet the hero", "title": "",
                                          "score": hook_check.hook_score("What if your kid was the hero?")}
    assert viral_hooks.write(product, ["what if your kid was the hero?"]) is None
    assert campaigns.shorts_package({**product, "cover_text": "Meet the hero"}, ["What if your kid was the hero?", "a", "b", "c"])["cover_text"] == "Meet the hero"
    for bad in ["Guaranteed to be the best gift", "Save 50% today on this", "See https://example.com now"]:
        monkeypatch.setattr(viral_hooks, "ask", lambda prompt, bad=bad: json.dumps({"hook": bad, "cover": "Look closer"}))
        assert viral_hooks.write(product) is None


def test_new_openings_run_before_the_original_three(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch)
    from uuid import uuid4
    key = "a"*32
    (campaign_api.root()/key).mkdir()
    (campaign_api.root()/key/"0.jpg").write_bytes(b"photo")
    with campaign_api.database() as db:
        db.execute("INSERT INTO products VALUES(?,?)", (key, json.dumps({"name": "Comic Book Creator",
                   "destination": "https://keepitrealnow.com/", "feature": "A comic", "prompt": "", "affiliate": False})))
        db.execute("INSERT INTO jobs VALUES(?,?,?,?)", ("b"*32, key, 0, "ready"))
    job = uuid4().hex
    campaign_api.launch(key, job)
    with campaign_api.database() as db:
        assert db.execute("SELECT variant FROM jobs WHERE id=?", (job,)).fetchone()[0] == 3


def test_youtube_only_autopilot_starts_tomorrow_and_queues_a_short(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch)
    from backend import publishing_api, youtube_publisher
    monkeypatch.setattr(youtube_publisher, "credentials", lambda grant_id=None: {"channel_id": "UC1"})
    sent = []
    monkeypatch.setattr(publishing_api, "queue_campaign_short", lambda job, choice: sent.append((job.hex, choice)))
    monkeypatch.setattr(publishing_api, "campaign_job", lambda job: None)
    after_nine = datetime(2026, 11, 26, 18, 30, tzinfo=timezone.utc)   # 10:30 AM Pacific
    plan = autopilot.Plan(product="holiday", time="09:00", zone="America/Los_Angeles", enabled=True,
                          pinterest=False, youtube=True)
    row = autopilot.save(plan, now=after_nine)[0]
    assert row["youtube"] and not row["pinterest"] and row["board"] == ""
    autopilot.tick(after_nine)                                    # turned on after 9:00: nothing today
    with campaign_api.database() as db:
        assert not db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
    tomorrow = datetime(2026, 11, 27, 17, 1, tzinfo=timezone.utc)
    autopilot.tick(tomorrow)
    with campaign_api.database() as db:
        job = db.execute("SELECT id FROM jobs").fetchone()[0]
    ready(job)
    autopilot.tick(tomorrow)
    assert [j for j, _ in sent] == [job]
    choice = sent[0][1]
    assert choice.visibility == "public" and choice.made_for_kids is False and choice.synthetic_media is False
    with pins.database() as db:
        assert not db.execute("SELECT COUNT(*) FROM pins").fetchone()[0]
    assert "YouTube Shorts" in autopilot.plans()[0]["note"]
    import pytest
    from fastapi import HTTPException
    with pytest.raises(HTTPException):
        autopilot.save(autopilot.Plan(product="holiday", time="09:00", zone="America/Los_Angeles", enabled=True,
                                      pinterest=False, youtube=False))


def test_facebook_only_autopilot_queues_a_reel_with_the_campaign_caption(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch)
    from cryptography.fernet import Fernet
    monkeypatch.setenv("TRAFFICLIFT_PUBLISHING_KEY", Fernet.generate_key().decode())
    monkeypatch.setattr(fb, "page", lambda: {"id": "999", "name": "Intelligent innovation solutions",
                        "access_token": "page-token"})
    after_nine = datetime(2026, 11, 26, 18, 30, tzinfo=timezone.utc)   # 10:30 AM Pacific
    plan = autopilot.Plan(product="holiday", time="09:00", zone="America/Los_Angeles", enabled=True,
                          pinterest=False, youtube=False, facebook=True)
    row = autopilot.save(plan, now=after_nine)[0]
    assert row["facebook"] and not row["pinterest"] and not row["youtube"]
    autopilot.tick(after_nine)                                    # turned on after 9:00: nothing today
    with campaign_api.database() as db:
        assert not db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
    tomorrow = datetime(2026, 11, 27, 17, 1, tzinfo=timezone.utc)
    autopilot.tick(tomorrow)
    with campaign_api.database() as db:
        job = db.execute("SELECT id FROM jobs").fetchone()[0]
    ready(job)
    autopilot.tick(tomorrow)
    with fb.database() as db:
        row = db.execute("SELECT state,title,description FROM reels WHERE source='campaign' AND identifier=?",
                         (job,)).fetchone()
    assert row["state"] == "scheduled" and row["title"] == campaign_api.HOLIDAY["name"]
    assert row["description"].startswith("A memory for Christmas.")
    with pins.database() as db:
        assert not db.execute("SELECT COUNT(*) FROM pins").fetchone()[0]
    assert "Facebook" in autopilot.plans()[0]["note"]


def test_facebook_plan_needs_a_connected_page(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch)
    monkeypatch.setattr(fb, "page", lambda: None)
    import pytest
    from fastapi import HTTPException
    with pytest.raises(HTTPException):
        autopilot.save(autopilot.Plan(product="holiday", time="09:00", zone="America/Los_Angeles", enabled=True,
                                      pinterest=False, youtube=False, facebook=True))


def test_weekly_plan_posts_only_on_its_day(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch)
    thursday = datetime(2026, 12, 3, 23, 0, tzinfo=timezone.utc)          # Thursday 3:00 PM Pacific
    rows = autopilot.save(autopilot.Plan(product="holiday", board="123", time="10:00", zone="America/Los_Angeles",
                                         enabled=True, weekday=5), now=thursday)
    assert rows[0]["weekday"] == 5 and "every Saturday" in rows[0]["note"]

    def videos():
        with campaign_api.database() as db:
            return [r[0] for r in db.execute("SELECT id FROM jobs")]

    autopilot.tick(datetime(2026, 12, 4, 19, 0, tzinfo=timezone.utc))    # Friday 11:00 AM: not its day
    assert not videos()
    autopilot.tick(datetime(2026, 12, 5, 17, 0, tzinfo=timezone.utc))    # Saturday 9:00 AM: too early
    assert not videos()
    autopilot.tick(datetime(2026, 12, 5, 19, 0, tzinfo=timezone.utc))    # Saturday 11:00 AM
    first = videos()
    assert len(first) == 1
    ready(first[0])
    monkeypatch.setattr(pins.time, "time", lambda: datetime(2026, 12, 5, 19, 1, tzinfo=timezone.utc).timestamp())
    autopilot.tick(datetime(2026, 12, 5, 19, 1, tzinfo=timezone.utc))    # posts it
    for day in range(6, 12):                                             # Sunday to Friday: nothing new
        autopilot.tick(datetime(2026, 12, day, 19, 0, tzinfo=timezone.utc))
    assert len(videos()) == 1
    autopilot.tick(datetime(2026, 12, 12, 19, 0, tzinfo=timezone.utc))   # the next Saturday
    assert len(videos()) == 2


def test_daily_plans_are_unchanged_and_the_offer_line_sits_above_the_link():
    assert autopilot.Plan(product="holiday", time="09:00", zone="America/Los_Angeles", enabled=True).weekday == -1
    product = {"name": "Warm House Slippers", "destination": "https://temu.to/k/abc", "feature": "Fur-lined slippers for cold floors",
               "prompt": "", "affiliate": True, "offer": "New to the Temu app? First-time offer: https://temu.to/k/new"}
    lines = campaigns.plan(product, 0)
    drafts = campaigns.posts(product, lines)
    for text in drafts.values():
        tail = text.splitlines()[-2:]
        assert tail == [product["offer"], product["destination"]] and "commission" in text.lower()
    campaign_editor.check_copy(product, lines, drafts)                    # the editor still accepts it
    plain = campaigns.posts({**product, "offer": ""}, lines)
    assert all(product["offer"] not in text and text.splitlines()[-1] == product["destination"] for text in plain.values())


def test_christmas_openings_sit_out_after_december_25_and_old_titles_still_match(monkeypatch):
    product = {"name": "What Happened on the Day I Was Born"}
    monkeypatch.setattr(campaigns, "in_christmas_season", lambda today=None: True)
    assert len(campaigns.own_hooks(product)) == 12
    monkeypatch.setattr(campaigns, "in_christmas_season", lambda today=None: False)
    after = campaigns.own_hooks(product)
    assert len(after) == 8 and not any("Christmas" in hook or "Dec 25" in hook for hook in after)
    assert not any("Christmas" in hook or "Dec 25" in hook for hook in campaigns.own_hooks({"name": "Comic Book Creator"}))
    monkeypatch.undo()
    from datetime import date
    assert campaigns.in_christmas_season(date(2026, 12, 25)) and not campaigns.in_christmas_season(date(2026, 12, 26))
    assert len(set(campaigns.BUYER_TITLES.values())) == len(campaigns.BUYER_TITLES) == 24
    # a post made before the new titles still carries the product's name and still counts for it
    assert campaigns.about("Comic Book Creator", "Still need a gift for a grandchild? | Comic Book Creator")
    assert campaigns.about("What Happened on the Day I Was Born", "Stop gift hunting before Dec 25")
    assert not campaigns.about("Comic Book Creator", "Stop gift hunting before Dec 25")


def test_the_strongest_written_opening_wins_and_its_title_is_kept_for_analytics(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch)
    product = {"name": "Maya and the Missing Moon", "destination": "https://keepitrealnow.com/maya",
               "feature": "A bedtime picture book for ages 3 to 7", "prompt": "", "affiliate": False}
    weak = {"hook": "A sweet bedtime story for little ones.", "title": "A sweet bedtime story", "cover": "Bedtime"}
    strong = {"hook": "You are losing bedtime every night. Why does your child still fight sleep before the last page?",
              "title": "Why your child fights sleep at bedtime", "cover": "Lights out"}
    monkeypatch.setenv("OPENAI_API_KEY", "test")
    monkeypatch.setattr(viral_hooks, "ask", lambda prompt: json.dumps({"options": [weak, strong]}))
    chosen = viral_hooks.write(product)
    assert chosen["hook"] == strong["hook"] and chosen["title"] == strong["title"]
    assert chosen["score"] >= hook_check.HOOK_PASS > hook_check.hook_score(weak["hook"])
    lines = campaigns.plan(product, 3)
    assert hook_check.hook_score(lines[0]) < chosen["score"]          # the built-in opening is the weaker one
    short = campaigns.shorts_package({**product, "cover_text": chosen["cover"], "title_text": chosen["title"]},
                                     [chosen["hook"], *lines[1:]])
    assert short["title"] == strong["title"] and short["checks"]["opening"] == chosen["score"]
    job = "a" * 32
    (campaign_api.root() / job).mkdir(parents=True, exist_ok=True)
    (campaign_api.root() / job / "shorts.json").write_text(json.dumps(short), encoding="utf-8")
    campaign_api.remember_title(job, product["name"])
    assert campaigns.about("Maya and the Missing Moon", "Why your child fights sleep at bedtime")
    assert not campaigns.about("Comic Book Creator", "Why your child fights sleep at bedtime")
    # a title the screen refuses is dropped, and the opening still counts
    monkeypatch.setattr(viral_hooks, "ask", lambda prompt: json.dumps({"options": [{**strong, "title": "The best bedtime book ever"}]}))
    assert viral_hooks.write(product)["title"] == ""


REAL_START = autopilot.start


def restarted():
    """What a fresh process looks like: no render running, cut-off jobs marked failed."""
    if campaign_api.render_lock.locked():
        campaign_api.render_lock.release()
    campaign_api.recover_interrupted_jobs()


def test_restart_mid_video_makes_it_again_once_the_same_day(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch)
    monkeypatch.setattr(autopilot, "worker", None)
    monkeypatch.setattr(autopilot.threading, "Thread", lambda **k: type("T", (), {"start": lambda s: None, "is_alive": lambda s: False})())
    early = datetime(2026, 11, 26, 16, 30, tzinfo=timezone.utc)
    due = datetime(2026, 11, 26, 17, 1, tzinfo=timezone.utc)
    autopilot.save(autopilot.Plan(product="holiday", board="123", time="09:00", zone="America/Los_Angeles", enabled=True), now=early)
    autopilot.tick(due)
    with campaign_api.database() as db:
        assert db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 1
    restarted()
    REAL_START()   # restart while the video is being made
    plan = autopilot.plans()[0]
    assert plan["enabled"] and plan["note"].startswith(autopilot.RETRYING)
    autopilot.tick(due)   # made again the same day
    with campaign_api.database() as db:
        assert db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 2
    assert autopilot.plans()[0]["note"].startswith(autopilot.RETRYING)
    restarted()
    REAL_START()   # a second restart that day: wait for the next posting day
    assert "next posting day" in autopilot.plans()[0]["note"]
    autopilot.tick(due)
    with campaign_api.database() as db:
        assert db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 2
