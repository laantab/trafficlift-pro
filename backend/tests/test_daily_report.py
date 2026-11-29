from contextlib import closing

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend import ad_results, daily_report


def test_report_lists_posts_with_change_and_needs_the_key(tmp_path, monkeypatch):
    monkeypatch.setenv("TRAFFICLIFT_VIDEO_DIR", str(tmp_path))
    monkeypatch.setenv("TRAFFICLIFT_FREE_VIDEO", "1")
    monkeypatch.setattr(ad_results, "refresh_report", lambda: None)
    with closing(ad_results.database()) as db, db:
        key = ad_results.add_subject(db, ad_results.Subject(platform="YouTube", scope="Post",
              label="Jar opener", reference="https://www.youtube.com/shorts/abcDEF12345"))
        ad_results.save(db, key, "YouTube API", "Lifetime snapshot", "", "2026-11-28", {"views": 150, "likes": 1})
        ad_results.save(db, key, "YouTube API", "Lifetime snapshot", "", "2026-11-29", {"views": 197, "likes": 1, "comments": 0})
    text = daily_report.build()
    assert "- Jar opener (YouTube): 197 views (+47 since the last report), 1 like, 0 comments" in text
    assert "AUTOPILOT" in text and "NEWSPAPER FREE-TRIAL LINKS" in text
    assert text.index("Jar opener") < text.index("A Season for Everyone")   # most viewed first

    app = FastAPI()
    app.include_router(daily_report.router)
    secret = "k" * 40
    with TestClient(app) as client:
        assert client.get("/api/v1/daily-report/" + secret).status_code == 404   # no key configured
        monkeypatch.setenv("TRAFFICLIFT_REPORT_KEY", secret)
        assert client.get("/api/v1/daily-report/wrong").status_code == 404
        good = client.get("/api/v1/daily-report/" + secret)
        assert good.status_code == 200 and "Jar opener" in good.text and good.headers["cache-control"] == "no-store"
