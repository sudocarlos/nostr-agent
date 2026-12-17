# nak cheat sheet

Why `nak` saves tokens and avoids bugs: every subcommand executes a complete Nostr operation in one process — no hand-rolled relay WebSocket JSON, no guessing protocol frames, no multi-step pipes.

## Key custody & version

- Check version with `nak --version`.
- Pass signing keys via `NOSTR_SECRET_KEY` (environment) or a `0600` file via `nostrctl.py --nsec-file <path>` — never pass `nsec` on command-line arguments where shell history or logs capture it. To load a `0600` key file into `NOSTR_SECRET_KEY` for `nak event` without subshells or stdout exposure:
  ```sh
  IFS= read -r NOSTR_SECRET_KEY < /path/to/0600/agent.nsec
  export NOSTR_SECRET_KEY
  ```
- Avoid `nak key default` in shared logs (it prints the raw secret key).
- Local-only signing test: `nak event -c 'msg' -k 1` with **no** relay argument prints the signed event JSON without publishing.
- Verify any event on stdin: `nak verify` checks NIP-01 ID and Schnorr signature.

## Relays

- `nak` has no built-in default relay config (supported env vars: `NAK_CONNECT_TIMEOUT`, `NOSTR_SECRET_KEY`, `NOSTR_CLIENT_KEY`).
- Export a small read set such as `NOSTR_RELAYS="wss://relay.primal.net wss://relay.snort.social"` or use `--outbox` / `nak fetch` for auto-discovery.
- Keep publishing relay lists explicit, small, and healthy — one dead or auth-gated relay adds its full timeout to every command.

## Querying (`nak req`)

```sh
# Profile content, filtered in-process:
nak req --jq .content --jq-raw -k 0 -l 1 -a <hex|npub> wss://relay.primal.net

# With NIP-42 auth:
nak req --auth -k 10002 -a <pubkey> wss://relay.example.com

# Deep history, paginating until EOSE:
nak req -k 1 -a <pubkey> -l 500 --paginate $NOSTR_RELAYS

# Only IDs, or only events missing from a local JSONL (NIP-77):
nak req --ids-only -k 1 -a <pubkey> $NOSTR_RELAYS
nak req --only-missing ./events.jsonl -k 1 $NOSTR_RELAYS

# Auto-discover the author's write relays (NIP-65 outbox):
nak req --outbox -k 0 -a <pubkey>
```

### Verified `nak req` gotchas

- **No `--uniq` flag on `nak req`:** `nak req` does not provide `--uniq`; fetch raw JSONL and deduplicate by event `id` in Python (e.g., via `nostrctl.py fetch` or `crawl`).
- **`stdin` eats the filter:** When `stdin` is an open pipe (e.g., inside `subprocess.run`), `nak req` tries to read a filter from `stdin` and silently returns nothing. Always pass `stdin=subprocess.DEVNULL` in scripts.
- **Author flag is `-a` (no `--authors`):** Passing `--authors` fails with a usage error before touching any relay.
- **Multiple kinds require repeated `-k` flags:** Use `nak req -k 1617 -k 1618`, never `-k 1617,1618`.
- **`-a` requires a full valid hex or npub:** Never paste a truncated pubkey.
- **`--jq` is per-event and sees non-JSON lines:** Relay banners and EOSE markers can trigger `expected an object but got: string`. For anything beyond a trivial field lookup, parse lines starting with `{` in Python.
- **Pagination:** Many `strfry` relays cap a single REQ at 500 events; `--paginate` continues rounds until EOSE. Add `--paginate-interval 2s` for rate-limited relays.
- **Avoid `--stream` for one-shot reads:** It keeps the subscription open indefinitely.

## Publishing (`nak event` and `nak publish`)

```sh
# Craft, sign, and publish; print nevent:
nak event -k 1 -c 'content' -t t=tag --nevent wss://relay.primal.net

# Read large content from a file (keeps it out of argv):
nak event -k 1 -c @./content.md wss://relay.primal.net

# Verbatim rebroadcast of an already-signed event (no re-signing):
nak req -i <id> wss://relay-a.example | nak event wss://relay-b.example

# Smart social note (adds hashtags/p/q tags, picks outbox/inbox relays; preview with --confirm):
echo 'hello #nostr' | nak publish --confirm
```

### Verified `nak event` gotchas

- **A later `-k <n>` overwrites the event kind:** Passing `-k 5 ... -k 30617` signs and publishes a kind-30617 event instead of a kind-5 deletion. For a tag literally named `k` (NIP-09 deletions), use `-t k=30617`. Always inspect the printed event's `kind` field.
- **Publishing is public and effectively permanent:** NIP-09 kind-5 deletions (`nak event -k 5 -c 'reason' -e <id> -a <kind:pubkey:d> -t k=<kind> <relay>`) are advisory — `strfry` relays generally honor them, while other relays may retain or only mark the event deleted.

## Profile updates (kind 0) and contact lists (kind 3)

1. Read the **raw** current replaceable event first so you preserve every existing field/tag:
   ```sh
   nak req -k 0 -a <npub> wss://relay.primal.net -l 5
   ```
2. Merge your edit into a JSON file (keeping kind-0 `content` as a JSON string per NIP-01), then publish to the author's NIP-65 write relays (`nak relays <npub>`).
3. Verify by re-reading the **raw** event — `nak profile <npub>` prints a parsed summary that omits fields such as `picture`.

## Encryption & gift wrapping (NIP-44 / NIP-59)

```sh
nak encrypt -p <recipient-pubkey> 'plaintext'
nak decrypt -p <sender-pubkey> <base64-ciphertext>
nak gift wrap -p <recipient-pubkey> < rumor.json
nak gift unwrap < wrap.json
```

See `references/nip44-59-encryption.md` for layer-by-layer unwrap rules and encrypt-to-self patterns.

## Useful utilities

- `nak fetch <nevent|npub|nip05|nostr:...>` — resolves with embedded relay hints and outbox DB.
- `nak decode` / `nak encode` — NIP-19 and NIP-21 conversions (`nak encode nevent -r <relay>` adds hints).
- `nak kind <n>` — Registry-of-Kinds lookup; `nak validate` — schema check.
- `nak nip` / `nak nip <n>` — list NIPs (including unrecommended status) or print a NIP spec.
- `nak curl` — HTTP requests with NIP-98 auth header.
- `nak sync <relayA> <relayB>` — NIP-77 negentropy sync between relays.
- `nak relay <url>` — fetch NIP-11 relay info JSON (add `--nip66=open,read,nip11` for relay probes).
- `nak blossom upload -s <server> <file>` — upload/manage blobs on Blossom servers (or use `nostrctl.py blossom-upload` for automatic GET SHA-256 round-trip verification).
- `nak serve` — local in-memory relay for tests (`--negentropy`, `--grasp`, `--blossom`).
- `nak event --sec 'bunker://...'` — NIP-46 remote-signer publishing (`NOSTR_CLIENT_KEY` sets the client key).
