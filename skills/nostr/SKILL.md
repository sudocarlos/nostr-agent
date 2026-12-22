---
name: nostr
version: 1.0.0
description: Core Nostr protocol workflow for users and developers — NIP lookup, event kinds, relays, keys, encryption, zaps/NWC, Blossom, Go migration, and nak/nostrctl CLI recipes. For NIP-34 git forges, UI security, NIP-17 DMs, or repo scouting, use nostr-git, nostr-security, nostr-dms, or ngitscout.
author: sudocarlos
license: MIT
tags: "nostr, nips, relays, keys, protocol, encryption, zaps, blossom, nak"
related_skills: "nostr-git, nostr-security, nostr-dms, ngitscout"
---

# Nostr Protocol & Developer Workflow

## When to use

Load for any protocol-level Nostr task: events, event kinds, NIP compliance, relays, identity/keys, encryption, Blossom uploads/audits, zaps/NWC, or Go relay/client development. For specializations, pair with:
- `nostr-git` — NIP-34 GRASP / `ngit` repositories, issues, PRs, and browser UIs.
- `nostr-security` — XSS, URL/CSS sanitization, CSP, and `-a` author-filtered queries.
- `nostr-dms` — NIP-17 gift-wrapped DMs, NIP-44 encryption, and NIP-05 identity.
- `ngitscout` — Nostr-first open-source scouting across NIP-34, GitHub, and GitLab.

## NIP-lookup workflow (do this before implementing)

1. Check the live NIPs index (`nak nip` or `https://raw.githubusercontent.com/nostr-protocol/nips/master/README.md`) — never cite a NIP number from memory.
2. Respect **unrecommended** NIPs (struck through in the index, e.g. NIP-04, NIP-26, NIP-28, NIP-96): do not use them for new work.
3. Read the specific NIP spec (`nak nip <n>`) and check event kinds via `nak kind <n>` or `https://github.com/nostr-protocol/registry-of-kinds`.

## Core CLI tooling (`nak` + `nostrctl.py`)

Prefer `nak` one-liners and `scripts/nostrctl.py` over ad-hoc inline scripts (requires `nak` on `PATH`; check with `nak --version`).
- **First-use identity:** Check `python3 scripts/nostrctl.py identity show`. If unconfigured, follow the operator first-use custody flow in `rules/AGENTS.md` (`identity init --generate|--nsec-file|--bunker-file --operator <npub>`). Manage post-setup trust with `identity set-operator <npub>` and `identity allow add|remove|list`. To bootstrap a new agent's public profile (`kind:0`, `kind:10002`, `kind:3`) from the owner's `npub`, see `references/profile-bootstrap.md`.
- **Consolidated CLI:** Run `python3 scripts/nostrctl.py --help` (and `<subcmd> --help`) for all 14 subcommands (`identity`, `hex`, `fetch`, `watch`, `reply`, `republish`, `patch`, `readback`, `relay-list`, `probe nip11|health`, `crawl`, `verify-ids`, `blossom-upload`, `git verify`), flags (`--dry-run`, `--json`, `--nsec-file`, `--debug`), and examples.
- **NIP-34:** Use [nostr-git](../nostr-git/SKILL.md) for `nak git` triage and noninteractive `nak event` publishing. Use `nostrctl.py readback` for events and `nostrctl.py git verify` for GRASP state.
- **Event watching & callbacks:** Use `python3 scripts/nostrctl.py watch` to stream (`nak req --stream`) or `--once` poll operator/allowlist kind-1 mentions (default mentions-only; `--all-notes` for all kind-1 notes) and NIP-17 DMs. Pass `--on-event 'python3 scripts/on_event_conversation.py'` to start a conversation in the operator's harness (Antigravity `ConversationService`, generic CLI `--harness cmd -- <cli>`, or `--webhook <url>`).
- **Blossom BUD-11 auth:** `Authorization: Nostr <token>` must use **standard base64 with `=` padding** (many servers reject base64url or unpadded tokens). Verify every upload with a `GET /<sha256>` hash round-trip.

See `references/nak.md` for `nak` gotchas (`stdin=DEVNULL`, repeated `-k`, `-t k=<kind>` on NIP-09 deletions) and full CLI recipes.

## Supporting references (relative to this skill)

- `references/nak.md` — full `nak` cheat sheet, profile/contact-list edits, and verified gotchas.
- `references/profile-bootstrap.md` — zero-code workflow to bootstrap a new agent's `kind:0` persona, `kind:10002` relays, and `kind:3` follows from the owner's `npub`.
- `references/nip44-59-encryption.md` — NIP-44 encryption, NIP-59 gift wraps, and encrypt-to-self patterns.
- `references/zaps-nwc.md` — NIP-57 zap flow, mandatory BOLT11 amount vetting, and NIP-47 wallet custody.
- `references/blossom-security.md` — BUD-04 `PUT /mirror` SSRF matrix, operator checklist, and audit method.
- `references/relay-write-policy.md` — classifying plain-write vs auth-gated vs kind-restricted relays.
- `references/relay-usage-audit.md` — NIP-65 + NIP-11 relay audit pipeline and failure buckets.
- `references/fiatjaf-nostr-go-migration.md` — migrating Go projects to `fiatjaf.com/nostr` + LMDB `betterbinary` codec gotcha.
- `references/ngit-crawl-relays.txt` — shared NIP-34 kind-30617 crawl relay seed list.
