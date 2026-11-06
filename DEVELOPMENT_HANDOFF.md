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

### Exact source and artifacts

- Skill 0.1.3 release source is the merged [Skill #13](https://github.com/Duy-Phan96/gamerhq-skill-event-manager/pull/13) commit **1e7192d33084709548defe93e1a3b07d0c138630**. Tag that exact commit for an approved Skill prerelease. The later documentation commit is separate.
- The reviewed Host application pin is **29ecf575f3d865b0f32a9d82adf1b06d7969cdc9**, with the Host #219 consent adapter, Runtime API 1 and published SDK **0.3.0**. The SDK wheel is `gamerhq_skill_sdk-0.3.0-py3-none-any.whl` with SHA-256 `1a2136365f7a75449871423d4e57c91a421c4684dafbe067e900d11b60354399`. The Skill declares SDK `>=0.3,<0.4`. Keep the tested pair unless a different Host or SDK has its own reviewed compatibility probe.
- Approved publication must produce the private `v0.1.3` prerelease with `gamerhq_skill_event_manager-0.1.3-py3-none-any.whl`, `gamerhq_skill_event_manager-0.1.3.tar.gz` and `SHA256SUMS`. Verify the tag resolves to the release source above and recompute both asset digests against the published manifest. Record the asset URLs, computed digests, tag workflow run and publisher review in the Host release record. Use the published **wheel** digest in the Host descriptor. CI artifacts and locally built hashes serve as test evidence only. At handoff, the tag and publisher checksums are pending.
- The final PR run passed the Python 3.12/3.14 jobs and the installed-wheel Host tests and isolated image probe. [Skill CI](https://github.com/Duy-Phan96/gamerhq-skill-event-manager/actions/runs/42212952881)

### Host-owned staging procedure

1. On the isolated staging guild, run the Host's routine `status`, `health` and `smoke` from `main`. Require the enrolled Host policy, `HOST_READY` and the exact 0.1.2/29ecf575 baseline or stop for Host review. Record the current deployment ID, image, managed mappings and scheduler state.
2. Before upgrading, seed the fixtures below, including an untouched pending invitation under 0.1.2. Take a consistent pre-upgrade SQLite backup and verify restore in isolation. Keep the prior approved image and the backup/deployment receipts together.
3. After approved private publication and checksum review, run `prepare` in [Policy-bound staging automation](https://github.com/Duy-Phan96/GamerHQ/actions/workflows/staging-automation.yml) on Host `main`. Supply the reviewed release descriptor below with the verified published wheel digest. Preserve the current staging-only policy, credentials, limits and SDK pin. Require a successful offline image probe and a fresh `READY` deployment ID before applying.
4. Use the same workflow's `update` operation for the prepared candidate, then check `history` for the exact candidate as `APPLIED`. After the policy cooldown permits, run `restart`, `health`, `smoke`, and `history`. Require `HOST_READY` with Gateway checked, `SMOKE_PASS` showing Skill 0.1.3 and the pinned Host, the same applied deployment, and no recovery block.
5. Verify one scheduler job, retained event and occurrence IDs, memberships, opt-outs, history and chat/card mappings. Verify private ACLs, the persisted legacy grace timestamp and the absence of duplicate resources across restart. Record receipts and per-case outcomes in the Host tracking issue. Report staging installation only after actual receipts and report manual Discord acceptance separately. [Host #208](https://github.com/Duy-Phan96/GamerHQ/issues/208)

~~~json
{
  "repository": "Duy-Phan96/gamerhq-skill-event-manager",
  "distribution": "gamerhq-skill-event-manager",
  "version": "0.1.3",
  "tag": "v0.1.3",
  "reviewedCommit": "1e7192d33084709548defe93e1a3b07d0c138630",
  "sha256": "<verified SHA-256 of the published 0.1.3 wheel>",
  "sourceReviewed": true,
  "allowPrerelease": true,
  "skillId": "event-manager",
  "runtimeApi": "1",
  "migrationMode": "backward-compatible",
  "capabilities": ["storage.skill", "storage.atomic", "scheduler.jobs", "discord.resources.manage"]
}
~~~

Use the descriptor only after source review and digest substitution. The migration mode describes a forward-compatible upgrade from old records. The Skill adds expiry metadata to existing Event rows and uses the existing revision and history keys when pruning. The first successful refresh gives legacy pending invites a single grace period (168 hours by default) and records the UTC deadline atomically without changing the Event revision when only metadata is added. No SQL schema migration or storage reset is required. The existing guild scope, aliases, history, occurrence keys and resource bindings remain in place.

If any verification fails, preserve receipts, freeze further mutations under Host recovery policy and inspect the application-data fingerprint. Once expiry metadata, pruning, or any other application write has landed, a wheel-only downgrade to 0.1.2 is unsafe. It ignores the deadlines. Use reviewed fix-forward recovery, or restore the verified matching pre-upgrade backup and prior image after accounting for all writes since the backup. Avoid restoring over live staging data without Host review. See [invitation migration and rollback](ARCHITECTURE.md#invitation-expiry-and-migration).

### Discord acceptance script

Use only the staging guild and labeled test events. Use organizer **O**, invitees **A** (DMs enabled) and **B** (DMs blocked), unrelated member **C**, and a nonparticipant administrator where noted. Before the upgrade, record the ID, channel/card mapping and membership of a 0.1.2 private recurring fixture with a pending invite. Retain a separate mapped imported V1 Event, or record that fixture as unavailable. For each row, record UTC time, guild, Event/occurrence reference, account role, exact Host/Skill build and pass/fail/blocked status. Save redacted screenshots or read-only state evidence. Avoid recording credentials or private message content unrelated to the fixture.

| # | Reproduce on staging | Expected result | Required evidence |
| --- | --- | --- | --- |
| 1. Public/private create | O uses `/lfg create` to preview and save one public and one private Event with event chat enabled. C attempts to join the public Event and open the private chat link. Reopen Manage for both. | Each Event has one card/area with the previewed settings. C can join the public Event if capacity allows, and cannot view the private Event area or use its controls. | Both previews/cards, public roster result, C's denied private access and the two resource references. |
| 2. Consent and decline | O opens `/lfg participants` and adds A and B to a private Event. Capture permissions before either responds. Both open `/lfg invitations`; A accepts and B declines. Reload B's inbox. On a separate invite, remove the pending player before they accept and try the old control. | A gets the DM and B can use the inbox despite disabled DMs. Neither has access while pending. Only A becomes a member after acceptance. Decline and revocation grant nothing. | Redacted DM receipt, private inbox responses, before/after ACL and roster, revoked/stale response. |
| 3. Expiry | On a private disposable Event, use the authorized Host v1 admin harness to set `invitationTtlHours=1` **before** issuing the invite. Record the stored UTC deadline via read-only staging inspection. Open two inbox views two minutes before expiry and keep one untouched for case 4. At or just after expiry, try Accept and reopen the inbox. | The invite is visible before the deadline and absent afterward. The old action reports unavailable or a conflict and never grants membership or access. | Config, deadline, timestamps, inbox before/after, old control result and denied ACL. If no trusted harness is available, use the seven-day default and wait. |
| 4. Reissue | On case 3's Event, O refreshes Manage Players and explicitly re-adds the same invitee. Use the untouched old response within its 10-minute interaction lifetime, then accept from a freshly loaded inbox. | A new deadline is recorded. The stale response cannot accept the replacement invitation. Fresh consent grants membership once. | Old/new deadline and revision or correlation references, stale result, fresh acceptance and one membership entry. |
| 5. Legacy grace and restart | Use the untouched 0.1.2 pending invitation. After upgrade, open its inbox or wait for the first scheduler refresh. Read its deadline via the staging inspection path. Restart through the Host workflow and reopen the inbox without responding. | The invite remains pending with the identical UTC deadline and no private access. The grace period starts once, on the first successful refresh. Existing members, history and mappings are retained. | Before-upgrade pending state, first and post-restart deadline, restart/smoke receipts and unchanged mappings/ACL. |
| 6. Leave private Event | From A's accepted private Event, open `/lfg manage`, choose permanent leave and first cancel with **Keep Membership**. Repeat and confirm **Leave Event Permanently**. Retry the chat link as A. | Cancel keeps membership and access. Confirm removes membership, future enrollment and access after reconciliation while retaining prior attendance history and the chat itself. | Both confirmation outcomes, A's denied chat link, and before/after roster and history. |
| 7. Attendance and opt-outs | As a permanent member of a recurring Event, open `/lfg attendance`. Check the 2-week view, switch to **Show 4 Weeks**, toggle two sessions, then cancel. Reopen, toggle again and **Save Attendance**. Restart and recheck both opted-out and untouched sessions. | Cancel writes nothing. Save changes both selected sessions atomically. Registration counts reflect the opt-outs, future untouched sessions still enroll the member, and both exceptions survive restart. | Both date views, Cancel/Save results, roster counts before/after, restart and membership evidence. |
| 8. Recurring sessions | O creates a recurring Event with a first date on a different weekday from its two repeat weekdays. Compare the preview and attendance dates. Cancel one occurrence, then pause and resume the Event. | The first session stays on the chosen date. Later sessions use the selected weekdays and local time. Cancellation affects one session. Pause/resume preserves Event identity, chat and history. | Preview, dated occurrence list, cancellation result, pause/resume state and the same resource link. |
| 9. Legacy cards and threads | Before upgrade, save links to a mapped legacy Event's card, chat/thread and navigation entry. After upgrade and restart, open the old links, use the card's manage/navigation action, and allow a normal reconciliation tick. Compare with a new Event. | The same legacy resource is retained and navigation resolves the same Event. No duplicate area/card is created. Record stale status or raw resource identifiers as a failure with the original link. | Before/after Discord links and mapping IDs, navigation result, reconciliation receipt and observed channel/card count. |
| 10. Temporary voice | Create a short one-time Event with **Temporary voice channel** enabled, opening lead time 10 minutes, and reminders off. Add an accepted participant. Allow one scheduler interval after the opening threshold. Join as a permitted participant, test access as C on a private fixture, leave voice, then allow one interval after the Event ends. | One occurrence-scoped voice channel opens for authorized users and is removed once empty and ended. The persistent event chat/card remains. | Configuration, channel creation/access timestamps, empty/ended and cleanup evidence, retained chat/card reference. |

Host-owned open work is release intake and checksum approval, authorized staging preparation and update, rollback-readiness review, and recording Discord outcomes. The optional expiry UI and any Host-side presentation defects belong in the Host tracker. No Discord row is accepted based solely on CI or offline smoke evidence.
