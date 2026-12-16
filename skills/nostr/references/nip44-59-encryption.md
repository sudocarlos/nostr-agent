# Nostr Encryption (NIP-44 & NIP-59 via `nak`)

Use NIP-44 for all new encrypted payloads and NIP-59 for gift-wrapped events (including NIP-17 DMs). Never put key material on command-line arguments, and never log decrypted plaintext into shared workspaces or chat logs.

## NIP-44 (preferred)

NIP-44 is the modern authenticated encryption scheme for Nostr.

```sh
# Encrypt for a recipient (hex or npub peer pubkey):
nak encrypt -p <recipient-pubkey> 'hello world'

# Decrypt (peer pubkey is ALWAYS the author of the ciphertext):
nak decrypt -p <sender-pubkey> <base64-ciphertext>
```

Key rules:
- `peer` is always the **other** party's pubkey. For encrypt-to-self (private drafts), pass your own pubkey.
- `nak` performs crypto in-process using `NOSTR_SECRET_KEY` — store ciphertext durably, never plaintext.

## NIP-59 gift wraps (NIP-17 DM layers)

```sh
nak gift wrap -p <recipient-pubkey> < rumor.json
nak gift unwrap < wrap.json
```

A gift wrap decrypts layer by layer: outer kind-1059 gift wrap (ephemeral sender) -> inner kind-13 seal (real sender) -> kind-14 unsigned rumor. Each layer's `peer` is the sender of that specific layer.

## NIP-04 (unrecommended — legacy only)

- NIP-04 is marked unrecommended in the Nostr NIPs index. `nak` exposes `--nip04` strictly for legacy interop — never use it for new work.
- Decline NIP-04 for new work and offer NIP-44 / NIP-17 instead. Only touch NIP-04 when explicitly required for legacy client interop.

## Common patterns

- **Encrypt-to-self (private app data / drafts):** Encrypt with `nak encrypt -p <own-pubkey> '<content>'`, then publish a kind-30078 event whose `content` is the ciphertext. The ciphertext is public on relays; confidentiality rests entirely on NIP-44 and key custody.
- **Incoming NIP-17 DMs:** Fetch kind-1059 events tagged `#p <own-pubkey>`, unwrap with `nak gift unwrap`, and keep decrypted output out of files that automation could upload or commit.
