# Phase 3 — event participation applications (draft, not releasable)

Tracking: #18. Base 673a7efe0358a292ba9fa9cc65ac472b7690f241 (0.1.5).
SDK released pin 0.3.2, Runtime API 1, same four capabilities. No deployment,
release, other repository, workflow or lock changes. Proposed next version:
0.1.6 after paired contract/UX review (not tagged or published here).
Host RC19 is outside this PR.

## Scope and product decisions
- Distinct from staff/team role applications (Host roadmap) and official events.
- Add optional `participationMode: direct_join | application_required`, independent
  of visibility; omitted/default mode preserves old serialized config and create
  fingerprints. Optional `applicationQuestions` list: up to five stable IDs,
  45-character labels, required/optional, 500-character answer limit. No answers
  in public Event state or history. Warn users not to provide personal information.
- Initial candidate enables only native one-time events, before start. Recurring
  scope (series membership vs occurrence) is explicitly unresolved; reject
  application-required recurring events. Imported/legacy events cannot opt in
  until share-code semantics are reviewed. Direct Join continues for all.
- Private application access requires a current invitation; candidate treats it
  as permission to apply, not admission. Existing Direct Join invite responses
  unchanged. Owner must review this opt-in invite interpretation and whether to
  allow preapproval or application from a share code.
- Pending applicants occupy no seat. Full events reject new applications and
  approval. Current owner only (not arbitrary admins or event-team roles).
- Declined is terminal in this slice. Withdrawn or accepted-but-left may apply
  again with a fresh request, up to five attempts. Existing request replay never
  creates a new application. Review reapplication policy and rate limits.
- Applications close when the event ends/deletes, the session is cancelled,
  a private invitation expires/is revoked, or the advertised terms change.
  Reissued invitations have a new generation even in the same second; a
  previous application cannot become eligible again without fresh consent.
  Pause blocks new submissions and reviews without closing. Stale pending
  records immediately show Withdrawn and hide answers; the existing scheduler
  persists the closed state. Accepted history is distinct from current membership.
- Proposed conservative privacy policy: retain answers and question snapshots
  only while pending; redact on decision, withdrawal and automatic closure.
  Terminal records keep status, timestamps, actor, revision, submitted event
  title and bounded opaque request IDs but no answers or answer fingerprints.
  The applicant's historical title is a snapshot, not continuing access to
  renamed private events. Superseded request retries return current status
  without newer answers. Private reads use bounded check-only atomic storage
  transactions against the event, occurrence and returned application rows. Owner must review this
  retention choice and the overall account/data-deletion policy before rollout.
  Notification delivery remains a paired Host integration gate. The conservative
  candidate uses the existing best-effort DM pattern: one claimed attempt per
  accepted/declined decision, durable outcome and authoritative private status.
  No automatic resend after an ambiguous response; review that tradeoff.

## Model / concurrency
One bounded private row per event/member: `application.v1:<eventId>:<actorId>`.
Stable pair identity, monotonic revision, policyRevision, status, question and
answer snapshots while pending, bounded request IDs/fingerprints, decision metadata.
Terminal records redact answers and fingerprints. No extra
channels, roles, table or scheduler job. Event has an additive policy revision.
Application submission, withdrawal, and decline use compare-and-set across
the event and application (and occurrence when relevant). Acceptance extends
the existing EventService.update transaction with the application row, existing
event/occurrence checks, roster token and effect claim. It adds membership and
future-session participation atomically; reconciliation uses the same resourceKey
and occurrence keys. Existing resource reconciliation failure remains retryable
via the scheduler and verified effect-claim recovery; accepted means domain
admission, not confirmed Discord delivery.

## Candidate public API handoff
All actor-bound operations use trusted ctx.actor_id and ctx.storage; no actor,
guild, manager or admin flag accepted from payload. New management IDs:
- event-manager.application-preview.v1: eventId, optional answers; returns
  name, eventRevision, questions, normalized answers if supplied.
- event-manager.application-submit.v1: eventId, eventRevision, requestId, answers.
- event-manager.application-get.v1: eventId, own details only.
- event-manager.application-mine.v1: own summaries, no answer text.
- event-manager.application-list.v1: eventId, after cursor, limit (1–25); current
  owner only, returns private pending details and eventRevision, capacity, members.
  Render one application or a short page in Discord; never show technical cursors.
- event-manager.application-review.v1: eventId, memberId, eventRevision,
  revision (application), accept boolean. Private decision status,
  synchronizationPending; notificationState is pending, claimed, delivered or
  unconfirmed. notificationPending is a compatibility projection, not delivery.
- event-manager.application-withdraw.v1: eventId, revision (application).
- event-manager.application-notification-claim.v1: eventId, memberId, revision.
  Current owner only, trusted Host adapter continuation. Returns one send
  authorization with attemptId, exact recipient and expiresAt (120 seconds)
  or sendAuthorized=false. No answers, event title or DM body.
- event-manager.application-notification-result.v1: eventId, memberId, revision,
  attemptId, delivered boolean. Current owner and matching claim only. A
  successful Discord API response is delivered, not a read receipt; false
  records unconfirmed. Identical receipt retry is idempotent. No app revision
  bump for transport metadata, no new event/member/resource or notification row.

Create/validate/update/get remain version 1 and accept additive config fields.
Old edit payloads omitting the new fields preserve opt-in mode/questions.
The existing describe.v1 now returns an additive participationPolicy descriptor
with default, supported modes, eligible kind and limits outside defaultDraft.
Existing invitation list rows add participationMode only for opt-in events;
the Direct Join response shape remains unchanged.
No general schema editor field is added yet: do not expose an unsupported
mode through an older generic Host. Host must negotiate capability by manifest
contracts, adapt compact Builder/Edit/Preview, and preserve fields. Never
configure application_required through an unpaired Host.

## Host / SDK handoff (Mainchat)
Exact RC19 read-only source references (3816966f9d51c6aeff8d5da39ca39e654af9fcae):
`cogs/event_manager.py` (call, compact builder and navigation),
`cogs/event_attendance.py` (invitation and private consent UI),
`services/public_event_cards.py` (public card projection/Join),
`services/my_event_channels.py` (existing managed My Events projection),
`hosts/gamerhq/skill_resources.py` (event-manager areas are deliberately private
even for Public Events; membership-based access),
`skill_runtime/contracts/context.py` (SDK actor, storage and resource contracts).
No changes to those files.

### Extend the existing editor; do not build a parallel event tool

Owner clarification 2026-12-10: GamerHQ already has an event creation tool.
Both the persistent Create Event button (EventSkillHubView) and /lfg create call
`cogs/event_manager.py:open_editor`, which constructs
`cogs/event_editor.py:SkillEventEditor` from describe/get and the existing schema.
Keep that exact route, the four selects and five primary buttons, existing
requestId, draft, validate/create/update/get, save and reconcile. Do not add a
slash command, independent event creator, new public board, scheduler or table.

Add Participation in the existing Event settings / SettingsView submenu:
- use the additive describe.v1.participationPolicy descriptor, negotiate all
  application contract IDs; hide the setting for incompatible pairings;
- use Direct Join by default; Application Required only for supported native
  one-time events. Edit optional questions in a nested transient DraftPage.
  Copy the question list when opening a submenu; Back/Cancel discard edits.
- Apply changes only to the original draft; existing Preview validates the
  full payload, displays the participation method and question count/text;
  existing Confirm calls exactly the same create/update and reconcile.
  Reuse preview invalidation, owner/guild guards and stable creation request ID.
- When switching to Direct Join, send explicit direct_join and empty questions;
  old clients omitting both fields preserve saved mode/questions. Never invent
  a second create request ID. Existing registered players keep their roster and
  event IDs; only future joins require application. Enabling on an already
  started/cancelled or converted recurring event is rejected at preview/save.
- Use ParticipantsView's existing member selector/invite behavior; do not add
  new players directly to the roster. Opt-in invite rows carry participationMode
  for the existing InvitationView to display Apply instead of Accept.
- Extend EventActions with Manage Applications (current owner only) and member
  Apply/status, inside existing navigation. My Events can show a private
  Applications submenu using application-mine; do not create a new command or
  persistent channel. Continue to show accepted applicants in existing My Events.
- In the existing public card projection, update the Join label/action in place
  for application events; legacy Join callbacks still recheck current saved
  mode. Do not publish a second card or duplicate an event resource.

Required regression: drive the existing Create Event and /lfg create entry
points through the same SkillEventEditor; exercise edit, Back/Cancel, stale
preview, lost create response, public/ private admission and old clients.
Assert one Event, one logical resource key/card/channel and occurrence identity,
and one member registration after approval. Keep existing compact UI snapshot
unchanged for Direct Join; extend only the opt-in presentation.

1. Use existing trusted actor and guild context; re-check current guild
   membership, current owner and live event revision on every action. Use
   current readiness/public-event policy and existing visibility rules.
   Private invite flow presents Apply (not direct Accept). For legacy code,
   preserve Direct Join and never use code as an application bypass.
2. Public card and all Join surfaces render Apply for unregistered users of
   application events; accepted users retain existing leave/session controls.
   Older hosts receive a safe refusal from the Skill. Keep public posts free of
   answer/status/member application details. No extra permanent channels.
3. Private ephemeral Apply wizard: questions -> Preview -> Confirm, stable
   request ID; Cancel/Back without mutation. Private My Events/My Applications
   status and Withdraw. Host-only paged review with current revisions, explicit
   confirmation; old host loses review after transfer. Never trust actor from
   component payload; never expose raw IDs in normal UX.
4. Existing SDK DiscordPort has no DM delivery method. Reuse the current
   cogs/event_manager.py:notify_invited pattern (tenant guard, verified member,
   member.send, no mentions, best-effort failure handling); extend its private
   delivery helper, not a new notification bot, worker or queue. After the
   decision is committed, call application-notification-claim as the trusted
   current owner, verify exact non-bot recipient still belongs to the guild,
   and if sendAuthorized and the claim has not expired, issue one DM:
   "Your event application in [guild name] has an update. Open My Events →
   Applications in the server." Escape guild name; do not include event title,
   answers, status, raw IDs or mentions. Call application-notification-result
   with the exact attempt ID and decision revision; true only after successful
   Discord send, false for rejected/uncertain delivery. Never send again on
   receipt retry. Do not retry an ambiguous send even if the SDK/Discord
   response was lost. Claim expiration is unconfirmed, not a new send grant.
   An untouched pending decision may be claimed from the existing private
   Manage Applications view after restart. No background DM scan, new
   scheduler job or separate notification store. Status remains accessible
   if the recipient blocks DMs or the Host crashes; guild access still
   requires current membership. A new applicant attempt supersedes old
   receipts. A host transfer revokes old owner access; an already issued
   external send cannot be recalled.
   Reuse existing Host resource reconcile and public card sync after acceptance;
   execute reconciliation independently of notification success. Report saved
   membership, Discord synchronization and best-effort DM as separate outcomes.
   Never report delivery before a successful receipt. No new resource identity
   or rights grant. No notification on withdrawal or automatic closure in
   this slice; host reviews pending applications in the existing UI.
5. Check every member/manager path (compact card, /lfg join, invites, join code,
   occurrence editor, attendance, generic management/Web) and privacy/tenant
   routing. Keep old Host and Skill pairing until reviewed. Host-side tests
   must verify effective Discord access, private UI and stale callbacks.
   RC19 hosts/gamerhq/web_platform.py: MEMBER_EVENT_CONTRACTS currently lists
   only existing member event operations. Unlisted management calls go through
   the manager gate (including trusted actorless service operations). Add the
   seven member-facing application IDs only after review; keep the two
   notification claim/result contracts behind the trusted Host adapter, not
   browser-facing routes or generic member allowlists. Never wildcard
   the prefix or expose general event get/list/create/update to member callers.
   The existing _require_member checks the caller; paired Host must also
   verify applicant is a current non-bot guild member before acceptance and
   enforce the existing public event policy. Web actor ID comes from the
   authenticated service header, not browser payload. Until this pairing is
   tested, do not expose application endpoints in Web. The RC19
   GamerHQSkillStorage.transact supports empty writes for snapshot checks;
   SDK/Host capabilities remain unchanged.
6. Agree recurring application scope, invitation behavior, decline/reapply,
   answer retention, notification semantics and existing member behavior before
   integration. Do not implement official events, XP, Event Team or brackets.

## Migration and rollback
Existing event/occurrence keys and schema unchanged; omitted mode is Direct Join,
no bulk migration. Only new opt-in events gain policy metadata and application rows.
Legacy import stays unchanged. Test exact paired installed wheel and restore.
The private invitation-generation map lives on the existing event only while
needed; it is not a new invitation store. Direct Join remains unchanged.
Older 0.1.5 ignores application rows and cannot parse opt-in config, so do not
downgrade against an upgraded writable store. Use matching pre-upgrade backup
only after reviewing subsequent domain/resource effects; otherwise fix forward
or design a reviewed lossless reverse migration. Never erase answers/history or
remove membership to make rollback convenient. Keep all existing backups.

## Manual Discord acceptance (only Mainchat-controlled Staging)
- Two independent member accounts, host and unrelated user; verify both direct
  public/private and recurring flows before and after upgrade.
- Create public application event, zero/required/optional questions, Back/Cancel,
  Preview/Confirm; duplicate click and stale forms, no public answer leakage.
- Pending user has no participant access; second unrelated member cannot read
  responses; owner-only private review; accept/decline/withdraw, full and
  competing approval, retry, host transfer and permissions after leave.
- Private event: no visibility/access without valid invitation; revoked/expired
  invitation must not admit; old Accept, Join and code do not bypass approval.
- Verify identical area/card/voice keys, no duplicate registration after
  restart or failed Discord synchronization; DM blocked fallback to status.
  Verify two concurrent claim attempts, lost claim response, crash after send
  before receipt, expired claim, repeated receipt, non-guild member/bot,
  owner transfer and stale callback after reapplication. Never send another
  DM for claimed/delivered/unconfirmed; pending can be recovered in existing
  Manage Applications. No external send from browser or synthetic tests.
- Edit terms, change mode, pause, delete, 72h cleanup; validate old interactions
  and history, no unrelated resources altered. Verify a separate tenant cannot
  discover or mutate applications. Restore from matching backup offline.
- Repeat full installed-wheel Host/SDK matrix and review exact candidate hashes.
  No release, live deployment or acceptance is authorized by this draft.

## Final Skill handoff — 2026-12-10

Status: PHASE_3_DRAFT_TESTS_PASS. The implemented Skill scope is frozen
for review; no further product features are needed for this candidate.
The PR is a draft, not an approved release or deployment. Mainchat owns the
decision to start integration. All source changes stay in this Skill repository.

### Immutable implementation evidence

- Implementation commit: `b489745ceaa6aba26090fbd5c02426786f05d28f`.
- Base / unchanged main: `673a7efe0358a292ba9fa9cc65ac472b7690f241`.
- Draft PR: https://github.com/Duy-Phan96/gamerhq-skill-event-manager/pull/19
- CI: https://github.com/Duy-Phan96/gamerhq-skill-event-manager/actions/runs/48551914770
  completed SUCCESS for the implementation commit.
- Python 3.12 and 3.14: 125 tests each, including conformance and existing
  regression suites. pip check and wheel/sdist packaging PASS.
- Installed-wheel CI: 80 Host tests and 2 subtests PASS against immutable
  Host checkout `f4dc4ffcfb069b8bf7a1cd0a3984323fc88b7334`, not RC19.
- Isolated Docker probe PASS; gatewayStarted=false. Candidate CI-only wheel
  SHA256 `7fe0d63af78aa3b43f2599d981d0cc4ed2bcb5c14b2b616262583e30e4851271`;
  image SHA256
  `f5093cdbf6d666076b1fc3a7d8b58ea16a616487b96d1e39e1be20a8785c0b8f`.
  These identify test artifacts only, not a released 0.1.6.
- SDK 0.3.2 published wheel SHA256
  `afd992d56d81eccea2db35ea2fd3e7650842e0c13ce1b3999b2e2e2f235f2f9f`.
  Runtime API 1 and four existing capabilities unchanged.
- Complete GitHub comparison inspected: all 12 changed files; patch added
  and deleted line counts match metadata. No added trailing whitespace,
  space-before-tab indentation, conflict markers or extra blank EOF lines.
  Local `git diff --check` is **not** executed: the workspace has Git but
  cannot resolve github.com and has no private repo checkout. Re-run in the
  authorized checkout before approving.
- Documentation-only follow-up commit changes this handoff and
  integration.json, not the implementation. Its own exact-head CI and
  comparison must also be checked via PR #19. No manual Discord tests run.

### Product review: bounded first slice, not approved by implication

The defaults below are candidate decisions, not newly granted owner approval.
Review them together rather than expanding scope before integration.

| Topic | Candidate behavior | Deferred alternative |
| --- | --- | --- |
| Recurring / imported events | Direct Join only | Explicit series vs occurrence application policy; legacy share-code consent |
| Private events | Current invitation permits applying; never bypass review | Preapproval or access by share code |
| Questions | Zero to five; optional or required; bounded free text | Templates, attachments, sensitive personal data |
| Capacity | Pending uses no seat; new applications and approvals blocked when full | Waitlist or reservations |
| Decision authority | Current event owner only; existing host transfer | Staff override or Event Team |
| Reapplication | Declined terminal; withdrawn/accepted-but-left may reapply, at most five attempts | Host reopen / other limits |
| Existing members | Keep membership and session registration | No forced reapplication |
| Retention | Redact answers on terminal state; keep status and submitted title | Account erasure/retention policy review |
| Notice | Best-effort private DM for accept/decline; no ambiguous resend | Guaranteed delivery / audited retry design |

### Mainchat integration sequence and stop conditions

1. Preserve RC19 and the independently tracked VPS/release work. Start a
   separate reviewed successor integration only after Mainchat authorizes it.
2. Check exact draft head, all CI, and local `git diff --check` from the
   authorized checkout. Confirm the bounded product scope above. Freeze
   approved Skill source; do not silently reuse the 0.1.5 release identity.
3. Implement companion Host adapter in its owning repo: extend the existing
   builder/settings, public card, invitation, My Events and EventActions.
   Use the existing resource reconciliation and DM helper. No parallel event
   creator, new commands, duplicate cards, channels or scheduler. Gate all
   new operations on the complete manifest contract set and trusted actor.
   Do not expose notification claim/result through browser management routes.
   If a new public SDK contract proves necessary, stop and review it first;
   no such change is needed for the candidate design.
4. Qualify exact paired source with the existing installed-wheel matrix and
   new adapter tests (including the no-duplication, authorization, privacy,
   failure and retry cases above). Pairing with the older CI Host is regression
   evidence only; it is not acceptance of the RC19 successor. Capture exact
   commits, hashes, companion PRs and approvals in integration metadata.
5. Follow existing independent Skill release policy only after review,
   then approved Host pin/migration, Web if authorized, staging qualification,
   and production approval as separate Mainchat-controlled steps. Do not
   activate application_required until compatible UI and access gates exist.
   No deployment or release permission follows from this handoff.
6. For rollback, test a matched pre-upgrade backup and review intervening
   events/membership/Discord effects. No destructive downgrade, data deletion,
   permission expansion or replacement of resource identities. Stop on any
   mismatch, missing companion, unclear owner decision or failed test.

Do not declare PHASE_3_READY_FOR_INTEGRATION until the independent checkout
gate and remaining decisions/dependencies are explicitly reviewed. This
handoff is sufficient to start that review; it is not live acceptance.
