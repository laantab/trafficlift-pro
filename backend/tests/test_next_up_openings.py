from backend import campaigns


def product(name):
    return {"name": name, "feature": "It shows the front page.", "affiliate": False,
            "destination": "https://keepitrealnow.com/shop"}


def test_next_up_runs_each_opening_once_in_order():
    p = product("What Happened on the Day I Was Born")
    lines = ["old hook", "fact", "middle", f"To get {p['name']}, tap my name, then the link on my page."]
    new, out = campaigns.with_next_up(p, lines, [])
    assert out[0] == "Did you see what happened the day you were born?"
    assert out[-1].endswith("Follow for more last-minute gifts.")
    assert p["name"] in out[-1] and new["cover_text"] == "Your Front Page" and new["next_up"]
    _, out2 = campaigns.with_next_up(p, lines, [out[0]])
    assert out2[0].startswith("This is the gift Grandma")
    used = [out[0], out2[0]]
    while True:  # the Dec 24 trending openings follow, once each, then the usual openings return
        _, nxt = campaigns.with_next_up(p, lines, used)
        if nxt == lines:
            break
        assert nxt[0] not in used
        used.append(nxt[0])
    assert used[2].startswith("Watch their face") and len(used) == 6


def test_other_products_unchanged_and_follow_in_captions():
    p = product("Some Other Thing")
    lines = ["a", "b", "c", "To get Some Other Thing, tap my name."]
    assert campaigns.with_next_up(p, lines, []) == (p, lines)
    sealer = product("Handheld Vacuum Sealer")
    new, out = campaigns.with_next_up(sealer, lines, [])
    drafts = campaigns.posts(new, out)
    assert "Follow for one money-saving gadget every day." in drafts["tiktok"]
    assert all(d.splitlines()[-1] == sealer["destination"] for d in drafts.values())
