# Event Manager repository instructions

This repository owns portable Event Manager configuration, recurrence,
occurrences, participation, lifecycle, persistence semantics, validation,
Management APIs, schema, migration compatibility, tests and independent releases.

Use only public `skill_runtime` contracts. Never import Discord.py, private Host
modules, another Skill implementation, credentials or a production database.
Host adapters own authorization, Discord resources/delivery and infrastructure.
Web renders the declared schema and must not duplicate domain behavior.

Keep Skill ID `event-manager`, contract IDs and storage prefixes stable.
Use revision-checked atomic writes and stable creation request IDs. Separate
event membership, occurrence participation and occurrence attendance. Preserve
history and existing references. A recurring Event owns one logical resource key;
individual occurrences must never claim independent persistent event areas.

All tests are offline, use synthetic data and run through pytest. Run source
portability/conformance, packaging, `pip check`, tests and `git diff --check`.
Keep Python 3.12/3.14 CI green. Document limits honestly; degraded readiness must
not be reported as live acceptance or production success.

Cross-repository work is authorized by the owner's platform transformation
request of 2026-11-02 and tracked in Host issue #172. Use dedicated branches/PRs
in each owning repository. Public contract release order is Host SDK → Skill →
Host adapter/pin/migration → Web → staging → approved production. Record immutable
dependencies and companion PRs in `integration.json`. No production rollout,
destructive migration, credential change or permission expansion is authorized
by a successful local test or Skill release.

Read README.md, ARCHITECTURE.md, ROADMAP.md and RELEASE_POLICY.md selectively.

## Progressive enhancement

Preserve working behavior and established UX by default. Extend existing systems
incrementally rather than replacing them wholesale. For every feature: inspect
existing functionality and UX; find the smallest compatible extension; preserve
interaction patterns and terminology; avoid broad redesigns unless requested;
document unavoidable breaking UX changes; explain alternatives before major
changes requiring product-owner decisions; add regression tests for previously
supported flows. Apply this across Host, Skills, Web and future components.
Follow [development policy](PROGRESSIVE_ENHANCEMENT.md). Host UI compatibility
does not transfer domain ownership out of this Skill.
