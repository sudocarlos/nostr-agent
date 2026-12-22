# NIP-44 encryption and NIP-59 gift wrapping

Use NIP-44 for new encrypted payloads and NIP-59 for gift-wrapped events. Load the approved key through [`NOSTR_SECRET_KEY`](nak.md#key-custody--version). Keep keys and plaintext out of command arguments, shared files, logs and chat transcripts.

## Encrypt and decrypt with NIP-44

Pass the other party's pubkey (hex or npub) with `-p`. Encrypt to the recipient and decrypt incoming ciphertext with the sender's pubkey. These examples read one line from stdin. Send decrypted output only to a private consumer.

```sh
nak encrypt -p "$RECIPIENT" < plaintext.txt > ciphertext.txt
nak decrypt -p "$SENDER" < ciphertext.txt
```

For private drafts, use your own pubkey in both directions. Store only the ciphertext in a kind-30078 event. Anyone with relay access can read that ciphertext.

## Wrap and unwrap with NIP-59

For [NIP-17 DMs](../../nostr-dms/SKILL.md), start with an unsigned kind-14 rumor in a private location. Publish only the resulting kind-1059 wrap to the recipient's inbox relays. To receive, fetch wraps tagged with your pubkey and pass each to the unwrap command.

```sh
nak gift wrap -p "$RECIPIENT" < rumor.json > wrap.json
nak gift unwrap < wrap.json
```

The outer wrap uses an ephemeral sender key. The kind-13 seal uses the real sender's key. Unwrapping returns the unsigned rumor in plaintext. Keep it out of files that automation might upload or commit.

## Legacy NIP-04

NIP-04 (kind 4) exposes metadata and uses malleable CBC encryption. Use `--nip04` only when explicitly required for legacy client interoperability. Choose NIP-44 and NIP-17 for new work.
