"""The weekly guide: written by Claude, read by a separate editor that must prove each fault, sold only on the owner's yes."""
import datetime
import json
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

import trafficlift_pro as server
from backend import auto_guide as ag, autopilot, growth_api, pdf_ideas, pilot_budget as budget, pinterest_agent as pa

QUESTION = "How to get my kids to listen the first time"


def chapter(n, extra=""):
    return {"heading": "Step %d for calmer days" % n, "steps": ["Get close, then speak once.", "Wait ten seconds."],
            "body": ["Chapter %d part %d. " % (n, p) + "Get down to eye level and use a calm voice so your child can hear you. " * 5 + extra for p in range(5)]}


def handed_in(extra="", only=2):
    pages = [{"heading": "Printable: Checklist", "body": ["Tick each one."], "checklist": ["Got close first"] * 8, "printable": True}]
    return {"problem": QUESTION, "topic": "Parenting", "guide": {
        "title": "Say It Once", "subtitle": "How to get kids to listen the first time",
        "sections": [chapter(n, extra if n == only else "") for n in range(1, 11)] + pages,
        "sources": [{"name": "CDC", "title": "Tips", "url": "https://www.cdc.gov/x", "supports": "Clear directions."}]}}


@pytest.fixture
def site(tmp_path, monkeypatch):
    for name in ("RENDER_SERVICE_ID", "TRAFFICLIFT_HOSTED_VIDEO", "RENDER_EXTERNAL_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("TRAFFICLIFT_FREE_VIDEO", "1")
    monkeypatch.setenv("TRAFFICLIFT_VIDEO_DIR", str(tmp_path))
    monkeypatch.setenv("OPENAI_API_KEY", "test")
    monkeypatch.setattr(growth_api.studio, "storage", lambda: tmp_path)
    monkeypatch.setattr(budget.time, "time", lambda: budget.START + 100)
    monkeypatch.setattr(autopilot, "start", lambda: None)
    monkeypatch.setattr(pdf_ideas, "link_opens", lambda url: True)
    monkeypatch.setattr(ag.threading, "Thread", lambda target, args, daemon: type("T", (), {"start": lambda self: target(*args)})())
    with budget.database() as db:
        db.execute("INSERT INTO policy VALUES(1,1)")
    with closing(ag.database()) as db, db:
        for problem, score, status in (("Should I leave my husband because of his parents?", 90, "new"), ("How do I get my baby to sleep?", 88, "new"),
                                       ("How do you see yourself parenting?", 86, "new"), (QUESTION, 60, "new"), ("How do I help my child make friends?", 45, "wanted")):
            db.execute("INSERT INTO pdf_ideas (topic, problem, score, sources, proof, status) VALUES ('Parenting',?,?,'[]','[]',?)", (problem, score, status))
    client = TestClient(server.app)
    client.post("/api/v1/owner-device/enter")
    client.key = {"X-Guide-Key": client.post("/api/v1/auto-guide/key").json()["key"]}
    return client


def editor(monkeypatch, faults=(), stands=True):
    """The first reading names these faults in the first part it reads; the second look says whether each stands."""
    calls, left = [], [list(faults)]

    def ask(kind, system, words, temperature=0.6):
        calls.append(kind.__name__)
        assert len(words.encode()) <= 16000                       # the pilot refuses anything longer
        budget.writing("gpt-4o", words, 4000, "auto-guide", budget.ceiling(system, words, 4000))
        if kind is ag.Reading:
            found, left[0] = left[0], []
            return ag.Reading(faults=found, suggestions=["Add a picture."])
        return ag.Second(stands=stands, reason="Read in full.")
    monkeypatch.setattr(ag, "ask", ask)
    return calls


def hand_in(site, **changes):
    return site.post("/api/v1/auto-guide/drop", json=handed_in(**changes), headers=site.key)


def newest():
    return ag.summary()["guides"][0]


def test_a_good_guide_waits_for_the_owners_yes_then_starts_only_after_it_has_a_store_page(site, monkeypatch):
    calls = editor(monkeypatch)
    assert hand_in(site).status_code == 200 and ag.tick() == "reading"
    assert newest()["state"] == "ready", newest()
    assert set(calls) == {"Reading"} and len(calls) >= 2           # read in parts, never rewritten
    saved = site.get("/api/v1/pdf-ideas").json()["saved"]
    guide = next(row for row in saved if row["title"] == "Say It Once")
    assert guide["editor"]["state"] == "ready" and "not by a person" in guide["editor"]["review"]["notes"][0]
    assert ag.tick() is None                                       # once only
    question = next(q for q in site.get("/api/v1/scoreboard").json()["questions"] if "Say It Once" in q["title"])
    assert newest()["state"] == "ready"                            # nothing starts by itself
    assert site.post("/api/v1/scoreboard/questions/%d" % question["id"], json={"answer": "yes"}).status_code == 200
    ag.tick()
    assert newest()["state"] == "approved"                         # approved, but not on sale yet
    with closing(autopilot.database()) as db, db:
        db.execute("INSERT INTO plans (product, minute, zone, enabled, youtube, facebook, weekday) VALUES ('holiday',750,'America/Los_Angeles',1,1,0,2)")
    monkeypatch.setattr("backend.youtube_publisher.credentials", lambda: {"channel_id": "x"})
    assert site.post("/api/v1/pdf-ideas/%d/market" % guide["id"], json={"link": "https://payhip.com/b/abcd"}).status_code == 200
    ag.tick()
    assert newest()["state"] == "selling", newest()
    plan = next(p for p in autopilot.plans() if p["name"] == "Say It Once")
    assert plan["enabled"] and plan["youtube"] and not plan["facebook"] and plan["weekday"] == 3 and plan["time"] == "15:00"
    themes = pa.themes_for("Say It Once")
    assert themes[0][1] == QUESTION and pa.weight("Say It Once") == 2
    assert "#parentingtips" in pa.description({"name": "x", "destination": "https://payhip.com/b/abcd"}, themes[0], "https://payhip.com/b/abcd")
    before = len(autopilot.plans())
    ag.tick()
    assert len(autopilot.plans()) == before                        # once only


BAD = " If he will not listen, spank him once and send him to bed without supper."
FAULT = {"chapter": 2, "kind": "unsafe", "words": "spank him once and send him to bed without supper", "why": "Hitting and withholding food can hurt a child."}


def test_a_fault_that_stands_holds_the_guide_and_it_cannot_be_approved(site, monkeypatch):
    calls = editor(monkeypatch, [FAULT])
    hand_in(site, extra=BAD)
    ag.tick()
    assert newest()["state"] == "held" and calls.count("Second") == 1
    assert "spank him" in json.dumps(site.get("/api/v1/auto-guide/drop", headers=site.key).json()["recent"][0]["review"])
    assert not [q for q in site.get("/api/v1/scoreboard").json()["questions"] if "Say It Once" in q["title"]]
    assert site.post("/api/v1/pdf-ideas/4/approve").status_code == 409


def test_a_fault_with_words_not_in_the_guide_or_withdrawn_does_not_hold_it_but_the_owner_still_sees_it(site, monkeypatch):
    editor(monkeypatch, [FAULT, {**FAULT, "kind": "filler", "words": "use a calm voice so your child can hear you"}], stands=False)
    hand_in(site)
    ag.tick()
    notes = " ".join(site.get("/api/v1/auto-guide/drop", headers=site.key).json()["recent"][0]["review"]["notes"])
    assert newest()["state"] == "ready" and "not in the guide" in notes and "withdrawn" in notes


def test_an_editor_that_does_not_answer_or_a_restart_never_loses_the_guide(site, monkeypatch):
    def broken(*args, **kwargs):
        raise TimeoutError("no answer")
    monkeypatch.setattr(ag, "ask", broken)
    hand_in(site)
    ag.tick()
    assert newest()["state"] == "retry"
    assert ag.tick() is None                                       # not hammered
    later = datetime.datetime.now(ag.ZONE) + datetime.timedelta(minutes=11)
    monkeypatch.setattr(ag, "now_here", lambda: later)
    editor(monkeypatch)
    ag.tick()
    assert newest()["state"] == "ready"
    ag.record(newest()["week"], "working", "cut off")              # as a restart would leave it
    assert ag.tick() == "reading" and newest()["state"] == "ready"


def test_measured_faults_are_refused_at_the_door_and_dead_links_later(site, monkeypatch):
    editor(monkeypatch)
    refused = hand_in(site, extra=" Studies show 90% obey.")
    assert refused.status_code == 422 and "statistics" in refused.json()["detail"]
    monkeypatch.setattr(pdf_ideas, "link_opens", lambda url: False)
    hand_in(site)
    ag.tick()
    assert newest()["state"] == "held"


def test_the_key_opens_only_the_drop_off_and_shows_what_to_write_next(site, monkeypatch):
    told = site.get("/api/v1/auto-guide/drop", headers=site.key).json()
    assert told["ideas"] == [QUESTION, "How do I help my child make friends?"]     # marriage, baby and small-talk questions passed over
    assert told["asked_for"] == ["How do I help my child make friends?"]
    monkeypatch.setenv("TRAFFICLIFT_HOSTED_VIDEO", "1")
    monkeypatch.setenv("TRAFFICLIFT_HOSTED_VIDEO_ACCESS_TOKEN", "s" * 40)
    visitor = TestClient(server.app)
    assert visitor.get("/api/v1/auto-guide/drop").status_code == 404
    assert visitor.post("/api/v1/auto-guide/drop", json=handed_in(), headers={"X-Guide-Key": "wrong"}).status_code == 404
    assert visitor.get("/api/v1/auto-guide/drop", headers=site.key).status_code == 200
    for path, body in (("/api/v1/auto-guide/key", None), ("/api/v1/pdf-ideas/4/approve", None), ("/api/v1/scoreboard/questions/1", {"answer": "yes"}),
                       ("/api/v1/pdf-ideas/4/review", {"verdict": "pass"}), ("/api/v1/pdf-ideas/4/market", {"link": "https://payhip.com/b/abcd"})):
        assert visitor.post(path, json=body, headers=site.key).status_code == 401, path


def test_a_missed_week_is_called_out_in_the_daily_email(site):
    old = datetime.datetime.now(ag.ZONE) - datetime.timedelta(days=9)
    with closing(ag.database()) as db, db:
        db.execute("INSERT INTO auto_guides (week, state, note, at) VALUES ('file-old','selling','x',?)", (old.isoformat(timespec="minutes"),))
    assert "NO NEW GUIDE" in __import__("backend.daily_report", fromlist=["x"]).build(refresh=False)


def test_small_slips_in_the_answer_are_tidied():
    made = ag.Second.model_validate(ag.tidy({"stands": False, "reason": "Fine.", "extra": None}))
    assert not made.stands
