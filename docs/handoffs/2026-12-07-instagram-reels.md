# Instagram Reels handoff

December 7, 2026, Pacific time. Code is on the branch `instagram-reels`. It is **not** on `main` and **not** live. Nothing has been set up at Meta or on Render yet.

## What was built

| Piece | Where | State |
|---|---|---|
| Instagram connection and Reel queue | `backend/instagram_publisher.py` | On the branch. Uses the Instagram API with Instagram Login (`graph.instagram.com`), so no Facebook Page is needed. |
| Autopilot option | `backend/autopilot.py`, `static/campaigns.html` | On the branch. New "Post to your Instagram account as a Reel" box, with a connect link and status line. |
| One finished video to Instagram | `POST /api/v1/instagram/campaign/{job}` | On the branch. Same rules as the Facebook one. |
| 30-day plan videos | `backend/growth_instagram.py` | On the branch. Off until `POST /api/v1/growth/instagram/settings {"auto": true}`. There is no screen for this, the same as Facebook. |
| Daily email | `backend/daily_report.py` | On the branch. Adds "INSTAGRAM REELS BY STATUS". |
| Tests | `backend/tests/test_instagram_publisher.py` | 7 pass. The rest of the suite fails the same tests before and after this change. |

## How posting works

Instagram does not take an upload when the app uses Instagram Login. It fetches the video from a web address. Each Reel gets `/api/v1/instagram/media/<random>.mp4`, which works only while that Reel is being sent and stops as soon as it is done. Instagram then checks the video, and the Reel is published once it reports `FINISHED`.

States: `scheduled`, `uploading`, `submitting`, `published`, `published and tracked`, `failed` (nothing posted, safe to queue again), `check profile` (may be public, do not post again without looking).

The login token lasts 60 days and is renewed by itself once it has under 20 days left.

## Still to do before it works

1. In the Meta app: add the Instagram product ("API setup with Instagram login"), add `laantab1` as an Instagram account on the app, and add the redirect address `https://trafficlift-pro.onrender.com/api/v1/instagram/callback`.
2. On Render: set `INSTAGRAM_APP_ID` and `INSTAGRAM_APP_SECRET` (the Instagram app's own ID and secret, not the Facebook ones). `RENDER_EXTERNAL_URL` is set by Render and is used as the site's public address; `TRAFFICLIFT_PUBLIC_URL` overrides it.
3. Merge to `main` (Render deploys by itself), then open Owner Studio, Autopilot, and use "Connect your Instagram account" while signed in to Instagram as `laantab1`.
4. Send one test Reel and look at it on the profile.

## Not verified

- Nothing here has run against Instagram itself. The API details come from Meta's documentation as read on December 7, 2026.
- Whether `laantab1` is a professional account was judged from its menus (it shows a professional dashboard), not confirmed in its settings.
- The account chosen was `laantab1` (38 followers). His other account is `4yourhealthnow` (24 followers), which was not signed in on his browser.
