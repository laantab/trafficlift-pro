# Instagram Reels handoff

December 7, 2026, Pacific time. The code is on `main` and live on Render (commit `ae85ea5`), but Instagram posting is **off**: there is no posting key yet, so nothing can post.

## What was built

| Piece | Where | State |
|---|---|---|
| Instagram connection and Reel queue | `backend/instagram_publisher.py` | On the branch. Uses Meta's "Unified login" setup (`graph.facebook.com`). No Facebook Page is needed, but the Meta app must sit in a business portfolio. |
| Autopilot option | `backend/autopilot.py`, `static/campaigns.html` | On the branch. New "Post to your Instagram account as a Reel" box, with a connect link and status line. |
| One finished video to Instagram | `POST /api/v1/instagram/campaign/{job}` | On the branch. Same rules as the Facebook one. |
| 30-day plan videos | `backend/growth_instagram.py` | On the branch. Off until `POST /api/v1/growth/instagram/settings {"auto": true}`. There is no screen for this, the same as Facebook. |
| Daily email | `backend/daily_report.py` | On the branch. Adds "INSTAGRAM REELS BY STATUS". |
| Tests | `backend/tests/test_instagram_publisher.py` | 7 pass. The rest of the suite fails the same tests before and after this change. |

## How posting works

Instagram does not take an upload when the app uses Instagram Login. It fetches the video from a web address. Each Reel gets `/api/v1/instagram/media/<random>.mp4`, which works only while that Reel is being sent and stops as soon as it is done. Instagram then checks the video, and the Reel is published once it reports `FINISHED`.

States: `scheduled`, `uploading`, `submitting`, `published`, `published and tracked`, `failed` (nothing posted, safe to queue again), `check profile` (may be public, do not post again without looking).

There is no sign-in screen in TrafficLift. Meta's dashboard makes a posting key that does not expire, and the key and the account number are read from the site's private settings.

## What changed part way through

The first version used "Instagram Login" (its own sign-in, `graph.instagram.com`, a 60-day key). Meta stopped offering that to apps created after late October 2026; new apps only get "Unified login". The code was rewritten for it on December 7.

## Set up at Meta on December 7, 2026

- Meta developer account under laantab@gmail.com (Lonnie Brown). Phone verification kept failing; a card saved in Meta Pay got it through.
- App **TrafficLift Reels Poster**, app ID `4578239199100760`, use case "Manage messaging & content on Instagram". Unpublished (development mode), which is enough for his own account.
- Business portfolio **Automated Media Group LLC**, not verified, connected to the app.
- Login configuration "Instagram API (Unified Login)", ID `1761825312392199`, made from Meta's template. It includes more permissions than posting needs (ads, messages, comments).
- `laantab1` added as Instagram Tester and the invite accepted. Its account number is `17841411217180618`.

## Where it stopped (December 7, late afternoon)

- `INSTAGRAM_ACCOUNT_ID` is set on Render to `17841411217180618` (`laantab1`). `INSTAGRAM_ACCESS_TOKEN` is not set.
- Meta would not give `laantab1` a key. Adding it to the Automated Media Group LLC portfolio fails with: "This Instagram profile is in another business portfolio that has a restriction, so it can't be added." Nobody has identified that other portfolio.
- The fallback was his second account, `4yourhealthnow`. He could not sign in to it: he does not know the password and the reset did not go through (Instagram asked for an "I'm not a robot" check, then he reported it said it could not reset).
- What is needed to finish: one Instagram professional account that can be added to the portfolio. Then add it as Instagram Tester, accept the invite, click Generate token, put the key and that account's number on Render.

## Still to do before it works

1. In the Meta app, Use cases, Customize, API setup with Unified login, section 2: click "Generate token" next to `laantab1`. Lonnie copies it; it is a secret.
2. On Render, add `INSTAGRAM_ACCESS_TOKEN` (the key) and `INSTAGRAM_ACCOUNT_ID` = `17841411217180618`. `RENDER_EXTERNAL_URL` is set by Render and is used as the site's public address; `TRAFFICLIFT_PUBLIC_URL` overrides it.
3. Send one test Reel and look at it on the profile. Then tick the Instagram box in Autopilot, and turn on the daily plan with `POST /api/v1/growth/instagram/settings {"auto": true}`.

## Not verified

- Nothing here has run against Instagram itself. The API details come from Meta's documentation as read on December 7, 2026.
- Whether `laantab1` is a professional account was judged from its menus (it shows a professional dashboard), not confirmed in its settings.
- The older Facebook posting uses a different Meta app, made under a Facebook login nobody has identified. The Keep It Real Now Page (0 followers) belongs to that login too.
- The account chosen was `laantab1` (38 followers). His other account is `4yourhealthnow` (24 followers), which was not signed in on his browser.
