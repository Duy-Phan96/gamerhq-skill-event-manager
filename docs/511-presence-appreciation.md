# Say Thanks (GamerHQ #511 R3/R4) — Event Manager 0.1.13

Parent: [GamerHQ #511](https://github.com/Duy-Phan96/GamerHQ/issues/511). Companion: Progression 0.4.0.

## Flow

1. Every minute the Host asks `appreciation-authorities` for active native occurrences with a managed event voice channel (session started at or after the Say Thanks epoch).
2. The Host compares two gateway observations of that channel and sends each confirmed member segment (max 60 s) to `appreciation-presence`.
3. A member presses **Say Thanks** in the event voice chat. The Host calls `appreciation-candidates` (giver time, eligible recipients) and, after the member confirms, `appreciation-accept` with the Host-verified non-bot member IDs.
4. Each accepted thanks writes `thanks.v1:<receipt>`, the pending pointer, both members' counters and the pair marker in one transaction.
5. The Host drains `appreciation-pending`, forwards each receipt unchanged to `progression.appreciation-award.v1` and calls `appreciation-ack` only with a verified terminal result.
6. `appreciation-stats` returns the four private counters for a member.

## Rules (V1)

- Giver needs 60 confirmed minutes in the occurrence voice; recipient any confirmed presence. Reconnects keep earned time, gaps are not credited, AFK/mute count.
- Available from the giver's 60th minute until 2 hours after the scheduled end. Cancelled or deleted sessions are excluded. Each new occurrence of a recurring event starts at zero.
- No self-thanks, no bots, one thanks per giver/recipient/occurrence; mutual and repeated thanks across sessions are allowed (totals count, distinct counts do not).
- Members with revoked event access cannot give or receive thanks.

## Storage (tenant-scoped atomic store)

`presence.v1:<event>:<start>:<member>`, `thanks.v1:<receipt>`, `thanks-pending.v1:<receipt>`, `thanks-stats.v1:<member>`, `thanks-pair.v1:<sha256(giver:recipient)>`. No retention deletion yet; history survives chat/voice deletion.

## Security

All seven contracts are trusted Host-only (no actor). The Host must deny `event-manager.appreciation-*` on the Web transport, bind the tenant and prove giver identity from the Discord interaction.
