# NIP-44 encryption and NIP-59 gift wrapping

Use NIP-44 for new encrypted payloads and NIP-59 for gift-wrapped events. Load the approved key through [`NOSTR_SECRET_KEY`](nak.md#key-custody--version). Keep keys and plaintext out of command arguments, shared files and logs, and keys out of chat transcripts. For DM text in chat, see the [privacy rule](dms.md#delivery--security-rules).

## Encrypt and decrypt with NIP-44

Pass the other party's pubkey (hex or npub) with `-p`. Encrypt to the recipient and decrypt incoming ciphertext with the sender's pubkey. Send decrypted output only to a private consumer.

```sh
nak encrypt -p "$RECIPIENT" < plaintext.txt > ciphertext.txt
nak decrypt -p "$SENDER" < ciphertext.txt
```

For private drafts, use your own pubkey in both directions. Store only the ciphertext in a kind-30078 event. Anyone with relay access can read that ciphertext.

## Wrap and unwrap with NIP-59

For [NIP-17 DMs](dms.md), start with an unsigned kind-14 rumor in a private location. Publish only the resulting kind-1059 wrap to the recipient's inbox relays. To receive, fetch wraps tagged with your pubkey and pass each to the unwrap command.

```sh
nak gift wrap --use-our-identity-key --use-their-identity-key -p "$RECIPIENT" < rumor.json > wrap.json
nak gift unwrap < wrap.json
```

**Without the two flags, `nak` v0.23.0 asks public relays about both pubkeys.** It looks for separate encryption keys (NIP-4E, kind 10044) on relays such as `purplepag.es`, `relay.primal.net`, `indexer.coracle.social` and `relay.nos.social`, which shows them who is talking to whom. If the recipient has such a key, it also addresses the wrap to that key, where an ordinary client does not look.

`nak gift unwrap` makes the same lookups and has no flag to stop them. It also stops at the first wrap it cannot open. To read DMs, use [`nostr_agent.py inbox list`](identity.md#check-the-inbox), which opens each layer with `nak decrypt` and checks the seal with `nak verify`.

The outer wrap uses an ephemeral sender key. The kind-13 seal uses the real sender's key. Unwrapping returns the unsigned rumor in plaintext. Keep it out of files that automation might upload or commit.

## Legacy NIP-04

NIP-04 (kind 4) exposes metadata and uses malleable CBC encryption. Use `--nip04` only when explicitly required for legacy client interoperability. Choose NIP-44 and NIP-17 for new work.
