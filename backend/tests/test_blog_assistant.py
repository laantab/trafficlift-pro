import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from backend import blog_assistant as assistant, blog_writer as blog, pilot_budget as budget
from backend.tests.test_blog_writer import draft


@pytest.fixture
def owner(tmp_path,monkeypatch):
    monkeypatch.setenv('TRAFFICLIFT_FREE_VIDEO','1')
    monkeypatch.delenv('TRAFFICLIFT_HOSTED_VIDEO',raising=False)
    monkeypatch.setattr(budget.studio,'storage',lambda:tmp_path)
    monkeypatch.setattr(budget.time,'time',lambda:budget.START+100)
    monkeypatch.setenv('OPENAI_API_KEY','test')
    monkeypatch.setenv('TAVILY_API_KEY','test')
    with budget.database() as db:db.execute('INSERT INTO policy VALUES(1,1)')
    monkeypatch.setattr(blog,'picture_address',lambda n:blog.SITE+'/wp-content/uploads/2026/12/family.jpg')
    monkeypatch.setattr(assistant,'internal_links',lambda *args:[{'title':'School conversation','url':blog.SITE+'/tell-school-child-bullied-group-chat/'}])
    monkeypatch.setattr(assistant.pdf_ideas,'search',lambda query:[{'title':'Source one','url':'https://example.org/one','snippet':'Observed one'},{'title':'Source two','url':'https://example.org/two','snippet':'Observed two'}])
    app=FastAPI();app.include_router(assistant.router)
    return TestClient(app,base_url='http://testserver',headers={'origin':'http://testserver'})


PAYLOAD={'request_id':'804377ad-966e-4546-8263-2d37d7322bd3','main_image':7,'inside_image':8,'image_rights_confirmed':True}


def test_researched_draft_waits_for_review_and_repeated_request_is_not_regenerated(owner,monkeypatch):
    with blog.database() as db:product=dict(blog.find(db,2))
    data=draft(product['link'],'<p>See <a href="https://example.org/one">source one</a>.</p>')
    calls=[]
    monkeypatch.setattr(assistant,'write_article',lambda c:calls.append(c) or blog.Draft(**data))
    a=owner.post('/api/v1/blog-assistant/2/prepare',json=PAYLOAD)
    assert a.status_code==200,a.text
    job=a.json()
    assert job['state']=='review' and job['quality']['passed_structure_checks']
    assert job['quality']['web_originality']=='Not checked'
    assert owner.post('/api/v1/blog-assistant/2/prepare',json=PAYLOAD).json()['id']==job['id']
    assert len(calls)==1
    with blog.database() as db:assert blog.find(db,2)['status']=='to write'
    assert owner.post('/api/v1/blog-assistant/2/'+job['id']+'/accept').status_code==200
    with blog.database() as db:assert blog.find(db,2)['status']=='ready'


def test_failed_attempt_is_not_replayed_and_bad_quality_cannot_be_accepted(owner,monkeypatch):
    calls=[]
    def fail(c):calls.append(c);raise TimeoutError()
    monkeypatch.setattr(assistant,'write_article',fail)
    job=owner.post('/api/v1/blog-assistant/2/prepare',json=PAYLOAD).json()
    assert job['state']=='needs_attention'
    assert owner.post('/api/v1/blog-assistant/2/prepare',json=PAYLOAD).status_code==200
    assert len(calls)==1
    assert owner.post('/api/v1/blog-assistant/2/'+job['id']+'/accept').status_code==409


def test_no_writing_without_budget_images_or_sources(owner,monkeypatch):
    monkeypatch.setattr(assistant,'write_article',lambda _:pytest.fail('No paid writing allowed'))
    assert owner.post('/api/v1/blog-assistant/2/prepare',json={**PAYLOAD,'image_rights_confirmed':False}).status_code==422
    monkeypatch.setattr(assistant.pdf_ideas,'search',lambda _:[])
    assert owner.post('/api/v1/blog-assistant/2/prepare',json=PAYLOAD).json()['state']=='needs_attention'
    assert owner.post('/api/v1/blog-assistant/2/prepare',json=PAYLOAD,headers={'origin':'https://other.example'}).status_code==403
    with budget.database() as db:db.execute('UPDATE policy SET enabled=0')
    assert owner.post('/api/v1/blog-assistant/2/prepare',json=PAYLOAD).status_code==402


def test_tidy_fixes_small_writer_slips():
    from backend import blog_assistant as a
    body = '<p>' + 'word ' * 150 + '</p><h2>More</h2><p>end</p>'
    d = a.tidy({'title': 'A Good Title Here', 'slug': 'A Good Title!', 'description': 'x ' * 120, 'body': body, 'image': 9},
               {'main_image': 5, 'inside_image_url': 'https://keepitrealnow.com/wp-content/uploads/p.jpg', 'question': 'How do I?'})
    assert d.image == 5 and d.slug == 'a-good-title' and len(d.description) <= 160
    assert 'uploads/p.jpg' in d.body


def test_markdown_body_becomes_html():
    from backend import blog_assistant as a
    out = a.html_body("Intro **bold** [x](https://a.com)\n\n### Head\n\n- one\n- two\n")
    assert '<h2>Head</h2>' in out and '<li>one</li>' in out and '<strong>bold</strong>' in out and 'href="https://a.com"' in out


def test_tidy_puts_search_words_in_heading_and_picture():
    from backend import blog_assistant as a
    body = '<p>' + 'word ' * 150 + '</p><h2>Other things</h2><p><img src="https://x/y.jpg" alt="nice"></p>'
    d = a.tidy({'title': 'Gift ideas today', 'slug': 's', 'description': 'd' * 130, 'body': body},
               {'main_image': 5, 'inside_image_url': 'https://x/y.jpg', 'question': 'What last-minute Christmas gifts can I get today?'})
    assert '<h2>What last-minute Christmas gifts can I get today?</h2>' in d.body
    assert 'alt="What last-minute Christmas gifts can I get today?"' in d.body


def test_tidy_adds_promise_and_closing_link():
    from backend import blog_assistant as a
    body = '<p>' + 'word ' * 150 + '</p><h2>Christmas gifts</h2><p>The end.</p>'
    d = a.tidy({'title': 'Best Gifts Right Now', 'slug': 'best-gifts', 'description': 'd' * 130, 'body': body},
               {'main_image': 5, 'question': 'What are the best last-minute Christmas gifts?', 'link': 'https://k.com/p', 'product': 'Comic'})
    assert d.title.startswith('What') and d.body.rstrip().endswith('<a href="https://k.com/p">Comic</a>.</p>')


def test_link_selector_uses_planned_title_and_product_excerpt(monkeypatch):
    def row(path, title, excerpt="", protected=False, base=blog.SITE):
        return {"link": base + path, "title": {"rendered": title},
                "excerpt": {"rendered": excerpt, "protected": protected}}

    # The actual Dec 24 article inventory had no "grandchild who has
    # everything" title, but it did have the right gift article and guide.
    posts = [
        row("/a-christmas-gift-with-their-face-on-every-page/",
            "A Christmas gift with their face on every page",
            "<p>Comic Book Creator turns a family photo into an original comic adventure.</p>"),
        row("/best-last-minute-christmas-gifts-family/", "What Are the Best Last-Minute Christmas Gifts?"),
        row("/bad/", "Grandchild gift", "Comic Book Creator", protected=True),
        row("/evil/", "Grandchild gift", "Comic Book Creator", base="https://elsewhere.example"),
    ]
    pages = [
        row("/personalized-comic-book/", "Personalized Comic Book: Make Your Child the Hero",
            "<p>Turn a photo of your child or grandchild into a superhero comic book.</p>"),
        row("/books/", "Books", "Comic Book Creator and grandchild gift"),
        row("/privacy-policy/", "Privacy Policy", "Grandchild gift"),
    ]
    calls = []
    def get(url, **kwargs):
        calls.append((url, kwargs))
        return type("Reply", (), {"status_code": 200, "json": lambda self: posts if url.endswith("/posts") else pages})()
    monkeypatch.setattr(blog.requests, "get", get)
    matched = assistant.internal_links("What do I get a grandchild who has everything?",
        "Gifts for a Grandchild Who Has Everything: Ideas They Will Keep", "Comic Book Creator")
    assert {x["url"] for x in matched} == {
        blog.SITE + "/a-christmas-gift-with-their-face-on-every-page/",
        blog.SITE + "/personalized-comic-book/",
    }
    assert matched[0]["url"].endswith("/a-christmas-gift-with-their-face-on-every-page/")
    assert all(c[1]["params"]["status"] == "publish" and c[1]["allow_redirects"] is False for c in calls)


def test_link_selector_does_not_invent_a_link_for_an_unrelated_topic(monkeypatch):
    items = [{"link": blog.SITE + "/random-gift/", "title": {"rendered": "A gift idea"},
              "excerpt": {"rendered": "A gift for families."}}]
    monkeypatch.setattr(blog.requests, "get", lambda *a, **k: type(
        "Reply", (), {"status_code": 200, "json": lambda self: items})())
    assert assistant.internal_links("How much should a kid charge at a lemonade stand?",
        "How Much Should a Kid Charge for Lemonade? A Simple Profit Lesson", "The Junior CEO Launch Kit") == []
