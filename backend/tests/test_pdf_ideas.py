"""PDF Ideas finds real questions, scores them from the evidence, keeps a shortlist and makes a PDF guide."""
import io

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader

import trafficlift_pro as server
from backend import growth_api, live_research, pdf_ideas

PAGES = [
    {"title": "How do I get my toddler to stay in bed at night? : r/Parenting",
     "snippet": "I'm struggling and need help. He gets up ten times.", "url": "https://www.reddit.com/r/Parenting/1"},
    {"title": "Toddler sleep - Quora", "snippet": "How do I get my toddler to stay in bed at night? Here is what worked.",
     "url": "https://www.quora.com/toddler-bed"},
    {"title": "Picky eaters", "snippet": "What should I feed a picky eater for dinner? Ideas inside.",
     "url": "https://example.com/picky"},
    {"title": "About us", "snippet": "We are a family blog. Contact us today.", "url": "https://example.com/about"},
]
GUIDE = {"title": "Bedtime Without Battles", "subtitle": "A calm plan to keep your toddler in bed",
         "sections": [{"heading": "Why it happens <and> what helps", "body": ["Plain helpful writing. " * 20],
                       "steps": ["Set one bedtime.", "Walk them back quietly."]},
                      {"heading": "The first week", "body": ["More plain writing. " * 20]},
                      {"heading": "When to ask the doctor", "body": ["Ask if sleep trouble lasts."]}]}


@pytest.fixture
def owner(monkeypatch, tmp_path):
    for name in ("RENDER_SERVICE_ID", "TRAFFICLIFT_HOSTED_VIDEO", "OPENAI_API_KEY", "TAVILY_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("TRAFFICLIFT_FREE_VIDEO", "1")
    monkeypatch.setattr(growth_api.studio, "storage", lambda: tmp_path)
    calls = []
    monkeypatch.setattr(live_research, "research", lambda query, max_results=6: calls.append(query) or
                        live_research.ResearchEnvelope("live", "now", "tavily", research_sources=PAGES))
    monkeypatch.setattr(pdf_ideas, "google_suggestions", lambda question: None)     # no outside calls in tests
    monkeypatch.setattr(pdf_ideas, "reddit_comments", lambda url: None)
    client = TestClient(server.app)
    client.searches = calls
    return client


def test_finds_real_questions_and_scores_them_from_the_evidence(owner):
    assert owner.get("/pdf-ideas").status_code == 200 and "PDF Ideas" in owner.get("/").text
    data = owner.post("/api/v1/pdf-ideas/find", json={"topic": "Parenting"}).json()
    assert len(owner.searches) == 10 and all("Parenting" in query for query in owner.searches)
    top, other = data["ideas"]
    assert top["problem"] == "How do I get my toddler to stay in bed at night?"
    assert {source["site"] for source in top["sources"]} == {"reddit.com", "quora.com"}
    assert top["score"] == 30 + 10 + 5 + 10 + 5 and other["score"] == 30       # two pages, two sites, a forum, sounds stuck
    assert top["proof"] == ["Asked in 2 places", "Asked on a forum", "People sound stuck"] and other["proof"] == []
    assert data["checks"] == {"google": False, "reddit": False, "shops": False}   # none of the outside checks ran here
    assert other["problem"].startswith("What should I feed") and data["saved"] == [] and data["writer"] is False


def test_nothing_found_says_so_and_bad_topics_are_refused(owner, monkeypatch):
    monkeypatch.setattr(live_research, "research", lambda query, max_results=6:
                        live_research.ResearchEnvelope("fallback", "now", "none"))
    assert owner.post("/api/v1/pdf-ideas/find", json={"topic": "Parenting"}).status_code == 502
    assert owner.post("/api/v1/pdf-ideas/find", json={"topic": "<script>"}).status_code == 422


def test_saved_ideas_survive_a_new_search_and_a_guide_becomes_a_pdf(owner):
    first = owner.post("/api/v1/pdf-ideas/find", json={"topic": "Parenting"}).json()["ideas"][0]["id"]
    assert owner.post("/api/v1/pdf-ideas/%d/save" % first).json()["saved"][0]["status"] == "saved"
    again = owner.post("/api/v1/pdf-ideas/find", json={"topic": "Parenting"}).json()
    assert len(again["saved"]) == 1 and len(again["ideas"]) == 1              # the saved one is not listed twice
    assert owner.get("/api/v1/pdf-ideas/%d/guide.pdf" % first).status_code == 409
    waiting = owner.post("/api/v1/pdf-ideas/%d/guide" % first).json()          # no writer key: it waits
    assert waiting["saved"][0]["status"] == "wanted"
    bad = dict(GUIDE, sections=GUIDE["sections"][:1])
    assert owner.post("/api/v1/pdf-ideas/%d/guide" % first, json=bad).status_code == 422
    ready = owner.post("/api/v1/pdf-ideas/%d/guide" % first, json=GUIDE).json()["saved"][0]
    assert ready["status"] == "ready" and ready["title"] == "Bedtime Without Battles"
    file = owner.get("/api/v1/pdf-ideas/%d/guide.pdf" % first)
    assert file.headers["content-type"] == "application/pdf" and "Bedtime-Without-Battles.pdf" in file.headers["content-disposition"]
    pages = [page.extract_text() for page in PdfReader(io.BytesIO(file.content)).pages]
    assert len(pages) == 3 and "Bedtime Without Battles" in pages[0] and "<and>" in pages[2] and pdf_ideas.NOTE in pages[-1]
    assert owner.post("/api/v1/pdf-ideas/%d/drop" % first).json()["saved"] == []
    assert owner.post("/api/v1/pdf-ideas/%d/save" % first).status_code == 404


def test_the_ai_writer_is_used_when_a_key_is_set_and_a_failed_draft_saves_nothing(owner, monkeypatch):
    idea = owner.post("/api/v1/pdf-ideas/find", json={"topic": "Parenting"}).json()["ideas"][0]["id"]
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setattr(pdf_ideas, "write_guide", lambda problem: (_ for _ in ()).throw(ValueError("unusable draft")))
    assert owner.post("/api/v1/pdf-ideas/%d/guide" % idea).status_code == 502
    assert owner.get("/api/v1/pdf-ideas").json()["ideas"][0]["status"] == "new"
    monkeypatch.setattr(pdf_ideas, "write_guide", lambda problem: pdf_ideas.Guide(**GUIDE))
    assert owner.post("/api/v1/pdf-ideas/%d/guide" % idea).json()["saved"][0]["status"] == "ready"


def test_strangers_cannot_use_it_on_the_public_site(owner, monkeypatch):
    monkeypatch.setenv("TRAFFICLIFT_HOSTED_VIDEO", "1")
    monkeypatch.setenv("TRAFFICLIFT_HOSTED_VIDEO_ACCESS_TOKEN", "x" * 40)
    assert owner.get("/api/v1/pdf-ideas").status_code == 401
    assert owner.post("/api/v1/pdf-ideas/find", json={"topic": "Parenting"}).status_code == 401
    assert owner.get("/api/v1/pdf-ideas/1/guide.pdf").status_code == 401 and owner.searches == []


def test_only_questions_from_people_who_want_help_are_kept():
    noise = ("- Who is r/Parenting for? - Is r/Parenting free to join? - How many members does r/Parenting have? "
             "Does anyone know? Where do I go to get help? How do I cope? What support is there? "
             "- Q9. Should kids take on parent roles with siblings? Is there anything in particular that you're struggling with right now? "
             "How do I stop Quora from asking me to answer questions? How To Deal With A Stubborn Child: 5 Positive Parenting Tips "
             "How do I post on this forum? Q3. How do I get my 3 year old to listen without yelling? "
             "How to stop a toddler from hitting at daycare | Mumsnet")
    assert pdf_ideas.questions(noise) == ["How To Deal With A Stubborn Child", "How do I get my 3 year old to listen without yelling?",
                                          "How to stop a toddler from hitting at daycare"]


def test_the_same_question_worded_a_little_differently_counts_once(owner, monkeypatch):
    pages = [{"title": "How do I get my toddler to stay in bed at night?", "snippet": "", "url": "https://www.reddit.com/a"},
             {"title": "How can I get my toddlers to stay in their bed?", "snippet": "", "url": "https://www.mumsnet.com/b"}]
    monkeypatch.setattr(live_research, "research", lambda query, max_results=6:
                        live_research.ResearchEnvelope("live", "now", "tavily", research_sources=pages))
    ideas = owner.post("/api/v1/pdf-ideas/find", json={"topic": "Parenting"}).json()["ideas"]
    assert len(ideas) == 1 and len(ideas[0]["sources"]) == 2


def test_google_reddit_and_shops_raise_the_score_and_are_shown_as_proof(owner, monkeypatch):
    asked = []

    def tavily(url, headers, json, timeout):
        asked.append(json)
        shop = "include_domains" in json and "etsy.com" in json["include_domains"]
        rows = ([{"title": "Toddlers Staying in Bed Night Routine Printable", "content": "", "url": "https://www.etsy.com/listing/1"},
                 {"title": "Wedding planner", "content": "", "url": "https://www.etsy.com/listing/2"}] if shop else
                [{"title": row["title"], "content": row["snippet"], "url": row["url"]} for row in PAGES])
        return type("Reply", (), {"status_code": 200, "json": lambda self: {"results": rows}})()

    monkeypatch.setenv("TAVILY_API_KEY", "tvly-test")
    monkeypatch.setattr(pdf_ideas.requests, "post", tavily)
    monkeypatch.setattr(pdf_ideas, "google_suggestions", lambda question:
                        ["how to get my toddler to stay in bed at night"] if "toddler" in question else [])
    monkeypatch.setattr(pdf_ideas, "reddit_comments", lambda url: 340 if url else None)
    data = owner.post("/api/v1/pdf-ideas/find", json={"topic": "Parenting"}).json()
    top, other = data["ideas"]
    assert top["score"] == 98                              # 30+5+10+10+20+15+15+5 = 110 of evidence, capped at 98
    assert top["proof"] == ["Asked in 2 places", "Asked on a forum", "Google suggests it", "340 comments on Reddit",
                            "Similar guides sell on Etsy", "People sound stuck"]
    assert other["score"] == 30 and other["proof"] == [] and data["checks"] == {"google": True, "reddit": True, "shops": True}
    assert all(sent["time_range"] == "year" for sent in asked) and owner.searches == []
    forums = [sent for sent in asked if sent.get("include_domains") == pdf_ideas.FORUM_SITES]
    assert len(forums) == 7 and len(asked) == 10 + 2                                 # ten searches, one shop check per idea


def test_a_question_from_the_childs_side_is_not_a_parenting_idea(owner, monkeypatch):
    pages = [{"title": "How do I make my parents stop treating me like a kid?", "snippet": "", "url": "https://www.quora.com/a"},
             {"title": "How do I stop my mother-in-law from undermining my rules?", "snippet": "", "url": "https://www.quora.com/b"}]
    monkeypatch.setattr(live_research, "research", lambda query, max_results=6:
                        live_research.ResearchEnvelope("live", "now", "tavily", research_sources=pages))
    ideas = owner.post("/api/v1/pdf-ideas/find", json={"topic": "Parenting"}).json()["ideas"]
    assert [idea["problem"] for idea in ideas] == ["How do I stop my mother-in-law from undermining my rules?"]


def test_outside_checks_that_fail_return_nothing_instead_of_guessing(monkeypatch):
    def down(*args, **kwargs):
        raise pdf_ideas.requests.ConnectionError("down")
    monkeypatch.setattr(pdf_ideas.requests, "get", down)
    assert pdf_ideas.google_suggestions("How do I get my toddler to stay in bed?") is None
    assert pdf_ideas.reddit_comments("https://www.reddit.com/r/Parenting/comments/abc123/title/") is None
    assert pdf_ideas.reddit_comments("https://www.quora.com/not-reddit") is None
