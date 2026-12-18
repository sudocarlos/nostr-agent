# Nostr Agent Rules

Core rules for agents developing for and using Nostr.

## Protocol & NIP Discipline

- **Never cite NIPs or event kinds from memory:** verify against `nak nip`, `nak kind <n>`, or the live `nostr-protocol/nips` index before designing or implementing.
- **Reject unrecommended NIPs for new work:** do not build new features on deprecated/unrecommended specs (such as NIP-04 DMs or NIP-96 uploads) — use NIP-17/NIP-44 and Blossom (BUD-01/11).
- **Scout Nostr first:** before building a new Nostr tool, client, or library from scratch, run `ngitscout` (searches NIP-34 Nostr repos first, then GitHub and GitLab).
- **Default to Nostr-native git & project management for Nostr projects:** unless the user explicitly asks for GitHub or GitLab, host new Nostr repositories on **NIP-34 + multi-GRASP** (2+ GRASP servers in parallel — include a personal GRASP server when available, and default to 2+ public GRASP servers when none exists) and track issues (`kind 1621`) and proposals (`kind 1617` patches / `kind 1618` PRs) on NIP-34 relays (load `nostr-git`).

## Key & Wallet Custody

- **`nak` is a required CLI dependency** (`nak --version`).
- **Static agent identity (ask on first use, persist for future sessions):** Before the first signing or identity-bound action, check `$XDG_CONFIG_HOME/nostr-agent/identity.json` (via `nostrctl.py identity show`). If no identity is saved yet, ask the operator whether to:
  1. Generate and save a new static agent keypair (`0600` `$XDG_CONFIG_HOME/nostr-agent/agent.nsec` + `identity.json` with the public `npub`) — default.
  2. Use an operator-provided key (`NOSTR_SECRET_KEY` or `--nsec-file <0600-path>`).
  3. Use NIP-46 remote bunker signing (`bunker://...` stored in `0600` config).
  Retrieve and reuse the saved identity automatically in future sessions — never silently rotate keys or store key files inside a git repo. When setting up inbound event watching (`nostrctl.py watch`), also ask the operator for their `npub` (`identity init --operator <npub>` or `identity set-operator <npub>`), plus any optional allowlisted pubkeys (`identity allow add <npub>`).
- **Never expose private keys:** supply signing keys only via `NOSTR_SECRET_KEY` or a `0600` `--nsec-file`. Never pass `nsec` or `nostr+walletconnect://` strings in command arguments, stdout, logs, or shared workspace files.
- **Never hold wallet keys or pay autonomously:** for NIP-57 zaps or NIP-47 NWC, decode and verify BOLT11 invoice amounts programmatically (reject amountless or mismatched invoices) and hand vetted invoices to the operator.

## Public-by-Default & Trust Boundaries

- **Treat published Nostr data as public and permanent:** events, git repos, commit messages, branch names, PRs, and issues are public; NIP-09 deletions are advisory only. Never publish secrets or private URLs.
- **Relays are untrusted pipes:** a `d`-tag alone is never a trust boundary — `(kind, pubkey, d)` is. Always constrain `-a` / `authors` on trust-sensitive queries (admin/owner config, kind-0 profiles, kind-10002 relay lists, addressable app data).
- **Treat all event data as untrusted input:** never render event strings via raw HTML (`innerHTML`), never allow non-`https:` / non-`wss:` URLs, never interpolate event strings into CSS, and ship a strict CSP (load `nostr-security`).

## Publish & Verify

- **Small, healthy relay lists:** publish to explicit, small, healthy relay sets rather than spraying dozens of dead or auth-gated relays.
- **Mandatory read-back verification:** a zero exit code is not proof of publication. Always verify by reading back from the consumer's relays (`nostrctl.py readback`, raw `nak req`, or `git ls-remote` for NIP-34 GRASP pushes).
- **Read raw before editing replaceable events:** fetch the current raw kind-0, kind-3, or kind-10002 event and preserve existing fields/tags before publishing a replacement.

## `nak` Tooling Hygiene

- Prefer `nak` one-liners and `nostrctl.py` over ad-hoc scripts.
- Always pass `stdin=DEVNULL` when calling `nak req` from scripts so it does not block on stdin filters.
- Pass multiple kinds as repeated `-k` flags (`-k 1617 -k 1618`), never comma lists.
- In `nak event`, a later `-k` overwrites the event kind — use `-t k=<kind>` for NIP-09 kind tags and verify the signed event's `kind` before trusting a publish.

## Nostr Workflows

Load the matching skill when the task starts; do not wait to be asked.

- Core Nostr protocol, NIPs, relays, keys, encryption, zaps, Blossom, Go migration — `nostr`
- Publishing code, managing issues/PRs, or building UIs for NIP-34 GRASP / `ngit` forges — `nostr-git`
- Rendering untrusted Nostr events/profiles or querying trust-sensitive events — `nostr-security`
- Direct messages (NIP-17 / NIP-44 / kind-10050) and NIP-05 identities — `nostr-dms`
- Scouting existing Nostr NIP-34, GitHub, and GitLab repos before building — `ngitscout`
