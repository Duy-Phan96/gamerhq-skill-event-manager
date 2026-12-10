# Official Events — Phase 4 domain foundation

Source: GamerHQ Host issues [#459](https://github.com/Duy-Phan96/GamerHQ/issues/459)
and [#463](https://github.com/Duy-Phan96/GamerHQ/issues/463). Owner continued after
the explicit request for separate Skill development. Skill main base:
`8744b9f1bc4ba6aa5878ea94bc538062bcd9d534`, includes Phase 3 PR #19. Host RC20 PR #457 remains
untouched. Host recruitment draft #460 is independently qualified. No release,
tag, SDK changes, new capability, deployment or live permission changes.

## This slice (not a usable public feature)

- Canonical internal Event record has an additive top-level `official: true`
  only for official creation through the internal EventService keyword.
  Ordinary events omit it; existing config, event IDs, resource keys, scheduler,
  occurrence model, membership, invitations and Phase 3 applications remain.
  Creation fingerprints distinguish official from ordinary requests; original
  actor and resource identity survive reassignment.
- One assigned organizer uses the existing ownerId, not a second organizer
  roster. Internal revision/effect/roster-checked reassignment requires an
  existing permanent member. No implicit admission, role grant or new private
  access. Retains previous event change record and occurrence history.
- Official organizer cannot leave and automatically hand authority to a regular
  player. Explicit reviewed reassignment first, or normal empty-event deletion
  if no participant remains. Ordinary events retain existing host transfer.
- Existing public management operations do **not** accept official flags or
  expose reassignment. Internal functions are domain seams only, not authority
  boundaries. No describe/manifest change or user activation in this slice.
  Do not seed official records in production or release this as a usable feature.
  Before public enablement, guard every existing official-event read and mutation
  path, including generic management, application review, owner departure,
  occurrence transitions, cleanup and old clients.

## Authorization contract dependency

SDK 0.3.2 `SkillContext` has trusted guild_id and actor_id; PermissionPort checks
static declared Skill capabilities, not the current member's permissions.
DiscordPort.get_member returns role IDs and is_bot via discord.members.read;
it does not report owner/administrator, and the current Host adapter uses
cached membership when available. Thus it cannot establish fresh owner/admin
and reviewed role mapping by itself. A future paired public authority contract
must provide fresh tenant-/actor-bound evidence derived by trusted Host from
current owner/admin or the exact configured Event Manager role. No privilege
assertions from client JSON, role labels, actorless fallback, or a duplicate
role mapping inside Skill. Keep capability additions/versioning explicit;
coordinate SDK owner if needed. Do not silently add dynamic capability IDs.

Prefer the existing editor/describe/validate/create/update/get path, additive
official field with explicit capability negotiation, and an actor-scoped
assignment/list operation only after review. The official classification is
not visibility or application mode; private events remain private. Ordinary
members can join/leave/apply to an official event normally. Owner/admin can
review assignment to an eligible, already admitted organizer; organizer manages
only own official events and no unrelated private data. Revoked roles, departed
organizers, late permission changes, concurrent mutation, host transfer and
pending application/notification authority require paired tests. Current
Phase 3 owner-only application review remains unless explicitly changed.

## Host / release gates

Do not deploy the domain seam alone. Mainchat owns release integration after
the accepted RC20 successor; branch PR must remain draft until reviewed.
Existing Event Builder, My Events and public cards are reused, no new member
slash commands or event database. Review safe dashboard scope and existing
confirmed publisher. Pair exact accepted SDK/Host/Skill bytes, run both Python
versions, conformance, packaging and installed-wheel Host CI. Live staging
privacy/role revocation, restart, backup and rollback acceptance are separate.
Do not downgrade to a Skill that ignores official metadata or transfers official
ownership automatically after enabling the feature. No Phase 5 XP grant.

## Paired authorization candidate (supersedes foundation-only API status)

Host source PR #460 commit `338486fa6cbc1b8a5a2a23d2e9c67e122daac1ec`
proposes optional `SkillContext.management_authority`, bound to an active
trusted management invocation. Policy IDs `event-manager.official.organize.v1`
and `event-manager.official.administer.v1`; subject eligibility only after
Host administrator authorization. Old SDK missing port or actorless user
writes fail closed. No SDK release or capability grant has occurred.

Existing describe adds officialPolicy only for authorized actors; existing
validate/create accept boolean official after authorization. Update/validate
of existing event preserves immutable classification, requires current official
manager, and uses existing optimistic concurrency. Generic management writes,
occurrence writes, Phase 3 host review/notification and private official reads
are gated. Member attendance/application/invitations retain existing domain
consent checks; attendance-plan ignores client manager flag for official events.
Actorless list/get/history/reconcile remain trusted Host projections only,
not exposed to unauthenticated member clients. Paired Host must review every
transport, especially reconcile after private departure (use trusted projection
continuation, not actor-supplied impersonation).

New additive contracts `official-mine.v1` (current organizer own, admin all;
summary only), `official-reassign-preview.v1` and `official-reassign.v1`
(eventId, revision, organizerId as canonical decimal string; administrator
and current eligible already admitted target; stable event identity). No
public form or Web activation until paired UI/transport, released SDK bytes,
exact installed-wheel integration and approved live acceptance. Authority is
rechecked before each operation; Discord role changes cannot be atomic with
Skill storage and need staging race/role-revocation tests. Keep Phase 3 owner-only
application semantics. No new scheduler or XP grant.

Actor-bound list/get presentation now includes canManageOfficial and
canReassignOfficial on official records only. These hints come from current
Host policy, are never persisted or accepted as authority, and are omitted
from actorless projections. They allow the existing Host UI to hide controls
for revoked/unassigned organizers. Every mutation still repeats authority
checks; neither hint is a caller credential.

## Exact paired offline gate (candidate only)

Independent PR-only read-only workflow `.github/workflows/official-pair.yml`
builds the SDK from the isolated Host qualification snapshot `ae36170fe727d417a7d40a96bc11c6b03299055a`
and the Skill from the exact PR head, installs both candidate wheels and
runs Host-side tests under Python 3.12 and 3.14. Host fixture is copied into
the checked-out Host test directory, not included in the portable Skill.
The paired test uses distinct synthetic tenant DBs, real runtime dispatch,
role revocation after preview, forged/actorless denial and private event
visibility. Only the Discord role inspection boundary is simulated; no live
permissions or resources are changed. Workflow has no release/tag trigger,
write permission or publication step. Candidate wheel bytes have existing
unreleased version labels; evidence includes exact source SHAs and wheel
hashes, not a released package identity. Actual successor and independently
versioned release acceptance remain separate.

Paired CI 48586065432: both interpreters built/imported the candidate wheels
successfully; 101 existing tests passed on each, but the additional tenant
isolation fixture failed before its assertions with SQLite mode=rw because
it bound a nonexistent database. Correct the fixture using the Host's real
GuildTenantStore.provision/scope lifecycle with independent temporary files.
Do not change runtime/database safeguards, weaken assertions or treat the
failed run as paired acceptance. Rerun the same matrix on corrected fixture.
