# Shared exact-media posting protection

All five publisher adapters claim file bytes in one persistent SQLite ledger before sending: YouTube, Facebook, Instagram, direct Pinterest, and Buffer (Pinterest, X and TikTok). A renamed file or another job ID cannot bypass the claim. Independent platforms may receive the same media. Pinterest deliberately shares the conservative owner scope across direct and Buffer routes and across boards; multiple Pinterest accounts or reconnects can produce a safe false positive.

Buffer now atomically changes scheduled rows to sending. A second worker cannot claim a stale queue snapshot. Unconfirmed direct submissions are not reset by scheduling again. Every attempted send remains reserved if the process crashes or a response is lost. YouTube keeps its existing resumable-session reconciliation; a saved session resumes without initiating a new upload.

The owner-only /api/v1/post-safety endpoint shows recent claims. Submitted means the adapter returned; it does not assert public visibility. No automated release, deletion, or forced repost endpoint exists. Restore a missing activated ledger from backup; never delete it to obtain a fresh allowance.

Legacy rows with available media are conservatively checked before new sends. Old deleted media and posts made outside TrafficLift cannot be reconstructed from titles. This protects exact file bytes, not perceptually similar re-encodes, new renders, or external manual posts. Previous published content is not removed. Keep independent browser/manual posting routines paused where Buffer owns distribution.

The shared ledger works across clients using the same deployed TrafficLift storage. Separately hosted copies with independent databases do not coordinate. Do not copy a live SQLite database through Google Drive as a locking mechanism.

## Desktop and assistant bridge follow-up

Use Lonnie Business on Google Drive for shared context and verified handoff reports. Use a central transactional task queue on the existing server for execution ownership, not a Drive document lock. Jobs need an idempotency key, an atomic single owner, durable outcomes and a hold after an uncertain result. Do not promise exactly-once external effects: the provider may accept a send while its response is lost.

The desktop should make outbound authenticated polling requests. Start with allowlisted read-only status tasks, never arbitrary shell strings or executable instructions from documents. A worker credential must be scoped, revocable, kept outside Drive and source control, and activated only after owner review. Neither assistant receives the other's private live chat or credentials. Both need an explicitly connected queue tool or supported browser interface; reading Drive does not automatically connect them.

Before retiring the laptop coordinator, verify the physical desktop, persistent startup, access, one successful harmless task, and restart recovery. The dormant Codex Cloud checkout is not an always-on desktop worker. Preserve Render's existing schedules; reconcile overlapping local/cloud schedules rather than creating another posting runner.
