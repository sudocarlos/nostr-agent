# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.1.0] - 2026-12-16

### Added
- Nostr user & developer rules in `rules/AGENTS.md` (protocol/NIP discipline, static first-use agent identity & key/wallet custody, public-by-default & `-a` trust boundaries, read-back verification, and `nak` hygiene).
- 5 skills: `nostr` (with 8 references including `fiatjaf-nostr-go-migration.md` and `nip44-59-encryption.md`), `nostr-git`, `nostr-security`, `nostr-dms`, and `ngitscout` (with refreshed NIP-34 repo corpus).
- Consolidated stdlib + `nak` CLI `skills/nostr/scripts/nostrctl.py` (`identity`, `hex`, `fetch`, `republish`, `patch`, `readback`, `relay-list`, `probe nip11|health`, `crawl`, `verify-ids`, `blossom-upload`).
- Multi-harness packaging for Antigravity, Claude Code, Codex, OpenCode (V1 + V2), and Hermes Agent (Portable Agent Plugins v1 `plugin.json`).
- Automated verification suite (`tests/verify.mjs`) and GitHub Actions CI workflow.
