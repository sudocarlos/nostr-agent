---
name: nostr-dms
version: 1.0.0
description: Protocol-level Nostr direct messages (NIP-17 gift wraps, NIP-44 encryption, kind-10050 DM relay lists) and NIP-05 identity verification. Use when sending, receiving, debugging, or implementing Nostr DMs or NIP-05 lookups.
author: sudocarlos
license: MIT
metadata:
  hermes:
    tags: [nostr, dms, nip17, nip44, nip59, nip05, privacy]
    related_skills: [nostr, nostr-security]
---

# Nostr Direct Messages (NIP-17 / NIP-44 / NIP-05)

## When to use

Load when sending, receiving, debugging, or implementing Nostr direct messages (NIP-17 / NIP-59 / NIP-44), managing kind-10050 DM inbox relay lists, or configuring/verifying NIP-05 identities.

## NIP-17 DM architecture (standard Nostr clients)

NIP-17 replaces the unrecommended NIP-04 (kind 4) with three nested layers (NIP-59 gift wrapping + NIP-44 encryption):

1. **Rumor (kind 14):** Unsigned event (`pubkey` = real sender, `tags`: `[["p", "<recipient-hex>"]]`, `content` = plaintext). Never sign or publish a kind-14 rumor directly — leaving it unsigned provides plausible deniability if leaked.
2. **Seal (kind 13):** Signed by the real sender (`pubkey` = sender, empty tags `[]`, `content` = NIP-44 encryption of the rumor JSON to the recipient, randomized `created_at` up to 2 days in the past).
3. **Gift wrap (kind 1059):** Signed by a fresh **ephemeral** keypair (`tags`: `[["p", "<recipient-hex>"]]`, `content` = NIP-44 encryption of the seal JSON to the recipient, randomized `created_at`). Published to the recipient's kind-10050 DM relays (and a copy wrapped to yourself if you need sent-message history across devices).

### Using `nak` for NIP-44 / NIP-59

```sh
# Wrap an unsigned rumor JSON for a recipient (requires NOSTR_SECRET_KEY):
nak gift wrap -p <recipient-pubkey> < rumor.json

# Unwrap an incoming kind-1059 gift wrap:
nak gift unwrap < wrap.json

# Query a recipient's NIP-17 DM inbox relays (kind 10050):
nak req -k 10050 -a <recipient-pubkey> -l 1 wss://relay.primal.net wss://relay.snort.social
```

## Delivery & security rules

- **Always resolve the recipient's kind-10050 relay list first:** Publish gift wraps to their declared DM inbox relays, not arbitrary public relays. Fall back to their NIP-65 read relays only if no kind-10050 exists.
- **Relay acceptance & deduplication:** Public relays can time out or drop older wraps; publish to 2–3 healthy relays and verify with readback where appropriate. On inbound watchers (such as `nostrctl.py watch`, which handles the 3-day lookback window, `watch-seen.json` deduplication, and `nak gift unwrap` sender verification automatically), deduplicate by outer gift-wrap event ID globally to avoid double-processing across relays or reconnects.
- **Privacy hygiene:** Never log decrypted DM plaintext or `nsec` keys to shared workspace files, git repos, or chat transcripts.
- **Client compatibility note:** Some specialized chat apps use custom pairwise/double-ratchet protocols and do not ingest standard NIP-17 gift wraps; confirm the peer's client supports NIP-17 before assuming silent delivery failure is a relay bug.
- **NIP-04 legacy warning:** Do not build new DM features on NIP-04 (kind 4); it leaks metadata and uses weaker malleable CBC encryption.

## NIP-05 identity (`/.well-known/nostr.json`)

- **Schema:** Serve JSON at `https://<domain>/.well-known/nostr.json?name=<local-part>` with `Access-Control-Allow-Origin: *`:
  ```json
  {
    "names": { "alice": "<64-char-lowercase-hex-pubkey>" },
    "relays": { "<64-char-lowercase-hex-pubkey>": ["wss://relay.example.com"] }
  }
  ```
- **Read-relay hints only:** The optional `relays` map is a discovery hint for verifiers — list relays where the pubkey's events can be **read**, never write-only inbox endpoints.
- **Verify hex before publishing:** Always convert and round-trip verify `npub` <-> hex using `nak decode` / `nostrctl.py hex <npub>` before committing a hex pubkey into `nostr.json`.
- **Client safety:** Treat NIP-05 strings and resolved relay URLs from kind-0 profiles as untrusted input (canonicalize to `https:` / `wss:` per `nostr-security`).
