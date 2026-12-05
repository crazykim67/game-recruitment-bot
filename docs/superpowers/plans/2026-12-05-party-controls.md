# Party controls and presentation implementation plan

> **For agentic workers:** Use superpowers:executing-plans inline. One independent review before integration.

**Goal:** Let server managers close anyone's party; remove relative time after start; create new voice rooms with their final name.

**Additional user request:** Unlimited capacity displays only `제한없음`, without participant fraction or `명`; refresh existing cards after deployment.

**Architecture:** Keep discord.py and the existing service/store boundaries. Check current interaction permissions at both delete steps. Track the last rendered time phase so the worker updates an idle card once at start. Persist a named room creation intent and its exact returned ID; preserve legacy temporary-name recovery. If a named create result is lost, use bot-authored audit-log reason/target evidence for recovery, never an ordinary room's name alone. Without access to that evidence, stop automatic recreation/deletion and retain the pending record.

**Tech Stack:** Python, pinned discord.py 2.7.1, SQLite, encrypted GitHub state.

**Spec:** User request in this chat dated 2026-12-05; exact date/time stays visible, relative countdown is only before start, no temporary identifiers in new room names.

## Global constraints

- Preserve owner close permission; allow `manage_guild` or `administrator` as managers.
- Recheck permissions at confirmation; only the requester controls their ephemeral dialog.
- Preserve start-30m voice timing, two DM stages, cleanup, foreign-room ownership protections, and unknown-channel compatibility.
- No extra normal-use permissions; audit access is only a recovery option for an uncertain create result.
- Existing pending temporary-name rooms remain recoverable.

## Review focus

- An ordinary member cannot close another owner's party, including through a stale confirmation.
- Revoked manager permission cannot authorize confirmation.
- Idle cards cross the start boundary without clicks; later schedule edits restore the countdown.
- Same-named user-created rooms are never adopted or deleted.
- Cancellation after an accepted channel create drains the ID checkpoint before shutdown.

## Task 1: Implement and verify all three related changes

**Files:** recruitment/ui.py, domain.py, service.py, adapter.py; tests/test_ui.py, test_service.py, test_adapter.py; README.md.

- [x] RED: tests for manager/owner/ordinary/revoked confirmation and requester cancellation.
- [x] GREEN: permission checks and administrator service flag.
- [x] RED: before/at/after time rendering and one worker refresh at start, including retry/edit.
- [x] GREEN: render relative timestamps only before start, persist rendered phase after a successful refresh.
- [x] RED: final-name POST, same-name foreign room safety, legacy recovery, exact audit recovery, no-evidence retry refusal and shutdown ID persistence.
- [x] GREEN: durable named creation, final-name request, exact evidence-based recovery.
- [x] Run lint and full test suite, review diff independently, fix material findings.
- [x] Commit explicit source/test/docs paths, push authorized main update, restart workflow, verify CI and live state.

## Execution ledger

- Ruling: continue in the existing dedicated task checkout/branch; no user checkout is being changed.
- Ruling: reuse the established server-manager policy rather than matching role display names.
- Ruling: final channel names remove the old unique name recovery marker, so uncertain results require exact audit evidence. No heuristic adoption of another room by matching its name.
- RED/GREEN: manager opening/confirming, permission revocation, relative time boundaries, idle refresh and refresh retry verified.
- RED/GREEN: exact final-name POST, foreign-room exclusion, audit recovery, no evidence refusal, accepted-create checkpoint drain and already-deleted audit target verified.
- RED: unlimited text regression reproduced; display corrected. Bump UI revision so existing cards also update once.
- Independent review identified two material cases; both reproduced RED then fixed: known-not-sent preflight intents reset after disconnect/checkpoint failure; presentation refresh happens before voice operations so persistent voice API errors cannot leave stale timestamps. A deleted card discovered during refresh never creates a new voice room.
- Final validation: 143 tests passed, lint/diff checks passed, GitHub CI run 47489673705 succeeded. Bot run 47489689929 started the verified code. Live encrypted state reports UI revision 4, zero dirty open cards, one started card updated and zero started cards pending.
