from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend import newspaper_trials as trials


def test_a_link_gives_one_copy_to_one_device(tmp_path, monkeypatch):
    monkeypatch.setenv("TRAFFICLIFT_VIDEO_DIR", str(tmp_path))
    made = trials.create(trials.Batch(count=3, label="church friends"))
    assert len(made) == 3 and len({row["code"] for row in made}) == 3
    assert all(row["link"] == trials.PAGE + "?trial=" + row["code"] and row["used"] is None for row in made)
    code = made[0]["code"]

    assert trials.redeem_code(code, "phone-a", now=1000) == "ok"
    # Same device shortly after (cancelled print): still fine.
    assert trials.redeem_code(code, "phone-a", now=1000 + 60) == "ok"
    # A forwarded link on another device, or the same device much later: used.
    assert trials.redeem_code(code, "phone-b", now=1000 + 61) == "used"
    assert trials.redeem_code(code, "phone-a", now=1000 + trials.GRACE_SECONDS + 1) == "used"
    assert trials.redeem_code("zzzzzzzzzzzz", "phone-a") == "unknown"
    used = {row["code"]: row["used"] for row in trials.listing()}
    assert used[code] == 1000 and list(used.values()).count(None) == 2


def test_newspaper_page_can_redeem_from_its_own_site(tmp_path, monkeypatch):
    monkeypatch.setenv("TRAFFICLIFT_VIDEO_DIR", str(tmp_path))
    code = trials.create(trials.Batch(count=1))[0]["code"]
    app = FastAPI()
    app.include_router(trials.router)
    with TestClient(app) as client:
        body = '{"code":"%s","device":"d1"}' % code
        first = client.post("/api/v1/newspaper-trials/redeem", content=body, headers={"Origin": trials.SITE})
        assert first.json() == {"ok": True, "reason": "ok"}
        assert first.headers["access-control-allow-origin"] == trials.SITE
        other = client.post("/api/v1/newspaper-trials/redeem", content='{"code":"%s","device":"d2"}' % code)
        assert other.json() == {"ok": False, "reason": "used"}
        for junk in ("not json", "{}", '{"code":"short"}', '{"code":"AAAAAAAAAAA!"}'):
            assert client.post("/api/v1/newspaper-trials/redeem", content=junk).json() == {"ok": False, "reason": "unknown"}
