# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.11.0] - 2026-12-30

### Added
- [nips.md](skills/nostr/references/nips.md): maintain NIP support documentation in Nostr projects, follow existing project conventions, link to specifications, document implementation scope and partial support, and consult relevant specifications when changing code. Includes an example contributing section.

## [0.10.0] - 2026-12-28

### Added
- [containers.md](skills/nostr/references/containers.md): publish OCI container images for `ncontainer.io` (kind `30624` + Blossom) with `ngit container publish`, verify manifests and blobs with streaming SHA-256 read-back, and fall back to `nak` + Blossom when there is no NIP-34 git repository.

## [0.9.0] - 2026-12-28

### Added
- [nsites.md](skills/nostr/references/nsites.md): publish or update a static site (NIP-5A) with `ngit nsite publish`, choose the right signer, and check the result on every relay and server. `nak nsite upload` is only a fallback.
- How to rehearse a site on local relays.

## [0.8.0] - 2026-12-23

### Breaking changes
- `scripts/nostr_agent.py inbox list` replaces `scripts/inbox.sh`, with the same options, output fields and history. Change scheduled tasks that name the old script. It needs Python 3.9+, and no packages.

### Added
- `nostr_agent.py inbox download` fetches and decrypts a picture or other file that the operator or an allowlisted sender sent by DM.
- `nostr_agent.py allowlist remove` takes a sender off the allowlist.
- `identity create`, `allowlist add`, `inbox draft` and `inbox mark` replace the long `jq` recipes. Commands that write a file have `--dry-run`.

### Changed
- `jq` is no longer needed.
- The inbox check asks relays at the same time, and no longer writes decrypted DMs to temporary files.

### Fixed
- A DM that arrives in two gift wraps shows up once.
- A DM whose text names another sender than the one who signed it shows a `problem` and no text. Before, it showed the text, with the right sender.
- A public reply to a note that only quotes another one, in the older `mention` style, no longer joins the quoted note's thread.

## [0.7.2] - 2026-12-22

### Changed
- The `nostr` skill tells agents to search the ngit index, then GitHub and GitLab, before they plan or build a Nostr tool, even from a plan written elsewhere. The plan or reply gets an **Existing projects searched** line, or "Not searched" and why. Bug fixes, docs and small edits skip the search.
- The NIPs mirror command moved to [nak.md](skills/nostr/references/nak.md#nips-mirror).

## [0.7.1] - 2026-12-22

### Fixed
- A DM reply no longer needs a read-back, which a relay that serves DMs to their recipient only cannot pass.
- The DM privacy rules agree: the agent may show DM text to the operator in chat.

### Added
- What the inbox check needs in a sandbox.

## [0.7.0] - 2026-12-22

### Breaking changes
- Removed `nostrctl.py` and `on_event_conversation.py`, and with them live watching, `--on-event` callbacks and conversations started from a message. Check the inbox when asked or from a scheduled task instead, as [identity.md](skills/nostr/references/identity.md) shows. A saved identity keeps working; `watch-seen.json` is no longer read, so the first check can show older messages again.
- Python is no longer needed. Checking the inbox needs `jq`.

### Added
- `scripts/inbox.sh` prints unseen mentions and NIP-17 DMs. It looks back 14 days, hides strangers' text, says when a relay did not answer, and leaves a message unseen until it is marked as handled. It can still miss messages without a warning; see its [known limits](skills/nostr/references/identity.md#known-limits).
- `nak` and `jq` recipes to set up an identity, change who may reach the agent, and reply.

### Fixed
- The key-loading snippets no longer let `nak` sign with the machine default key when the key file is missing.
- Reading and answering DMs no longer asks public relays about both pubkeys. `nak gift wrap` and `nak gift unwrap` do that by default.
- A DM from a sender who is allowed later is no longer lost.

## [0.6.0] - 2026-12-22

### Breaking changes
- One skill, `nostr`, replaces five. The `nostr-git`, `nostr-security`, `nostr-dms` and `ngitscout` skills are gone, with their OpenCode commands. Security and DM guidance moved to [references](skills/nostr/references/).
- Nothing is injected into sessions any more. The rules, harness notes and hooks are gone, so the key and payment rules apply only once the skill loads.
- Removed `ngitscout`. Search `wss://index.ngit.dev` with `nak`, as [the skill](skills/nostr/SKILL.md) shows.
- Removed `nostrctl hex`, `fetch`, `republish`, `patch`, `readback`, `relay-list`, `probe`, `crawl`, `verify-ids`, `blossom-upload` and `git verify`. [`nak` recipes](skills/nostr/references/nak.md) replace them, and `git ls-remote` on each server replaces `git verify`. `identity`, `watch` and `reply` stay.
- Git work now needs `ngit`, and editing events needs `jq`.
- Dropped the GRASP server notes, the NIP-34 event recipes and the legacy `htree` notes. They remain in [v0.5.0](https://github.com/sudocarlos/nostr-agent/tree/e753d42/skills/nostr-git).

### Added
- `references/identity.md`: first-use identity, `ngit` login, watching and replying.
- `references/local-testing.md` and `tests/recipes.sh`: rehearse the `nak` and `ngit` recipes on loopback relays.

### Fixed
- `nak nip` omits unrecommended NIPs. The docs said it listed them.
- NIP-72 is marked as unrecommended.
- The docs no longer pass a `bunker://` URI as an argument.
- `on_event_conversation.py` quotes the reply command. A sender's relay list could add shell commands to it.
- `nostrctl reply --mode note` sends text that starts with `@` as text. `nak` treated it as a file to publish.
- `nostrctl` no longer prints the `bunker://` URI when a remote signer fails.
- `nostrctl watch` leaves a DM unseen when the signer fails, so `--backfill` can retry it.
- `nostrctl identity init --generate` keeps an existing `agent.nsec` unless `--force` is given.
- Thread context in agent prompts is marked as untrusted.
- `nostrctl watch` reads the inbox of the key it signs with. With another key in `NOSTR_SECRET_KEY`, it dropped the saved identity's DMs.
- `nostrctl watch` looks back five days for DMs, because their dates can be shifted by two days.
- `nostrctl watch` logs in to relays that serve DMs only to their recipient.
- A broken relay address in a kind-10050 list no longer stops `nostrctl watch` or `reply`.
- `nostrctl watch` and `reply` stop with an error when the DM relay lookup fails. They used the default relays without a warning.
- A single `nostrctl watch --once` poll and a running `watch` keep each other's list of handled messages.
- `nostrctl watch` looks for a sender's DM relay list on the general relays too. Replies could go to the agent's own inbox relay.
- A running `nostrctl watch` reconnects every 10 minutes, so it hears relays again that were down.
- A first `nostrctl watch` stops when it cannot read the waiting DMs. It passed them on as new later.
- `nostrctl watch --ack-on-success` keeps rate-limited messages unseen. It dropped them.
- With `nostrctl watch --nsec-file`, the reply command names the same key file. Another identity could sign the reply.
- `nostrctl watch` stops when it gets a remote signer other than the saved one. It read the saved identity's inbox.
- Agent prompts show when each message was sent, and a retried DM is no longer in its own history.
- `nostrctl reply --mode note` rejects event IDs that are not hex.

## [0.5.0] - 2026-12-22

### Breaking changes
- Removed `nostrctl git list`, `show`, `pr`, `pr-update`, `issue` and `status`. `git verify` remains. [Triage with `nak git`](https://github.com/sudocarlos/nostr-agent/blob/e753d42/skills/nostr-git/SKILL.md) requires a local `nip34.json` and returns text. The previous JSON summaries and address-only lookup are gone.
- Use [`ngit send` or signed PR events](https://github.com/sudocarlos/nostr-agent/blob/e753d42/skills/nostr-git/references/nip34-proposals.md) and [`nak event` for issues and status](https://github.com/sudocarlos/nostr-agent/blob/e753d42/skills/nostr-git/references/nip34-issues.md). Preview by omitting relays, then publish the saved JSON and run `nostrctl readback` manually. Merge the reviewed SHA with Git. Check for automatic status publication by `ngit` before signing another event.
- `ngitscout` no longer ships its Nostr baseline. The first Nostr search downloads it from GitHub, checks its SHA-256 hashes and caches it. Offline searches with an empty cache return no results.

### Added
- `skills/nostr/references/profile-bootstrap.md`: set up an agent's public profile, relay list and follows from its owner's `npub`.

### Fixed
- The Hermes package passes Agent Plugins v1 validation, and the README install steps are corrected.

### Docs
- Consolidated the NIP-44 and NIP-59 command examples in `skills/nostr/references/nip44-59-encryption.md`.
- Described the optional Nostrbook MCP server in the README.
- Referenced the logo in the Antigravity plugin manifest.

## [0.4.0] - 2026-12-20

### Added
- `nostrctl.py git pr` (`kind 1618`) and `git pr-update` (`kind 1619`) with local repo/branch/tip/merge-base auto-detection, `refs/nostr/<id>` GRASP push + `git ls-remote` verification, and multi-relay readback.
- `nostrctl.py git issue` (`kind 1621`) with repeatable `-t`/`--label` tags and multi-relay readback.
- `nostrctl.py git show <id-or-prefix>` to resolve `1617`/`1618`/`1621` events by full ID or 8+ char prefix and display reconciled status, metadata, body, and timeline (`1619`, `1630`–`1633`, `1111`).
- Offline unit tests in `tests/verify.mjs` covering `readback --relays`, `git pr`/`pr-update`/`issue` dry-run tags, `git show` CLI wiring, and `_push_and_verify_grasp` against a bare repo.

### Fixed
- `nostrctl.py readback --relays` now accepts space-separated, comma-separated, and repeated relay flags.
- Hardened `_is_hex` and normalized abbreviated/uppercase `--tip` SHAs before `git ls-remote` verification.

### Docs
- Updated `skills/nostr-git/references/nip34-proposals.md` and `nip34-issues.md` to use `nostrctl git` subcommands.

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
