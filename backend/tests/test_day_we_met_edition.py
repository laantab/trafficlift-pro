"""The couples videos: name, words, pictures and link all belong to The Day We Met, on every network."""
import datetime
import json
import shutil
import uuid
import zipfile
from contextlib import closing

import numpy as np
import pytest

from backend import autopilot, buffer_publisher, campaign_api, campaign_editor, campaigns, pinterest_queue as pins, product_results
from backend import publishing_api, youtube_publisher

PAPER = {"name": "What Happened on the Day I Was Born", "destination": "https://laantab.github.io/day-I-was-born-newspaper/",
         "feature": "Type a name, birthday and hometown to get a front page", "prompt": "Framable birthday keepsake.",
         "offer": "Birthday offer line", "affiliate": False}


@pytest.fixture
def site(tmp_path, monkeypatch):
    from PIL import Image
    monkeypatch.setenv("TRAFFICLIFT_VIDEO_DIR", str(tmp_path))
    monkeypatch.delenv("TRAFFICLIFT_HOSTED_VIDEO", raising=False)
    made = []

    def build(job, product, images, lines, holiday=False):
        made.append((job, product, images, lines))
        campaign_api.render_lock.release()
    monkeypatch.setattr(campaign_api, "build", build)
    # Stub only the campaign module’s thread factory, not global threading.Thread.\n    from types import SimpleNamespace\n    monkeypatch.setattr(campaign_api, "threading", SimpleNamespace(\n        Thread=lambda target, args, daemon: type("T", (), {"start": lambda s: target(*args)})()))
    (campaign_api.root() / "paper").mkdir()
    Image.new("RGB", (900, 1100), "white").save(campaign_api.root() / "paper" / "0.jpg")
    with closing(campaign_api.database()) as db, db:
        db.execute("INSERT INTO products VALUES ('paper',?)", (json.dumps(PAPER),))
    return made


def on(monkeypatch, *date):
    monkeypatch.setattr(campaigns, "pacific_today", lambda: datetime.date(*date))


def make(made):
    job = uuid.uuid4().hex
    campaign_api.launch("paper", job, rotate=True)
    with closing(campaign_api.database()) as db, db:
        db.execute("UPDATE jobs SET status='ready' WHERE id=?", (job,))
    return made[-1]


def package(job, product, lines):
    """Everything a real render leaves behind, without the video itself."""
    folder = campaign_api.root() / job
    short, drafts = campaigns.shorts_package(product, lines), campaigns.posts(product, lines)
    campaign_editor.check_copy(product, lines, drafts)
    (folder / "shorts.json").write_text(json.dumps(short), encoding="utf-8")
    (folder / "video.mp4").write_bytes(b"video " + job.encode())
    with zipfile.ZipFile(folder / "campaign.zip", "w") as archive:
        for network, text in drafts.items():
            archive.writestr(network + ".txt", text)
    campaign_editor.receipt(folder, 1, 4)
    return short, drafts


def test_couples_videos_run_only_from_jan_2_to_feb_14_and_are_never_about_birthdays(site, monkeypatch):
    for date, couple in (((2027, 1, 1), False), ((2027, 1, 2), True), ((2027, 2, 14), True), ((2027, 2, 15), False)):
        on(monkeypatch, *date)
        job, product, images, lines = make(site)
        short, drafts = package(job, product, lines)
        everything = " ".join([product["name"], short["title"], short["description"], *lines, *drafts.values()]).casefold()
        if couple:
            assert product["name"] == "The Day We Met" and "the day we met" in short["title"].casefold()
            assert not any(word in everything for word in ("birthday", "was born", "hometown", "day-i-was-b", "/go/what-"))
            assert [p.name for p in images] == ["met-couple-photo.jpg", "met-page-real-photo.jpg", "met-story-real-photo.jpg", "met-headline-real-photo.jpg"] and all(p.is_file() for p in images)
            with closing(product_results.database()) as db:
                assert product_results.own_store(db, product["destination"]).endswith("?occasion=met")
        else:
            assert product["name"] == PAPER["name"] and "day we met" not in everything
            assert not (campaign_api.root() / job / "edition.json").exists()
            with closing(product_results.database()) as db:
                assert product_results.own_store(db, product["destination"]) == PAPER["destination"]


def test_every_couples_opening_runs_once_then_birthday_videos_return(site, monkeypatch):
    on(monkeypatch, 2027, 1, 10)
    videos = [make(site) for _ in range(len(campaigns.DAY_WE_MET) + 1)]
    assert [v[1]["name"] for v in videos] == ["The Day We Met"] * 44 + [PAPER["name"]]
    assert all(v[2] == campaigns.DAY_WE_MET_PICTURES for v in videos[:-1])
    assert len({v[3][0] for v in videos}) == 45 and len({v[1]["destination"] for v in videos}) == 45
    for job, product, _, lines in videos:
        package(job, product, lines)
    middles = [tuple(v[3][1:3]) for v in videos[:-1]]
    assert all(a != b for a, b in zip(middles, middles[1:]))       # never the same middle two days running
    from backend import ad_agent
    with closing(ad_agent.database()) as db:      # the birthday openings are not charged for couples videos
        assert db.execute("SELECT COUNT(*) FROM agent_launches").fetchone()[0] == 1


def test_the_season_follows_the_owners_date_not_the_servers():
    class Clock(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.datetime(2027, 1, 2, 1, 30, tzinfo=datetime.timezone.utc).astimezone(tz)   # Jan 1, 5:30 PM Pacific
    real, campaigns.datetime.datetime = campaigns.datetime.datetime, Clock
    try:
        assert campaigns.pacific_today() == datetime.date(2027, 1, 1)
    finally:
        campaigns.datetime.datetime = real


@pytest.mark.parametrize("date,name,ending", [((2027, 1, 2), "The Day We Met", "?occasion=met"), ((2027, 1, 1), PAPER["name"], "newspaper/")])
def test_every_network_posts_the_product_in_the_video(site, monkeypatch, date, name, ending):
    on(monkeypatch, *date)
    job, product, _, lines = make(site)
    package(job, product, lines)
    store = lambda link: product_results.own_store(db, link)
    # YouTube refused a link that differs from the product's, which would have switched daily posting off.
    sent = []
    monkeypatch.setattr(youtube_publisher, "credentials", lambda *a, **k: {"channel_id": "UC1"})
    monkeypatch.setattr(publishing_api, "queue_short", lambda source, item, title, text, link, *rest: sent.append((item, title, link)))
    publishing_api.queue_campaign_short(uuid.UUID(job), None)
    monkeypatch.setattr(buffer_publisher, "start", lambda: None)
    monkeypatch.setattr(buffer_publisher, "channels", lambda fresh=False: ("org", [
        {"id": "t", "service": "tiktok"}, {"id": "x", "service": "twitter"}, {"id": "p", "service": "pinterest"}]))
    monkeypatch.setattr(buffer_publisher, "choose_board", lambda channel, board: "1")
    plan = {"job": job, "product": "paper"}
    assert autopilot.video_name(plan) == name
    buffer_publisher.queue_campaign(job, "paper", autopilot.video_name(plan))
    monkeypatch.setattr(pins, "board_list", lambda: [{"id": "1", "name": "Gifts"}])
    pins.schedule(uuid.UUID(job), pins.Schedule(board="1", when=datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=1)))
    with closing(product_results.database()) as db:
        assert sent[0][0]["title"] == name and store(sent[0][2]).endswith(ending)
        with closing(buffer_publisher.database()) as posts:
            rows = {r["service"]: dict(r) for r in posts.execute("SELECT * FROM posts")}
        assert len(rows) == 3 and all(r["title"] == name for r in rows.values())
        assert store(rows["pinterest"]["url"]).endswith(ending)
        with closing(pins.database()) as queue:
            pin = queue.execute("SELECT title,destination FROM pins").fetchone()
        assert pin["title"] == name and store(pin["destination"]).endswith(ending)
    if name != PAPER["name"]:
        assert "birthday" not in " ".join(r["text"] for r in rows.values()).casefold()


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="FFmpeg not installed")
def test_a_couples_video_really_renders_and_passes_the_editor(site, monkeypatch):
    from backend import photo_video

    def tone(lines, *args, **kwargs):
        t = [np.arange(24000 * 2) / 24000 for _ in lines]
        return [(.3 * np.sin(2 * np.pi * (180 + 40 * i) * x)).astype(np.float32) for i, x in enumerate(t)], 24000
    monkeypatch.setattr(photo_video, "narrate", tone)
    on(monkeypatch, 2027, 1, 2)
    job, product, images, lines = make(site)
    campaigns.render_campaign(campaign_api.root() / job, product, images, lines)
    assert campaign_editor.verified(campaign_api.root() / job, "video") and campaign_editor.verified(campaign_api.root() / job, "kit")


def test_there_is_one_couples_opening_for_every_day_to_valentines():
    assert len(campaigns.DAY_WE_MET) == (campaigns.VALENTINE[1] - campaigns.VALENTINE[0]).days + 1 == 44
    assert len({cover for _, cover in campaigns.DAY_WE_MET}) == 44
    for hook, cover in campaigns.DAY_WE_MET:
        assert len(hook.split()) <= 16 and len(cover) <= 20, hook
        assert len(hook + " | The Day We Met") <= 100, hook        # the opening stays in the title


def test_approved_photo_saved_for_existing_product_and_always_opens_ordinary_ads(site, monkeypatch):
    import base64
    from io import BytesIO
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from PIL import Image

    on(monkeypatch, 2027, 2, 15)
    app = FastAPI()
    app.include_router(campaign_api.router)
    owner = TestClient(app)
    monkeypatch.setenv("TRAFFICLIFT_FREE_VIDEO", "1")
    source = BytesIO()
    Image.new("RGB", (700, 500), "navy").save(source, format="JPEG")
    data = {"image": base64.b64encode(source.getvalue()).decode(),
            "source": "Owner's approved fictional test photo", "permission": "owned", "approved": True}
    route = "/api/v1/campaign-products/paper/real-photo"
    assert owner.post(route, json=data).status_code == 403
    headers = {"origin": "http://testserver"}
    assert owner.post(route, json={**data, "approved": False}, headers=headers).status_code == 422
    assert owner.post(route, json={**data, "source": "   "}, headers=headers).status_code == 422
    assert owner.post(route, json={**data, "image": "not a photo"}, headers=headers).status_code == 422
    assert owner.post(route, json=data, headers=headers).status_code == 200
    with closing(campaign_api.database()) as db:
        saved = json.loads(db.execute("SELECT data FROM products WHERE id='paper'").fetchone()[0])
        assert db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 0
    photo = campaign_api.approved_photo("paper", saved)
    cover = campaign_api.root() / "paper" / "0.jpg"
    assert saved["real_photo"]["source"] == data["source"]
    assert photo.is_file() and cover.is_file() and photo != cover
    for _ in range(3):
        job, product, images, lines = make(site)
        assert product["photo_first"] == "approved"
        assert images == [photo, cover, cover, cover]
        assert product["name"] == PAPER["name"]
        package(job, product, lines)
    # Missing approved asset must not spend a render or silently substitute the wrong photo.
    photo.unlink()
    with pytest.raises(Exception) as raised:
        campaign_api.launch("paper", uuid.uuid4().hex, rotate=True)
    assert raised.value.status_code == 409
    with closing(campaign_api.database()) as db:
        assert db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 3
    # Real-photo upload remains owner-authenticated on hosted service.
    monkeypatch.setenv("TRAFFICLIFT_HOSTED_VIDEO", "1")
    monkeypatch.setenv("TRAFFICLIFT_HOSTED_VIDEO_ACCESS_TOKEN", "test-token-" * 4)
    assert owner.post(route, json=data, headers=headers).status_code == 401
