# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.3.0] - 2026-12-18

### Added
- Nostr-native git & project management default rule in `rules/AGENTS.md` recommending NIP-34 + multi-GRASP hosting (personal server when available, defaulting to 2+ public GRASP servers otherwise) and NIP-34 issues (`1621`) / proposals (`1617`/`1618`) for Nostr projects.
- `skills/nostr-git/references/nip34-proposals.md` covering contributor and maintainer workflows for NIP-34 patches (`1617`), branch Pull Requests (`1618`/`1619`), status lifecycle (`1630`–`1633` with `merge-commit`/`applied-as-commits`), `ngit` + `nak` fallback, and multi-relay readback.
- Visual verification & interchangeable viewer guidance (`gitano` nsite, `gitworkshop.dev`, `viewsource.win`, plus local `gitano` clone/run instructions) and minimal `grasp-go-proxy` Go module note in `skills/nostr-git/SKILL.md`.
- `nostrctl.py git` subcommand group (`git list`, `git status`, `git verify`) with offline unit tests for NIP-34 reconciliation, status publishing + multi-relay readback, and multi-GRASP ref verification.

## [0.2.0] - 2026-12-17

### Added
- Operator & limited allowlist (max 20 pubkeys) support in `nostrctl.py identity` (`init --operator/--allow`, `set-operator`, `allow list|add|remove`).
- Hybrid Nostr event watcher `nostrctl.py watch` (live `nak req --stream` by default, `--once` one-shot poll) for operator/allowlist kind-1 mentions (default mentions-only; `--all-notes` opt-in) and NIP-17 DMs with 3-day lookback, bounded `watch-seen.json` deduplication (max 10,000 IDs, 7-day TTL), per-sender rate limiting, NIP-10 note thread fetching, and in-memory DM context.
- One-shot `nostrctl.py reply` (`--mode nip17|note`, optional `--root` for NIP-10 threading) using saved agent identity.
- Stdlib callback adapter `skills/nostr/scripts/on_event_conversation.py` supporting Antigravity `ConversationService`, generic CLI (`--harness cmd -- <cli>`), and HTTP webhooks (`--webhook`).

## [0.1.0] - 2026-12-16

### Added
- Nostr user & developer rules in `rules/AGENTS.md` (protocol/NIP discipline, static first-use agent identity & key/wallet custody, public-by-default & `-a` trust boundaries, read-back verification, and `nak` hygiene).
- 5 skills: `nostr` (with 8 references including `fiatjaf-nostr-go-migration.md` and `nip44-59-encryption.md`), `nostr-git`, `nostr-security`, `nostr-dms`, and `ngitscout` (with refreshed NIP-34 repo corpus).
- Consolidated stdlib + `nak` CLI `skills/nostr/scripts/nostrctl.py` (`identity`, `hex`, `fetch`, `republish`, `patch`, `readback`, `relay-list`, `probe nip11|health`, `crawl`, `verify-ids`, `blossom-upload`).
- Multi-harness packaging for Antigravity, Claude Code, Codex, OpenCode (V1 + V2), and Hermes Agent (Portable Agent Plugins v1 `plugin.json`).
- Automated verification suite (`tests/verify.mjs`) and GitHub Actions CI workflow.
