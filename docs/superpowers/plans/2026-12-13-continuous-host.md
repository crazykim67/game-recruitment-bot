# Continuous host migration preparation

> **For agentic workers:** Use superpowers:executing-plans inline; one independent whole-branch review.

**Goal:** Prepare a persistent, continuous Railway Free deployment after repeated missing GitHub scheduled handoffs; do not activate two bot instances or a paid plan.

**Architecture:** Keep the working Discord service/UI intact. Add a separate disabled-by-default host entry point, reusing the runner with an unbounded session timeout and a mounted SQLite directory. Bootstrap an absent database atomically from the existing encrypted snapshot; never replace a valid local database. Existing Actions entry point stays bounded.

**Tech Stack:** Python 3.12, discord.py, SQLite, Fernet, Docker; Railway Free only.

**Spec:** Repeated user requests for uninterrupted operation without server charges, most recently 2026-12-13. Actual Railway account connection and Free-plan/usage verification remain required before cutover.

## Global constraints

- No paid subscription, card requirement, or automatic upgrade is authorized.
- Do not change Actions runtime or disable its backup before the target is configured.
- Railway must have a persistent volume; JSON/database, nickname, DM and party records must survive restarts.
- First startup must restore the final encrypted state; failed download/decryption/validation must not create an empty database.
- No bot login until BOT_CONTINUOUS_ENABLED=true is explicitly supplied after the old host stops.
- Free supports On Failure with at most ten restarts; Always restart is unavailable. New services cannot use deprecated railway.toml/json Config as Code, so use Docker and current service settings.
- One replica, zero deployment overlap; attached volume and a process lock protect the same database from simultaneous writers.

## Review focus

- Continuous mode must have no 330-minute exit, while normal Actions behavior is preserved.
- Unexpected clean Discord-session termination must produce a failure exit so the host can restart it.
- Missing volume, missing bootstrap source, wrong key, and malformed SQLite must fail without losing state.
- Disabled startup must not log in, download state, or require secrets.
- Old and new hosts must not run simultaneously during cutover; verify persisted latest state after old host fully stops.

## Task 1: Continuous runner and atomic bootstrap

Files: run_bot.py, new run_continuous.py, tests/test_continuous.py.

- [x] RED: runner timeout/path/termination tests, bootstrap reuse/restore/failure tests, disabled-start and check-config tests.
- [x] GREEN: minimal runner options and disabled host entry point with required persistent storage.
- [x] Verify relevant tests and full suite: 156 tests passed locally; lint/actionlint/diff checks passed.

## Task 2: Reviewable deployment package

Files: Dockerfile, .dockerignore, docs/CONTINUOUS_HOST.md, README.md, CI container build.

- [x] Add explicit-copy Docker image and a deployment/cutover guide using current Free plan limitations.
- [ ] Test image build/start in CI; lint and review the final changes.
- [ ] Package the prepared source; connect a Railway account and verify its Free plan before any deployment activation.

## Ledger

- Ruling: use the existing dedicated task checkout, whose branch is not main; only old generated pycache changes are present.
- Ruling: account access is missing; prepare and validate locally while requesting it. No paid deployment or host cutover is approved by account availability alone.
- Ruling: Docker is auto-detected; avoid adding a deprecated new-service railway.toml file.
- Independent review reproduced SQLite hot-journal recovery failure after abrupt termination. RED/GREEN regression now exercises actual process crash and host startup; existing-state recovery is opt-in read-write under the host lock, while ordinary validation and check-config remain read-only.
