# Direct Actions session handoff

> **For agentic workers:** Use superpowers:executing-plans inline, with one independent whole-change review.

**Goal:** Keep the bot on GitHub Actions and stop relying solely on missing cron events to supply a successor.

**Architecture:** After a healthy bounded session and successful final encrypted state save, a repository-scoped GITHUB_TOKEN with actions:write explicitly dispatches one automatic successor if no successor is already waiting. Fixed workflow concurrency preserves one active session. Cron remains backup. Automatic runs obey ENABLE_SCHEDULE, including a child created after its parent observed a stale enabled variable.

**Tech Stack:** Python standard library HTTP client, Actions workflow_dispatch, existing encrypted SQLite snapshots.

**Spec:** User explicitly rejected migration on 2026-12-14 and requested repair within GitHub. Close the migration draft; do not use or deploy its branch.

## Constraints and review focus

- Every session remains bounded at 330 minutes, below the hosted-job limit; no paid runners or new account/token are used.
- Dispatch happens only after successful bot completion and final state checkpoint, not on cancellation or setup/state failure.
- An existing pending/queued successor is preserved. Retries are bounded and recheck the queue after uncertain results.
- Automatic children always use the normal 330-minute duration. A manual two-minute option is only for verifying a real transition.
- ENABLE_SCHEDULE=false stops automatic children and cron; manual normal runs remain available. To stop immediately, disable that variable and cancel active/pending runs.
- Never log credentials or API bodies; fatal permission failures are visible rather than silently claiming success.

## Task

Files: actions_handoff.py, tests/test_actions_handoff.py, .github/workflows/run-bot.yml, tests.yml, README.md, docs/PLAN.md.

- [x] RED tests: seven tests failed before actions_handoff.py existed, covering no successor, existing successor, transient error, accepted-but-lost dispatch response, fatal permission error and sanitized CLI failure.
- [x] GREEN minimal dispatch/retry helper and workflow gating/permissions/inputs.
- [x] Lint, full tests (150 passed), actionlint and independent review (no blocking findings).
- [x] Deploy authorized main fix; run an actual two-minute bot session and observe the automatic normal successor with preserved state.
- [x] Update delivered source and ZIP; CRC, Python syntax and YAML checks passed. Report the observed transition without claiming zero platform downtime.

## Ledger

- Railway migration draft PR #1 closed at user's request; branch retained without activation.
- Repository ENABLE_SCHEDULE is true. Restored the old bounded bot while preparing this change.
- GitHub official GITHUB_TOKEN documentation confirms workflow_dispatch creates runs; no PAT is required. The normal workflow_run nesting cap is not used.
- Implementation deployed to main: aa40b109cd0e55de75313abba9baaf8701e2591f. GitHub Tests run 49246177471 succeeded, including all 150 tests.
- Live parent run 49246243108 used BOT_RUN_MINUTES=2; Discord state synchronization succeeded at 17:40:18 KST. Normal timeout at 17:42:15, final encrypted save succeeded, and direct successor request was accepted at 17:42:17 on 2026-12-14.
- Automatic child run 49246666777 was created at 17:42:17 KST by github-actions[bot], with no further manual dispatch. Restore/setup succeeded; its bounded bot step remained in progress at 17:46:50 KST, beyond the two-minute verification duration. Automatic input forces the normal 330-minute session.
- Existing encrypted state remained readable with two saved parties, zero open parties and all five setup/configuration keys preserved before and after handoff.
