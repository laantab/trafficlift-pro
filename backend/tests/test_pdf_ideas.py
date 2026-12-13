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
    monkeypatch.setattr(pdf_ideas, "link_opens", lambda url: "dead" not in url)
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
    assert file.headers["content-type"] == "application/pdf" and "Bedtime-Without-Battles-DRAFT.pdf" in file.headers["content-disposition"]
    pages = [page.extract_text() for page in PdfReader(io.BytesIO(file.content)).pages]
    assert len(pages) == 3 and "BEDTIME" in pages[0] and "BATTLES" in pages[0] and "A calm plan" in pages[0] and "<and>" in pages[2] and pdf_ideas.NOTE in pages[-1]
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
    assert owner.post("/api/v1/pdf-ideas/1/guide").status_code == 401
    assert owner.post("/api/v1/pdf-ideas/1/review", json={"verdict": "pass"}).status_code == 401
    assert owner.post("/api/v1/pdf-ideas/1/approve").status_code == 401
    assert owner.get("/api/v1/pdf-ideas/1/guide").status_code == 401
    assert owner.get("/api/v1/pdf-ideas/1/cover.jpg").status_code == 401
    assert owner.get("/store-relay").status_code == 200       # the page holds nothing; what it reads stays owner-only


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


def good_guide():
    """A full-length guide that fits the toddler bedtime problem and says nothing risky."""
    topics = ["the room", "the routine", "the walk back", "the first week", "naps", "the morning"]
    return {"title": "Bedtime Without Battles", "subtitle": "A calm plan to help your toddler stay in bed at night",
            "sections": [{"heading": "Getting %s right" % topic,
                          "body": ["Paragraph %d about %s. " % (n, topic) + "Keep things calm and simple every single night. " * 9
                                   for n in range(3)],
                          "steps": ["Do one small thing about %s tonight." % topic]} for topic in topics]}


def editor_of(reply):
    return reply.json()["saved"][0]["editor"]


def test_nothing_is_approved_until_the_checks_the_editor_and_the_owner_all_agree(owner):
    idea = owner.post("/api/v1/pdf-ideas/find", json={"topic": "Parenting"}).json()["ideas"][0]["id"]
    path = "/api/v1/pdf-ideas/%d/" % idea
    assert owner.post(path + "review", json={"verdict": "pass"}).status_code == 409            # no guide yet
    short = editor_of(owner.post(path + "guide", json=GUIDE))
    assert short["state"] == "fix" and [c["name"] for c in short["checks"] if not c["ok"]] == [
        "Long enough to sell", "Every chapter has real content"]
    assert owner.post(path + "approve").status_code == 409
    waiting = editor_of(owner.post(path + "guide", json=good_guide()))
    assert waiting["state"] == "waiting" and all(c["ok"] for c in waiting["checks"]) and waiting["sensitive"] == []
    assert owner.post(path + "approve").status_code == 409                                     # the editor has not read it
    assert owner.get(path + "guide").json()["guide"]["title"] == "Bedtime Without Battles"     # the editor can read it
    changes = editor_of(owner.post(path + "review", json={"verdict": "changes", "notes": ["Chapter 2 repeats chapter 1."]}))
    assert changes["state"] == "fix" and changes["review"]["notes"] == ["Chapter 2 repeats chapter 1."]
    assert owner.post(path + "approve").status_code == 409
    assert editor_of(owner.post(path + "review", json={"verdict": "pass"}))["state"] == "ready"
    draft = owner.get(path + "guide.pdf")
    assert "DRAFT" in draft.headers["content-disposition"]
    assert all("DRAFT - not approved" in page.extract_text() for page in PdfReader(io.BytesIO(draft.content)).pages)
    assert owner.get(path + "cover.jpg").status_code == 409                                    # no store picture for a draft
    approved = editor_of(owner.post(path + "approve"))
    assert approved["state"] == "approved" and approved["approved"]
    picture = owner.get(path + "cover.jpg")
    assert picture.headers["content-type"] == "image/jpeg" and picture.content[:3] == b"\xff\xd8\xff"
    relay = owner.get("/store-relay").text
    assert "'https://payhip.com'" in relay and relay.count("postMessage(") == 1                # handed to Payhip and nowhere else
    final = owner.get(path + "guide.pdf")
    assert "DRAFT" not in final.headers["content-disposition"]
    assert not any("DRAFT" in page.extract_text() for page in PdfReader(io.BytesIO(final.content)).pages)
    assert editor_of(owner.post(path + "guide", json=good_guide()))["state"] == "waiting"     # a rewrite starts over
    assert "DRAFT" in owner.get(path + "guide.pdf").headers["content-disposition"]


def test_the_editor_catches_risky_wording_and_flags_sensitive_subjects():
    guide = good_guide()
    guide["sections"][0]["body"][0] += (' This method is guaranteed to work. Studies show 80% of toddlers sleep better. '
                                        'As one doctor put it, "sleep is the foundation of everything good". [insert story]')
    guide["sections"][1]["body"][1] = guide["sections"][1]["body"][0]
    guide["sections"][2]["steps"] = ["Ask about the right dosage of melatonin."]
    guide["title"], guide["subtitle"] = "Calm Evenings Made Easy", "A gentle plan for peaceful family time"
    failed = {c["name"]: c["detail"] for c in pdf_ideas.editor_checks(guide, "How do I get my toddler to stay in bed at night?") if not c["ok"]}
    assert set(failed) == {"No promises or cure claims", "No statistics or studies without a source",
                           "No quotes that would need checking", "No leftover placeholder or AI wording",
                           "No repeated paragraphs", "Title fits the problem"}
    assert "guaranteed" in failed["No promises or cure claims"] and "80%" in failed["No statistics or studies without a source"]
    state = pdf_ideas.editor(guide, "How do I get my toddler to stay in bed at night?", '{"verdict": "pass", "notes": [], "date": "x"}', "2026-12-05")
    assert state["state"] == "fix" and state["approved"] is None and state["sensitive"] == ["medicine or health treatment"]


def test_printable_pages_and_sources_are_laid_out_and_a_dead_source_link_blocks_approval(owner):
    idea = owner.post("/api/v1/pdf-ideas/find", json={"topic": "Parenting"}).json()["ideas"][0]["id"]
    path = "/api/v1/pdf-ideas/%d/" % idea
    guide = good_guide()
    guide["sections"].append({"heading": "Your reading log", "body": ["Fill in one row a day."], "printable": True,
                              "table": {"columns": ["Day", "What we read", "Minutes"], "rows": 14}})
    guide["sections"].append({"heading": "Questions for the teacher", "body": ["Take this page with you."],
                              "checklist": ["How does my child read for the grade?"], "lines": ["What does your child like?"]})
    guide["sources"] = [{"name": "Reading Rockets", "title": "Tips for Encouraging Kids to Read",
                         "url": "https://www.readingrockets.org/dead-link", "supports": "Chapter 3: letting children choose."}]
    blocked = editor_of(owner.post(path + "guide", json=guide))
    assert blocked["state"] == "fix" and [c["detail"] for c in blocked["checks"] if not c["ok"]] == ["Did not open: Reading Rockets"]
    guide["sources"][0]["url"] = "https://www.readingrockets.org/topics/motivation/articles/tips-encouraging-kids-read"
    fine = editor_of(owner.post(path + "guide", json=guide))
    assert fine["state"] == "waiting" and fine["checks"][-1]["detail"] == "1 of 1 opened when the guide was saved"
    pages = [page.extract_text() for page in PdfReader(io.BytesIO(owner.get(path + "guide.pdf").content)).pages]
    log = next(text for text in pages if "Your reading log" in text and "What we read" in text)
    assert "Getting" not in log and "Questions for the teacher" not in log                 # the log has a page to itself
    assert "Where this advice comes from" in pages[-1] and "readingrockets.org/topics/motivation" in pages[-1]
    bad = dict(guide, sources=[dict(guide["sources"][0], url="http://not-secure.example")])
    assert owner.post(path + "guide", json=bad).status_code == 422


def test_the_cover_fits_any_title_and_counts_the_printable_pages():
    long = dict(good_guide(), title="The Calm Parent's Guide to Toddler Bedtime Without Battles or Tears",
                subtitle="A gentle, step-by-step evening routine that helps your little one settle and stay in bed all night long")
    long["sections"][0]["printable"] = long["sections"][1]["printable"] = True
    cover = PdfReader(io.BytesIO(pdf_ideas.pdf(long))).pages[0].extract_text()
    assert all(word in cover for word in ("CALM", "TODDLER", "TEARS", "2", "PRINTABLE", "PAGES INSIDE", "all night long"))
    plain = PdfReader(io.BytesIO(pdf_ideas.pdf(good_guide()))).pages[0].extract_text()
    assert "PRINTABLE" not in plain and "DRAFT" not in plain
    assert "DRAFT - not approved" in PdfReader(io.BytesIO(pdf_ideas.pdf(good_guide(), draft=True))).pages[0].extract_text()


def test_search_phrases_go_on_the_cover_into_the_file_details_and_are_checked():
    problem = "How do I get my toddler to stay in bed at night?"
    guide = dict(good_guide(), kicker="Toddler bedtime help", author="Keep It Real Now", website="https://www.keepitrealnow.com",
                 keywords=["how to get my toddler to stay in bed", "toddler bedtime routine"])
    guide = pdf_ideas.Guide(**guide).model_dump()
    found = {c["name"]: c for c in pdf_ideas.editor_checks(guide, problem)}["Main search phrase is on the cover"]
    assert found["ok"] and found["detail"] == "Main phrase: how to get my toddler to stay in bed"
    missing = dict(guide, keywords=["potty training in three days"])
    assert not {c["name"]: c for c in pdf_ideas.editor_checks(missing, problem)}["Main search phrase is on the cover"]["ok"]
    file = PdfReader(io.BytesIO(pdf_ideas.pdf(guide)))
    cover, last = file.pages[0].extract_text(), file.pages[-1].extract_text()
    assert "TODDLER BEDTIME HELP" in cover and "keepitrealnow.com" in cover
    assert "More from Keep It Real Now" in last and "https://www.keepitrealnow.com" in last
    assert file.metadata.title == "Bedtime Without Battles: A calm plan to help your toddler stay in bed at night"
    assert file.metadata.author == "Keep It Real Now" and "toddler bedtime routine" in file.metadata["/Keywords"]
    plain = {c["name"]: c for c in pdf_ideas.editor_checks(good_guide(), problem)}["Main search phrase is on the cover"]
    assert plain["ok"] and plain["detail"] == "No search phrases listed"


def test_market_it_drafts_posts_only_for_an_approved_guide_and_posts_nothing(owner):
    owner.post("/api/v1/pdf-ideas/find", json={"topic": "Parenting"})
    idea = owner.get("/api/v1/pdf-ideas").json()["ideas"][0]["id"]
    owner.post("/api/v1/pdf-ideas/%d/save" % idea)
    guide = good_guide()
    guide["sections"].append({"heading": "Printable: bedtime chart", "body": ["Tick each box every night this week."],
                              "checklist": ["Teeth", "Story"], "printable": True})
    owner.post("/api/v1/pdf-ideas/%d/guide" % idea, json=guide)
    link = {"link": "https://payhip.com/b/abcde"}
    assert owner.post("/api/v1/pdf-ideas/%d/market" % idea, json=link).status_code == 409        # not approved yet
    owner.post("/api/v1/pdf-ideas/%d/review" % idea, json={"verdict": "pass"})
    assert owner.post("/api/v1/pdf-ideas/%d/approve" % idea).status_code == 200
    assert owner.post("/api/v1/pdf-ideas/%d/market" % idea, json={"link": "http://not-safe"}).status_code == 422
    saved = owner.post("/api/v1/pdf-ideas/%d/market" % idea, json=link).json()["saved"][0]
    kit = saved["market"]
    assert kit["thread"][0].endswith("\U0001F9F5") and "toddler" in kit["thread"][0]
    assert kit["thread"][1] == "Step 1: Getting the room right. Do one small thing about the room tonight." and len(kit["thread"]) == 5
    counted = "https://trafficlift-pro.onrender.com/go/bedtime-without-battles-"
    assert kit["thread"][-1].endswith(counted + "x") and "1 printable page," in kit["thread"][-1]   # X gets its own counted link
    assert all(len(post) <= 280 for post in kit["thread"])
    assert kit["pin"]["link"] == counted + "pinterest" and len(kit["pin"]["title"]) <= 100 and len(kit["pin"]["description"]) <= 500
    assert kit["blog"]["status"] == "to write" and kit["blog"]["title"].startswith("How to get my toddler")
    owner.post("/api/v1/pdf-ideas/%d/market" % idea, json=link)                                  # asking twice adds one post, not two
    posts = [post for post in owner.get("/api/v1/blog").json()["posts"] if post["link"] == counted + "blog"]
    assert len(posts) == 1
    added = owner.post("/api/v1/pdf-ideas/%d/video" % idea).json()["saved"][0]                    # into the video maker
    again = owner.post("/api/v1/pdf-ideas/%d/video" % idea).json()["saved"][0]
    assert added["video"] and again["video"] == added["video"]                                   # once only
    from backend import campaign_api
    names = [product["name"] for product in owner.get("/api/v1/campaign-products").json()]
    assert names.count("Bedtime Without Battles") == 1
    pictures = sorted(path.name for path in (campaign_api.root() / added["video"]).glob("*.jpg"))
    assert pictures == ["0.jpg", "1.jpg"]                                                        # the cover and the printable page
    import json as plain
    from contextlib import closing
    from backend import campaigns
    def saved_words():
        with closing(campaign_api.database()) as db:
            return plain.loads(db.execute("SELECT data FROM products WHERE id=?", (added["video"],)).fetchone()["data"])
    assert saved_words()["hooks"][0].startswith("Still asking yourself: How do I get my toddler")  # speaks to the problem
    assert saved_words()["destination"] == counted + "video"                                     # video clicks are counted too
    path = "/api/v1/pdf-ideas/%d/video" % idea
    assert owner.post(path, json={"hooks": ["This is guaranteed to fix bedtime tonight."]}).status_code == 422
    owner.post(path, json={"hooks": ["Up ten times a night with your toddler?", "Bedtime turns into a battle?"]})
    words = saved_words()
    assert campaigns.plan(words, 0)[0] == "Up ten times a night with your toddler?"               # its own openings, in turn
    assert campaigns.plan(words, 1)[0] == "Bedtime turns into a battle?" and campaigns.plan(words, 2)[0] == campaigns.plan(words, 0)[0]
    assert campaigns.plan(words, 0)[-1] == "To get Bedtime Without Battles, tap my name, then the link on my page."
    owner.post(path)                                                                             # asking again keeps its openings
    assert saved_words()["hooks"] == words["hooks"]
    said = pdf_ideas.video_product(guide, link["link"])
    assert said["feature"] == "A calm plan to help your toddler stay in bed at night"
    assert said["prompt"] == "Start here: Getting the room right." and said["destination"] == link["link"]


def test_marketing_words_are_cut_on_whole_sentences_or_words():
    assert pdf_ideas.short("One. Two is a much longer sentence that will not fit here at all.", 30).endswith("…")
    assert pdf_ideas.short("A fairly long first sentence. Second one runs past the limit.", 40) == "A fairly long first sentence."
    assert pdf_ideas.blog_title("How do I get my 9 year old to read?", 7) == "How to get my 9 year old to read: 7 Things to Try This Week"


def test_printable_pack_holds_only_the_printable_pages():
    guide = {"title": "Raising a Reader at 9", "subtitle": "A simple plan for reluctant readers", "author": "Lonnie Brown",
             "website": "https://www.keepitrealnow.com", "sources": [{"name": "A", "title": "B", "url": "https://a.org", "supports": "C says so"}],
             "sections": [{"heading": "Why a child stops reading", "body": ["Advice chapter."]},
                          {"heading": "Printable: My reading log", "body": ["Fill this in."], "printable": True,
                           "table": {"columns": ["Date", "Book", "Minutes"], "rows": 10}},
                          {"heading": "Printable: Questions for the teacher", "body": ["Bring this."], "printable": True,
                           "lines": ["What level is my child reading at?"]}]}
    pack = pdf_ideas.printable_pack(guide)
    assert [s["heading"] for s in pack["sections"]] == ["My reading log", "Questions for the teacher"]
    assert pack["sources"] == [] and pack["kicker"] == "Printable pack" and "2 printable pages" in pack["subtitle"]
    pages = [page.extract_text() for page in PdfReader(io.BytesIO(pdf_ideas.pdf(pack))).pages]
    assert len(pages) == 4 and "PRINTABLE PACK" in pages[0] and "Why a child stops reading" not in "".join(pages)
    assert "My reading log" in pages[2] and "Questions for the teacher" in pages[3]
    with pytest.raises(pdf_ideas.HTTPException):
        pdf_ideas.printable_pack(dict(guide, sections=guide["sections"][:1]))
    pointers = dict(guide, sections=[{"heading": "Printable: The whole plan", "body": ["Tick each one."], "printable": True, "checklist": [
        "I listened to my child read one page and used the checklist in Chapter 2.",
        "If reading is still very hard after four weeks, I will ask for help using Chapter 19.", "My child fills in the reading log."]}])
    assert pdf_ideas.printable_pack(pointers)["sections"][0]["checklist"] == [
        "I listened to my child read one page.", "If reading is still very hard after four weeks, I will ask for help.",
        "My child fills in the reading log."]
    assert "Chapter 2" in pointers["sections"][0]["checklist"][0]          # the guide itself is left as written


def test_strangers_cannot_download_the_printable_pack(owner, monkeypatch):
    monkeypatch.setenv("TRAFFICLIFT_HOSTED_VIDEO", "1")
    monkeypatch.setenv("TRAFFICLIFT_HOSTED_VIDEO_ACCESS_TOKEN", "x" * 40)
    assert owner.get("/api/v1/pdf-ideas/1/pack.pdf").status_code == 401
    assert owner.get("/api/v1/pdf-ideas/1/pack.jpg").status_code == 401
