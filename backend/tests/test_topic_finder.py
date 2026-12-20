"""The topic finder adds fresh, safe, non-repeating questions only when the blog list runs low."""
from contextlib import closing

from backend import blog_writer as blog, topic_finder as tf
from backend.tests.test_auto_blog import ready  # noqa: F401  (same set-up as the auto-blog tests)


def test_clean():
    assert tf.clean("how do I get my kid to read more??") == "How do I get my kid to read more?"
    assert tf.clean("Reading tips for kids") is None                    # not a question
    assert tf.clean("Is intermittent fasting safe for teens?") is None  # health
    assert tf.clean("Check https://x.y is this legit?") is None
    assert tf.clean("Why?") is None


def test_refill_only_when_low_and_never_repeats(ready):  # noqa: F811
    calls = []

    def look(words):
        calls.append(words)
        return {"items": [{"title": "What do I get a grandchild who has everything?"},      # already on the list
                          {"title": "What are good gifts for a 10 year old boy?"},
                          {"title": "What are good gifts for a 10 year old boy??"},          # duplicate
                          {"title": "Best gifts for kids who love comics?"},
                          {"title": "Do kids still like getting books as gifts?"}]}
    assert tf.refill(look) == []          # 10+ topics left: nothing looked up
    assert calls == []
    with closing(blog.database()) as db, db:
        db.execute("UPDATE blog_posts SET status='published' WHERE n>2")
    added = tf.refill(look)
    assert added and len(added) <= tf.MAX_NEW
    assert "What do I get a grandchild who has everything?" not in added
    assert len(set(added)) == len(added)
    with closing(blog.database()) as db:
        rows = db.execute("SELECT * FROM blog_posts WHERE updated LIKE 'added by topic finder%'").fetchall()
    assert all(r["status"] == "to write" and r["link"] for r in rows)
    assert not any("fasting" in r["product"].lower() for r in rows)
