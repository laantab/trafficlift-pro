"""The Blog Writer keeps the plan, takes finished drafts and publishes only on the owner's press."""
import re

import pytest
from fastapi.testclient import TestClient

import trafficlift_pro as server
from backend import blog_writer, growth_api

WORDS = ("<p>" + "Plain helpful writing for a parent. " * 3 + "</p>") * 30
TITLE = "A Family Screen Time Agreement You Can Write in 20 Minutes"


def draft(link, extra="", title=TITLE, image=7):
    """A draft that meets the blog standards, pointing at the given link."""
    body = ("<h2>%s</h2><p>%s is easier than it sounds.</p>%s<h2>What to put in it</h2><ul><li>One rule</li><li>Another rule</li></ul>"
            "<p><img src=\"https://keepitrealnow.com/wp-content/uploads/2026/12/family.jpg\" alt=\"%s\"></p>"
            "<p><strong>Keep it short.</strong> <a href=\"%s\">See it</a></p>%s<h2>Keep going</h2>"
            "<p>Read <a href=\"https://keepitrealnow.com/tell-school-child-bullied-group-chat/\">this next</a>, or "
            "<a href=\"%s\">get the free email updates</a>.</p>") % (title, title, WORDS, title, link, extra, blog_writer.SIGNUP)
    slug = "family-screen-time-agreement" if title == TITLE else "-".join(re.findall(r"[a-z0-9]+", title.lower())[:6])
    return {"title": title, "slug": slug, "image": image, "body": body,
            "description": (title + ": a short, plain guide for busy parents, with the steps most families start with tonight.")[:158]}


@pytest.fixture
def owner(monkeypatch, tmp_path):
    monkeypatch.delenv("RENDER_SERVICE_ID", raising=False)
    monkeypatch.delenv("TRAFFICLIFT_HOSTED_VIDEO", raising=False)
    monkeypatch.delenv("TRAFFICLIFT_WEBSITE_KEY", raising=False)
    monkeypatch.setenv("TRAFFICLIFT_FREE_VIDEO", "1")
    monkeypatch.setattr(growth_api.studio, "storage", lambda: tmp_path)
    return TestClient(server.app)


class Site:
    def __init__(self, status=201, link="https://keepitrealnow.com/family-screen-time-agreement/"):
        self.status_code, self.link, self.calls = status, link, []

    def __call__(self, url, **sent):
        self.calls.append((url, sent))
        return self

    def json(self):
        return {"id": 201, "link": self.link}


def test_plan_starts_with_twelve_posts_and_the_first_already_live(owner):
    data = owner.get("/api/v1/blog").json()
    assert len(data["posts"]) == 12 and data["counts"] == {"published": 1, "ready": 0, "to write": 11}
    assert data["posts"][0]["url"].endswith("/tell-school-child-bullied-group-chat/") and data["connected"] is False
    assert all(post["link"].startswith("https://") for post in data["posts"])
    assert owner.get("/blog").status_code == 200 and "Blog Writer" in owner.get("/").text


def test_a_saved_draft_waits_for_the_owner(owner, monkeypatch):
    link = owner.get("/api/v1/blog").json()["posts"][1]["link"]
    data = owner.post("/api/v1/blog/2/draft", json=draft(link)).json()
    assert data["posts"][1]["status"] == "ready" and data["counts"]["ready"] == 1 and "body" not in data["posts"][1]
    monkeypatch.setattr(blog_writer.requests, "get", lambda url, **sent: type("Reply", (), {
        "status_code": 200, "json": lambda self: {"source_url": "https://keepitrealnow.com/wp-content/uploads/2026/12/main.jpg"}})())
    full = owner.get("/api/v1/blog/2").json()
    assert WORDS in full["body"] and full["image_url"].endswith("/main.jpg")           # the preview can show the main picture
    monkeypatch.setattr(blog_writer.requests, "get", lambda url, **sent: type("Reply", (), {
        "status_code": 200, "json": lambda self: {"source_url": "https://elsewhere.example/x.jpg"}})())
    assert owner.get("/api/v1/blog/2").json()["image_url"] is None                     # only pictures on the owner's site
    assert owner.post("/api/v1/blog/2/publish").status_code == 503          # no website key here


def test_a_draft_must_link_to_its_product_carry_the_affiliate_line_and_hold_no_code(owner):
    posts = owner.get("/api/v1/blog").json()["posts"]
    assert owner.post("/api/v1/blog/2/draft", json=draft("https://example.com/other")).status_code == 422
    amazon = posts[5]["link"]
    assert "freezer" in posts[5]["product"].lower()
    refused = owner.post("/api/v1/blog/6/draft", json=draft(amazon, title=posts[5]["title"]))
    assert refused.status_code == 422 and "Amazon Associate" in refused.json()["detail"]
    assert owner.post("/api/v1/blog/6/draft", json=draft(amazon, "<p>%s</p>" % blog_writer.AMAZON_LINE, posts[5]["title"])).status_code == 200
    temu = owner.post("/api/v1/blog/12/draft", json=draft(posts[11]["link"], title=posts[11]["title"]))
    assert temu.status_code == 422 and "Temu" in temu.json()["detail"]                                 # Temu line missing
    for code in ("<script>alert(1)</script>", "<p onclick=\"x()\">hi</p>", "<a href=\"javascript:x\">hi</a>"):
        assert owner.post("/api/v1/blog/2/draft", json=draft(posts[1]["link"], code)).status_code == 422
    assert owner.post("/api/v1/blog/1/draft", json=draft(posts[0]["link"])).status_code == 409        # already on the site
    assert owner.post("/api/v1/blog/99/draft", json=draft(posts[0]["link"])).status_code == 404


def test_publish_sends_the_post_once_and_records_where_it_went(owner, monkeypatch):
    monkeypatch.setenv("TRAFFICLIFT_WEBSITE_KEY", "k" * 40)
    site = Site()
    monkeypatch.setattr(blog_writer.requests, "post", site)
    assert owner.post("/api/v1/blog/3/publish").status_code == 409           # not written yet
    link = owner.get("/api/v1/blog").json()["posts"][1]["link"]
    owner.post("/api/v1/blog/2/draft", json={**draft(link), "image": 191})
    data = owner.post("/api/v1/blog/2/publish").json()
    assert data["posts"][1]["status"] == "published" and data["posts"][1]["url"] == site.link
    url, sent = site.calls[0]
    assert url == "https://keepitrealnow.com/wp-json/trafficlift/v1/posts" and sent["headers"] == {"X-TrafficLift-Key": "k" * 40}
    assert sent["json"]["slug"] == "family-screen-time-agreement" and sent["json"]["image"] == 191
    assert owner.post("/api/v1/blog/2/publish").status_code == 409 and len(site.calls) == 1


@pytest.mark.parametrize("status,link,expected", [
    (404, "", 502), (409, "", 409), (500, "", 502), (201, "https://elsewhere.example/post/", 502)])
def test_a_failed_publish_changes_nothing(owner, monkeypatch, status, link, expected):
    monkeypatch.setenv("TRAFFICLIFT_WEBSITE_KEY", "k" * 40)
    monkeypatch.setattr(blog_writer.requests, "post", Site(status, link))
    owner.post("/api/v1/blog/2/draft", json=draft(owner.get("/api/v1/blog").json()["posts"][1]["link"]))
    assert owner.post("/api/v1/blog/2/publish").status_code == expected
    assert owner.get("/api/v1/blog").json()["posts"][1]["status"] == "ready"


def test_new_topics_join_the_end_of_the_plan_and_the_daily_report_counts_them(owner):
    topic = {"question": "What is a good first chore chart for kids?", "title": "A First Chore Chart Kids Will Actually Use",
             "product": "The Junior CEO Launch Kit", "link": blog_writer.JUNIOR}
    data = owner.post("/api/v1/blog/topics", json=topic).json()
    assert data["posts"][-1]["n"] == 13 and data["posts"][-1]["status"] == "to write"
    assert owner.post("/api/v1/blog/topics", json={**topic, "link": "http://plain.example/x"}).status_code == 422
    owner.post("/api/v1/blog/2/draft", json=draft(data["posts"][1]["link"]))
    lines = blog_writer.report_lines()
    assert lines[0] == "- 1 on the site, 1 ready for your OK, 11 still to write" and lines[1].startswith("- READY TO PUBLISH: ")
    from backend import daily_report
    assert "BLOG keepitrealnow.com" in daily_report.build(refresh=False)


def test_blog_writer_is_owner_only_on_the_hosted_site(monkeypatch, tmp_path):
    monkeypatch.setenv("TRAFFICLIFT_HOSTED_VIDEO", "1")
    monkeypatch.setenv("TRAFFICLIFT_HOSTED_VIDEO_ACCESS_TOKEN", "s" * 40)
    monkeypatch.setattr(growth_api.studio, "storage", lambda: tmp_path)
    client = TestClient(server.app, base_url="https://trafficlift-pro.onrender.com")
    assert client.get("/blog").status_code == 200
    assert client.get("/api/v1/blog").status_code == 401 and client.get("/api/v1/blog/1").status_code == 401
    assert client.post("/api/v1/blog/2/draft", json=draft("https://payhip.com/b/JZYSr")).status_code == 401
    assert client.post("/api/v1/blog/2/publish").status_code == 401
    topic = {"question": "What is a good first chore chart for kids?", "title": "A First Chore Chart Kids Will Actually Use",
             "product": "The Junior CEO Launch Kit", "link": blog_writer.JUNIOR}
    assert client.post("/api/v1/blog/topics", json=topic).status_code == 401


def test_a_draft_that_misses_the_blog_standards_is_refused_with_the_list(owner):
    link = owner.get("/api/v1/blog").json()["posts"][1]["link"]
    thin = {"title": "Some Thoughts I Have Been Having Lately About Family Rules and Other Things", "slug": "thoughts", "description": "x" * 60,
            "body": "<h1>Thoughts</h1><p>" + "One long block of writing with no breaks at all. " * 20 + "<a href=\"%s\">click here</a>"
                    "<img src=\"https://elsewhere.example/a.jpg\"></p><p>The end.</p>" % link}
    refused = owner.post("/api/v1/blog/2/draft", json=thin)
    detail = refused.json()["detail"]
    assert refused.status_code == 422 and detail.startswith("The post does not meet your blog standards yet.")
    for need in ("a headline with a number", "the words people search for in the title", "in at least one subheading",
                 "at least three subheadings", "short paragraphs (1 run longer", "a bulleted or numbered list", "bold text",
                 "a picture", "a picture inside the post", "a link to another article", "a title of 65 characters or fewer",
                 "a search description of 120 to 160 characters (this one is 60)", "in the search description", "a short web address",
                 "in the opening paragraph", "at least 500 words", "no second main heading", "a description on every picture",
                 "in at least one picture's description", "not 'click here'", "the free email updates", "a closing paragraph with a link"):
        assert need in detail
    assert owner.get("/api/v1/blog").json()["posts"][1]["status"] == "to write"
    assert blog_writer.standards(blog_writer.Draft(**draft(link)), {"question": "How do I make a family screen time agreement?", "link": link}) == []
    no_picture = owner.post("/api/v1/blog/2/draft", json=draft(link, image=None))
    assert no_picture.status_code == 422 and no_picture.json()["detail"].endswith("It still needs: a picture.")


def test_pictures_are_kept_inside_the_page():
    from backend import blog_writer
    body = blog_writer.fit_pictures('<p><img src="a.jpg" alt="x"></p><p><img style="width:50%" src="b.jpg"></p>')
    assert body.count("max-width:100%") == 1 and 'style="width:50%"' in body
