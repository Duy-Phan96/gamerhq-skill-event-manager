# Event Manager development handoff

## Verified baseline, 5 November 2026

- The Skill's default branch was at `41a7d968852453d815a52f2f03e4ccac7e93eff9`, also the commit for `v0.1.2`. The available release tags were `v0.1.0`, `v0.1.1` and `v0.1.2`. The Skill issue and PR search returned no open items at audit time.
- [0.1.2](https://github.com/Duy-Phan96/gamerhq-skill-event-manager/releases/tag/v0.1.2) is a published private prerelease. Both downloaded artifacts matched its `SHA256SUMS`. The wheel hash also matches the reviewed Host staging pin.
- [Release CI](https://github.com/Duy-Phan96/gamerhq-skill-event-manager/actions/runs/42060556456) passed on Python 3.12 and 3.14, including source portability, packaging, installed-wheel tests and a network-isolated Host image probe. On Python 3.14, 55 Skill tests passed with the pinned SDK 0.3.0 wheel and 47 Host boundary tests passed with the published Skill wheel and the exact Host checkout.
- [Protected Host promotion](https://github.com/Duy-Phan96/GamerHQ/actions/runs/42080734026) applied `29ecf575f3d865b0f32a9d82adf1b06d7969cdc9` with 0.1.1 and checked backup/restore, authority, Event state and resource mappings. The [Skill update](https://github.com/Duy-Phan96/GamerHQ/actions/runs/42091125550) and [history](https://github.com/Duy-Phan96/GamerHQ/actions/runs/42091666241) record 0.1.2 applied. [Restart](https://github.com/Duy-Phan96/GamerHQ/actions/runs/42091375190), [Gateway health](https://github.com/Duy-Phan96/GamerHQ/actions/runs/42091539603) and [post-restart smoke](https://github.com/Duy-Phan96/GamerHQ/actions/runs/42091601252) passed. The smoke receipt identifies the exact Host and Skill pair. These receipts establish the latest recorded technical staging baseline.

| 0.1.2 artifact | SHA-256 |
| --- | --- |
| `gamerhq_skill_event_manager-0.1.2-py3-none-any.whl` | `84121ae4e48c151ec9060faec70e1d262b3c961629c8cdaa535afcba96788465` |
| `gamerhq_skill_event_manager-0.1.2.tar.gz` | `66d463bca639f17df44c5bf9531298da679af20f60fce25e7b8ab3cdaeca252c` |

## Skill behavior and public API

One-time and recurring events share the same domain. New recurring events retain the selected first date independently of the repeat weekdays. IANA timezone scheduling uses the first fold during an overlap and advances gaps to the first valid local minute. A recurring event has one stable resource key for its chat/card and separate occurrence records for registration, attendance and temporary voice.

Permanent membership, pending invitations, session registration and recorded attendance are separate. The owner and permanent members enroll in future sessions subject to capacity and retained exceptions. Pending invitations grant no roster seat or private chat access. Two- and four-week planning uses occurrence revisions, the Event revision and one atomic write for the batch. Session cancellation, pause and ending the Event retain history. Resource reconciliation uses durable claims and requires verified Host recovery if a claim is interrupted.

The installable entry point is `gamerhq.skills:event-manager`. Runtime API 1 requires SDK `>=0.3,<0.4`; CI pins the published 0.3.0 wheel. Required capabilities are `storage.skill`, `storage.atomic`, `scheduler.jobs` and `discord.resources.manage`. Management UI Schema 1 declares the Event and occurrence collections.

Every operation below has the prefix `event-manager.` and suffix `.v1`. The [manifest and handlers](gamerhq_skill_event_manager/skill.py) are authoritative for inputs and results.

| Surface | Operations |
| --- | --- |
| Event configuration and lifecycle | `describe`, `list`, `get`, `validate`, `create`, `update`, `set-active`, `delete-preview`, `delete`, `history` |
| Occurrence management | `occurrences-list`, `occurrences-get`, `occurrences-validate`, `occurrences-update`, `occurrences-delete-preview`, `occurrences-delete`, `participate`, `transition` |
| Member operations | `my-events`, `attendance-plan`, `attendance-save`, `invitations`, `invite-response`, `leave-membership`, `attendance` |
| Trusted integration | `migrate-plan`, `resolve-legacy`, `join-code`, `reconcile` |

Create uses a stable `requestId`; editing, lifecycle and attendance planning use revision checks. Hosts supply trusted actor identity, enforce owner/admin management authorization, scope storage by guild and Skill, and derive any elevated attendance-plan scope server-side. The member operations use the trusted actor, including invitation responses. Administrative management and Discord channel access are separate permissions.

## Integration ownership and compatibility

- **Skill** owns the domain, scoped persistence and atomic state transitions, recurrence, capacity, memberships, invitations, attendance, history, the public API/schema, import transforms and its own release artifacts.
- **Host** owns caller and guild authorization, Discord commands and resources, outbound delivery, runtime ports and staging/recovery. [Host #173](https://github.com/Duy-Phan96/GamerHQ/pull/173) supplies the public runtime contracts. [Host #219](https://github.com/Duy-Phan96/GamerHQ/pull/219) adds the compact attendance and consent adapter paired with 0.1.2.
- **Web** owns customer presentation and calls the Host API. The attendance and consent companion [Web #69](https://github.com/Duy-Phan96/gamerhq-web/pull/69) is merged and recorded in [integration.json](integration.json). Live Web connectivity is tracked in [Host #166](https://github.com/Duy-Phan96/GamerHQ/issues/166).

V1 import uses a read-only snapshot and a portable six-table transformation. Preserve original IDs/aliases, archived source rows, finite recurrence rules and start seconds until explicit conversion. The Host verifies the backup, source freshness and Discord mapping decisions before any authority cutover. For ambiguous legacy rosters and exclusions, preserve recorded state and collect evidence before repairing it. Preserve existing permanent members on upgrade. Review any rollback after new consent or attendance writes because older versions can grant pending invitees chat access. Full production-shaped migration and rollback acceptance remain open.

## Remaining acceptance and release gates

[Host #208](https://github.com/Duy-Phan96/GamerHQ/issues/208) tracks manual staging acceptance. Record the Host and Skill versions, actor role, event age, expected behavior and actual outcome for each case. The owner reported earlier passes for the compact editor, stable chats and card mappings, private access, multiple events, pause/resume and single-session opt-outs.

| Staging check still open | Evidence to capture |
| --- | --- |
| Attendance planning | Two weeks by default and four on request, scheduled sessions and per-session counts, atomic Save, Cancel without writes, persisted opt-outs after restart and subsequent auto-enrollment. |
| Invitation consent | Accept and Decline with both DM availability states, inbox privacy, revocation, replay and capacity checks. On 0.1.3, verify that an expired inbox entry disappears, a stale button cannot grant access, and reissuing requires fresh consent. Confirm delivery separately from the existing inbox. |
| Permanent leave and authorization | Explicit confirmation and loss of private chat access, retained history, independent single-session opt-out, and denied stale, unauthorized or cross-guild interactions. |
| Legacy navigation and cards | Reproduce stale status, raw resource references or old enrollment behavior with a mapped legacy event and compare with a new event. Verify mappings before any repair. |
| Voice and reminders | Independently check occurrence-scoped voice opening and retirement. The Skill has at-most-once reminder reservations. End-to-end reminder dispatch and retry behavior require Host evidence. |

0.1.2 is the verified staging prerelease. Production readiness requires the remaining acceptance, migration/recovery review and explicit rollout approval under the [release policy](RELEASE_POLICY.md). Future artifacts go through independent Skill CI and exact Host compatibility checks before Host-managed installation.

## 0.1.3 release candidate and Host handoff

The baseline handoff [#10](https://github.com/Duy-Phan96/gamerhq-skill-event-manager/pull/10), atomic scheduler fix [#11](https://github.com/Duy-Phan96/gamerhq-skill-event-manager/pull/11) and version-independent release CI [#12](https://github.com/Duy-Phan96/gamerhq-skill-event-manager/pull/12) are merged. Scheduler coverage includes a resume before transition and organizer edits, pause, deletion and a competing tick at the transaction boundary.

The candidate retains Runtime API 1 and SDK `>=0.3,<0.4`, with published SDK 0.3.0 and Host commit `29ecf575f3d865b0f32a9d82adf1b06d7969cdc9` pinned in CI. The existing Host adapter can use the same v1 contract IDs and response states. Hosts must continue to verify guild membership, supply trusted actor identity, enforce organizer permissions and scope storage by guild. See [integration.json](integration.json) for the immutable pins.

The Host can keep its current organizer and member flows. If it later exposes expiry controls, place the optional `invitationTtlHours` field under advanced event settings, validate the 1–720 range, preserve omission on older clients, and reload after a revision conflict before resubmitting. An unavailable invitation returns the existing `resolved` state. Refresh the inbox after a response and avoid presenting `resolved` as successful consent.

For a future staging upgrade, capture a consistent pre-upgrade backup, include a pending legacy invite and a private event in the smoke fixture, then verify the grace deadline across a restart and the private channel membership before and after acceptance. Follow the [invitation migration and rollback policy](ARCHITECTURE.md#invitation-expiry-and-migration).
