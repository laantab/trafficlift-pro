# Approved pilot spending controls

The owner approved a December 16, 2026–February 13, 2027 pilot, America/Los_Angeles.
Each fixed 30-day period allows at most $50: $25 writing, $10 research and $15
held in reserve. There is no automatic way to release the reserve. No paid ads,
premium video generation, subscriptions, purchases or other existing account
usage are authorized by this control.

The PDF Ideas page provides Activate and Pause controls. Both require the existing
owner authorization and exact Origin. GET /api/v1/pilot-budget is owner-only and
no-store. Activation creates a persistent policy and does not trigger a provider
request, create content, schedule a post or approve a guide. Repeated activation
never resets the ledger or moves the dates. Once configured, pause and expiration
stop wrapped paid operations. Before initial activation, existing manual flows
retain their behavior.

SQLite pilot-budget.sqlite3 lives in the existing persistent studio storage.
BEGIN IMMEDIATE reserves integer cents before network work, serializing processes
and threads. A reservation survives errors and crashes and is never refunded
automatically. Reservations are upper bounds, not invoices or verified actual
charges. Unknown model/input/output bounds and custom OpenAI endpoints fail closed.
GPT-4o text calls are bounded to 4,000 output tokens, 16,000 UTF-8 bytes of variable
input plus the fixed guide prompt, and no SDK retries; $1 is held per attempt.
Basic Tavily search holds $0.02 per attempt, including retries on the existing
product discovery path. Free credits are conservatively counted at that ceiling.

Pricing checked December 16:
- https://developers.openai.com/api/docs/models/gpt-4o : $2.50/M input, $10/M output.
- https://help.tavily.com/articles/8816424538-pricing : $0.008 per credit.

Coverage is PDF guide writing, writer connection checks, PDF Ideas Tavily searches,
the shared winning-product Tavily adapter and Reddit trend searches. This is NOT
a global OpenAI/Tavily account billing limit. Other app writers, external tools,
video providers, legacy agents, subscriptions, hosting and taxes are outside this
ledger. Do not send pilot work through an unwrapped provider path. Review pricing
before changing models or adding tools. No automatic fallback to an unknown model.

The Blog Writer now offers a separate researched-draft workflow: activate the
budget, choose a planned general practical article, supply two rights-cleared
WordPress image IDs, and prepare one draft. It retrieves up to three source
excerpts and relevant published internal article links, reserves $1 for bounded
writing, and saves the attempt before calling the writer. An identical request
or a parallel tab cannot create a second paid attempt. Failed/uncertain attempts
remain inspectable; no implicit retry or publication occurs. The quality report
lists structural failures, source citations, internal links and local 12-word
passage overlap with existing articles. Web-wide originality and factual accuracy
are explicitly NOT verified. High-stakes topics require specialist review. The
owner reviews the evidence and media before accepting the draft into the existing
ready-to-publish queue. Unknown links or failed quality checks block acceptance.

This feature does not implement scheduled blog writing, independent PDF editorial
review, store listing creation or a fully automated PDF-to-store pipeline. Existing
review and publishing requirements remain. The local pilot coordinator must inspect
this server ledger and avoid overlapping existing schedules; it must not mistake
local prompt instructions for enforcement of remote billing.

Validation: test_pilot_budget.py covers concurrent exhaustion, held reserve,
fixed periods/end date, pause/restart persistence, unknown cost bounds, timeout
retention/no retry, owner authorization and cross-origin denial. Existing PDF,
blog and trends suites run in CI without live provider calls.
