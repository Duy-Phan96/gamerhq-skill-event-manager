# Progressive enhancement

Preserve working behavior and established UX by default. Extend existing systems
incrementally rather than replacing them wholesale.

For every feature in Host, Skills, Web and future platform components:

1. Inspect existing functionality and user experience before changing it.
2. Identify the smallest compatible extension and reuse existing services/controls.
3. Preserve established interaction patterns and terminology.
4. Avoid broad redesigns unless explicitly requested.
5. Document unavoidable breaking UX changes and compatibility implications.
6. Explain alternatives before implementing major changes requiring product-owner
   decisions, and obtain that direction before adopting a new product flow.
7. Add regression tests for previously supported workflows, including retries,
   revisions, authorization and retained identities where affected.

Keep recurrence, validation, membership, persistence and lifecycle portable and
Skill-owned. Preserve public schema and Management APIs so Host/Web can retain
their established presentations without private imports or duplicate domain logic.
An architecture change does not authorize a wholesale user-interface replacement.

Owner request: restore compact Event UX without architecture rollback, tracked in
[Host #208](https://github.com/Duy-Phan96/GamerHQ/issues/208). This policy change
does not change runtime code, public contracts, release descriptors or deployment
approval. Record live acceptance separately from offline regression evidence.
