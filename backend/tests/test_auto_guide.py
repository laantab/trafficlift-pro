"""The weekly guide writer: one guide a week, a separate editor, and never a sale without the owner's yes."""
import datetime
import json
import re
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

import trafficlift_pro as server
from backend import auto_guide as ag, autopilot, campaign_api, growth_api, pdf_ideas, pilot_budget as budget, pinterest_agent as pa

MONDAY = datetime.datetime(2026, 12, 28, 7, 30, tzinfo=ag.ZONE)
QUESTION = "How to get my kids to listen the first time"


def chapter(n, extra=""):
    return {"heading": "Step %d for calmer days" % n, "steps": ["Get close, then speak once.", "Wait ten seconds."],
            "body": ["Chapter %d part %d. " % (n, p) + "Get down to eye level and use a calm voice so your child can hear you. " * 5 + extra for p in range(5)]}


@pytest.fixture
def site(tmp_path, monkeypatch):
    for name in ("RENDER_SERVICE_ID", "TRAFFICLIFT_HOSTED_VIDEO", "RENDER_EXTERNAL_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("TRAFFICLIFT_FREE_VIDEO", "1")
    monkeypatch.setenv("TRAFFICLIFT_VIDEO_DIR", str(tmp_path))
    monkeypatch.setenv("OPENAI_API_KEY", "test")
    monkeypatch.setenv("TAVILY_API_KEY", "test")
    monkeypatch.setattr(growth_api.studio, "storage", lambda: tmp_path)
    monkeypatch.setattr(budget.time, "time", lambda: budget.START + 100)
    monkeypatch.setattr(autopilot, "start", lambda: None)
    monkeypatch.setattr(pdf_ideas, "find_ideas", lambda topic: ([], {}))
    with budget.database() as db:
        db.execute("INSERT INTO policy VALUES(1,1)")
    with closing(ag.database()) as db, db:
        for problem, score, status in (("Should I leave my husband because of his parents?", 90, "new"),
                                       ("How do I get my baby to sleep?", 88, "new"),
                                       ("How do you see yourself parenting?", 86, "new"), (QUESTION, 60, "new")):
            db.execute("INSERT INTO pdf_ideas (topic, problem, score, sources, proof, status) VALUES ('Parenting',?,?,'[]','[]',?)",
                       (problem, score, status))
    client = TestClient(server.app)
    client.post("/api/v1/owner-device/enter")
    client.post("/api/v1/auto-guide", json={"on": True})
    return client


def writer(monkeypatch, verdicts, extra=""):
    calls = []

    def ask(kind, system, words, temperature=0.6):
        calls.append(kind.__name__)
        assert len(words.encode()) <= 16000                       # the pilot refuses anything longer
        assert 6 <= budget.ceiling(system, words, 4000) <= 17
        budget.writing("gpt-4o", words, 4000, "auto-guide", budget.ceiling(system, words, 4000))
        if kind is ag.Plan:
            return kind.model_validate({"title": "Heard the First Time", "subtitle": "How to get kids to listen the first time without a fight",
                                        "chapters": [{"heading": "Step %d" % n, "covers": "One hard moment of the day."} for n in range(1, 11)]})
        if kind is ag.Printables:
            return kind.model_validate({"kicker": "Calm Parent Plan", "keywords": ["toddler tantrums", "get kids to listen"], "sections": [
                {"heading": "Printable: Daily checklist", "body": ["Tick each one."], "checklist": ["Got close first"] * 8},
                {"heading": "Printable: Week tracker", "body": ["Fill in each day."], "table": {"columns": ["Day", "Asked", "Listened"], "rows": 7}},
                {"heading": "Broken page", "body": []}]})
        if kind is ag.Verdict:
            return ag.Verdict(**verdicts.pop(0) if len(verdicts) > 1 else verdicts[0])
        numbers = [int(n) for n in re.findall(r"\d+", words.rsplit("Write only", 1)[1].split("now")[0])]
        repairing = "The editor refused" in words
        return kind.model_validate({"sections": [chapter(n, extra if n == 2 and not repairing else "") for n in numbers]})
    monkeypatch.setattr(ag, "ask", ask)
    return calls


def guides():
    return ag.summary()["guides"]


def test_a_good_guide_waits_for_the_owners_yes_then_starts_only_after_it_has_a_store_page(site, monkeypatch):
    calls = writer(monkeypatch, [{"verdict": "pass", "notes": ["Clear and kind."]}])
    assert ag.safely("w1", MONDAY) == "ready"
    assert calls.count("Verdict") == 2 and "Chapters" in calls     # long guides are read in two parts
    saved = site.get("/api/v1/pdf-ideas").json()["saved"][0]
    assert saved["problem"] == QUESTION                            # the marriage and baby questions were passed over
    assert saved["editor"]["state"] == "ready", saved["editor"]
    assert "not by a person" in saved["editor"]["review"]["notes"][0]
    question = next(q for q in site.get("/api/v1/scoreboard").json()["questions"] if "Heard the First Time" in q["title"])
    ag.launch_ready()
    assert guides()[0]["state"] == "ready"                         # nothing starts by itself
    assert site.post("/api/v1/scoreboard/questions/%d" % question["id"], json={"answer": "yes"}).status_code == 200
    assert guides()[0]["state"] == "approved"
    ag.launch_ready()
    assert guides()[0]["state"] == "approved"                      # approved, but not on sale yet
    with closing(autopilot.database()) as db, db:
        db.execute("INSERT INTO plans (product, minute, zone, enabled, youtube, facebook, weekday) VALUES ('holiday',750,'America/Los_Angeles',1,1,0,2)")
    monkeypatch.setattr("backend.youtube_publisher.credentials", lambda: {"channel_id": "x"})
    assert site.post("/api/v1/pdf-ideas/%d/market" % saved["id"], json={"link": "https://payhip.com/b/abcd"}).status_code == 200
    ag.launch_ready()
    assert guides()[0]["state"] == "selling", guides()
    plan = next(p for p in autopilot.plans() if p["name"] == "Heard the First Time")
    assert plan["enabled"] and plan["youtube"] and not plan["facebook"] and plan["weekday"] == 3 and plan["time"] == "15:00"
    themes = pa.themes_for("Heard the First Time")
    assert themes[0][1] == QUESTION and pa.weight("Heard the First Time") == 2
    assert "#parentingtips" in pa.description({"name": "x", "destination": "https://payhip.com/b/abcd"}, themes[0], "https://payhip.com/b/abcd")
    before = len(autopilot.plans())
    ag.launch_ready()
    assert len(autopilot.plans()) == before                        # once only


def test_a_refused_guide_is_repaired_once_and_held_if_still_refused(site, monkeypatch):
    bad = {"verdict": "changes", "notes": ["Chapter 2 is vague."], "chapters": [2]}
    calls = writer(monkeypatch, [bad])
    assert ag.safely("w1", MONDAY) == "held"
    assert calls.count("Verdict") == 4
    assert not [q for q in site.get("/api/v1/scoreboard").json()["questions"] if "Heard" in q["title"]]
    idea = site.get("/api/v1/pdf-ideas").json()["saved"][0]["id"]
    assert site.post("/api/v1/pdf-ideas/%d/approve" % idea).status_code == 409


def test_a_measured_fault_is_repaired_even_when_the_ai_editor_passes_it(site, monkeypatch):
    writer(monkeypatch, [{"verdict": "pass"}], extra=" Studies show 90% of kids obey.")
    assert ag.safely("w1", MONDAY) == "ready"
    assert "90%" not in json.dumps(site.get("/api/v1/pdf-ideas/4/guide").json())


def test_monday_only_once_a_week_and_never_when_off_or_out_of_allowance(site, monkeypatch):
    started = []
    monkeypatch.setattr(ag.threading, "Thread", lambda target, args, daemon: type("T", (), {"start": lambda self: started.append(args[0])})())
    assert ag.tick(MONDAY + datetime.timedelta(days=1)) is None
    site.post("/api/v1/auto-guide", json={"on": False})
    assert ag.tick(MONDAY) is None
    site.post("/api/v1/auto-guide", json={"on": True})
    assert ag.tick(MONDAY) == "started" and started == ["2026-W53"]
    ag.record("2026-W53", "working", "x")
    assert ag.tick(MONDAY) is None
    calls = writer(monkeypatch, [{"verdict": "pass"}])
    for _ in range(24):
        budget.reserve("writing", 100, "test")
    assert ag.run("w9", MONDAY) == "waiting" and not calls
    assert "WEEKLY PDF GUIDE" in __import__("backend.daily_report", fromlist=["x"]).build(refresh=False)


def test_write_now_is_limited_and_a_held_guide_can_be_written_again(site, monkeypatch):
    seen = []
    monkeypatch.setattr(ag, "safely", lambda *a: seen.append(a[2]))
    assert site.post("/api/v1/auto-guide/now", json={"idea": 4}).status_code == 409     # not held
    ag.record("w1", "held", "x", 4)
    assert site.post("/api/v1/auto-guide/now", json={"idea": 4}).status_code == 200
    assert [site.post("/api/v1/auto-guide/now", json={}).status_code for _ in range(5)] == [200, 200, 200, 200, 409]
    assert 4 in seen


def test_small_slips_in_the_answer_are_tidied():
    made = ag.Chapters.model_validate(ag.tidy({"sections": [{"heading": "The shoes by the door " * 8, "body": "One.\n\nTwo.", "steps": ["Go now"] * 14, "table": None}]}))
    assert made.sections[0].body == ["One.", "Two."] and len(made.sections[0].steps) == 12 and len(made.sections[0].heading) <= 90


def handed_in(extra=""):
    pages = [{"heading": "Printable: Checklist", "body": ["Tick each one."], "checklist": ["Got close first"] * 8, "printable": True}]
    return {"problem": QUESTION, "topic": "Parenting", "guide": {
        "title": "Say It Once", "subtitle": "How to get kids to listen the first time", "sections": [chapter(n, extra) for n in range(1, 11)] + pages,
        "sources": [{"name": "CDC", "title": "Tips", "url": "https://www.cdc.gov/x", "supports": "Clear directions."}]}}


def test_a_guide_handed_in_needs_the_key_and_gets_the_same_editor_and_question_once(site, monkeypatch):
    calls = writer(monkeypatch, [{"verdict": "pass", "notes": ["Specific and kind."]}])
    monkeypatch.setattr(pdf_ideas, "link_opens", lambda url: True)
    monkeypatch.setattr(ag.threading, "Thread", lambda target, args, daemon: type("T", (), {"start": lambda self: target(*args)})())
    visitor = TestClient(server.app)
    assert visitor.post("/api/v1/auto-guide/drop", json=handed_in(), headers={"X-Guide-Key": ""}).status_code == 404
    key = {"X-Guide-Key": site.post("/api/v1/auto-guide/key").json()["key"]}
    assert visitor.get("/api/v1/auto-guide/drop").status_code == 404
    assert visitor.get("/api/v1/auto-guide/drop", headers=key).json()["ideas"] == [QUESTION]
    refused = visitor.post("/api/v1/auto-guide/drop", json=handed_in(" Studies show 90% obey."), headers=key)
    assert refused.status_code == 422 and "statistics" in refused.json()["detail"]
    assert visitor.post("/api/v1/auto-guide/drop", json=handed_in(), headers=key).status_code == 200
    wednesday = MONDAY + datetime.timedelta(days=2)
    assert ag.tick(wednesday) == "reading"
    assert guides()[0]["state"] == "ready", guides()
    assert set(calls) == {"Verdict"}                               # read by the editor, never rewritten
    saved = site.get("/api/v1/pdf-ideas").json()["saved"][0]
    assert saved["id"] == 4 and saved["editor"]["state"] == "ready", saved["editor"]
    assert ag.tick(wednesday) is None                              # once only
    told = visitor.get("/api/v1/auto-guide/drop", headers=key).json()
    assert told["answered"][0]["title"] == "Say It Once" and told["recent"][0]["review"]["verdict"] == "pass"


def test_the_built_in_writer_is_off_until_turned_on(site):
    with closing(ag.database()) as db, db:
        db.execute("DELETE FROM settings WHERE key='auto_guide_on'")
    assert ag.tick(MONDAY) is None


def test_on_the_live_setup_outsiders_cannot_make_a_key_and_the_key_cannot_approve_or_answer(site, monkeypatch):
    key = {"X-Guide-Key": site.post("/api/v1/auto-guide/key").json()["key"]}
    monkeypatch.setenv("TRAFFICLIFT_HOSTED_VIDEO", "1")
    monkeypatch.setenv("TRAFFICLIFT_HOSTED_VIDEO_ACCESS_TOKEN", "s" * 40)
    visitor = TestClient(server.app)
    assert visitor.get("/api/v1/auto-guide/drop").status_code == 404
    assert visitor.get("/api/v1/auto-guide/drop", headers=key).status_code == 200
    for path, body in (("/api/v1/auto-guide/key", None), ("/api/v1/pdf-ideas/4/approve", None), ("/api/v1/auto-guide/now", {}),
                       ("/api/v1/auto-guide", {"on": True}), ("/api/v1/scoreboard/questions/1", {"answer": "yes"}),
                       ("/api/v1/pdf-ideas/4/market", {"link": "https://payhip.com/b/abcd"})):
        assert visitor.post(path, json=body, headers=key).status_code == 401, path
