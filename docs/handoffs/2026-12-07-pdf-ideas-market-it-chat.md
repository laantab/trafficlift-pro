# PDF Ideas, Market it and Product results handoff

December 7, 2026, Pacific time. This is a summary of the conversation and verified actions. All code is on `main` (last commit before this note: `33c0516`) and live on Render.

## What was built

| Feature | Where | State |
|---|---|---|
| PDF Ideas (find ideas, write guide, Editor-in-Chief, approve) | `/pdf-ideas`, `backend/pdf_ideas.py` | Live. Reddit comment counts are blocked from the server, so scores run a little low. |
| Market it | `/pdf-ideas`, on an approved guide | Live. Paste the store link; it drafts an X thread, a Pinterest pin and adds a blog topic to the Blog Writer. It posts nothing. |
| Add to the video maker | `/pdf-ideas`, inside Market it | Live. Adds the guide as a campaign product with its cover and printable pages. A guide carries its own opening lines (`hooks`), which take turns. |
| One finished video to Facebook | `POST /api/v1/facebook/campaign/{job}` | Live. Before this only Autopilot could send a campaign video to the Page. |
| Product results | top of `/analytics`, `backend/product_results.py` | Live. One row per product: views, counted clicks to the store, sales. Also the first section of the daily email. |
| Counted links | `/go/<code>` | Live. One per channel (x, pinterest, blog, video, other). Counts people, not preview robots, and only redirects to the saved store page. |
| Store orders | `POST /api/v1/store-orders/<private token>` | Live. Lonnie pasted the address into Payhip (Settings, Developer). Not confirmed: the page says "store not connected yet" until Payhip sends its first order. Buyers' details are never stored. |
| Blog standards and SEO checks | `backend/blog_writer.py` `standards()` | Live. A draft is refused until it meets them. Pictures are sized to the page. |

## First guide: Raising a Reader at 9 (idea 53)

- Approved for sale December 6. Payhip: https://payhip.com/b/oqrfw. Price changed from $9 to **$7.99** on December 7 to match his other guides. No test purchase has been made.
- Blog: https://keepitrealnow.com/how-to-get-your-9-year-old-to-read/ (WordPress post 216). Its three guide links use the counted blog link.
- X: six-post thread from @lonnie_bro15308, https://x.com/lonnie_bro15308/status/2129793928258048404. Post 5 still says "($9)" and uses the plain Payhip link. X posts cannot be edited. The thread is not pinned yet; he wanted a pinned post with the pay link.
- YouTube Short (Lonnie Brown channel): https://www.youtube.com/shorts/NVm8CpJxhmw. Facebook Reel: published on the Keep It Real Now Page (not opened to check). Both use the plain Payhip link, so their clicks are not counted.
- Pinterest: https://www.pinterest.com/pin/375276581494600957/ on Educational Gifts for Kids. Plain Payhip link, description only, no separate title.
- Video product id `95671f5feb46460094189acdac03031d`. Its destination is now the counted video link, so future videos are counted. YouTube and Facebook share that one link.
- Numbers at 3 a.m. December 7: Payhip 3 views, 0 orders. TrafficLift 2 clicks (1 blog, 1 was a test), 0 YouTube views.

## Other changes this conversation

- Four older blog posts rewritten to the blog standards with pictures inside: WordPress posts 206, 197, 157 and 84. Slugs unchanged. Old versions are in WordPress revisions. New stock photo is media 217.
- The guide's price decision: hold at $7.99 until the page has had about 100 views, then review.

## Open items

1. Pin the X thread (he has not said "pin it" yet).
2. Test purchase of the guide, which also proves the Payhip order connection.
3. Swap the plain Payhip link for counted links on the YouTube Short, the Facebook Reel and the pin, if he wants those clicks counted.
4. Email signup link: `https://keepitrealnow.com/#free-email-updates` lands at the top of the home page, not on the MailerLite form. Every blog post uses it. Waiting for his "go".
5. About page for keepitrealnow.com: offered, waiting for his "go".
6. Instagram is not connected in TrafficLift. TikTok is connected to the 4your Good Health account, a health channel, so the reading guide was not posted there.
7. Post a new guide video every few days; two unused opening lines remain.
8. A leftover branch `tmp-blog-rewrites` on GitHub could not be deleted from the work session. It holds only public blog text and is safe to delete.
9. Thirty-seven tests in `backend/tests` fail in the cloud work session with or without this conversation's changes (video-provider and listing tests). They were not investigated.

## Standing rules he set

- Every blog post follows his blog standards and has pictures inside it.
- Nothing is posted, published or priced without his say-so in chat. Sign-ins are his to do.
- Unpublished paid guide text never goes into this public repository.
