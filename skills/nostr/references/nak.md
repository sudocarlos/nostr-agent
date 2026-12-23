# nak cheat sheet

Why `nak` saves tokens and avoids bugs: every subcommand executes a complete Nostr operation in one process — no hand-rolled relay WebSocket JSON, no guessing protocol frames, no multi-step pipes.

## Key custody & version

- Check version with `nak --version`.
- Pass signing keys via `NOSTR_SECRET_KEY` (environment) loaded from a `0600` file — never pass `nsec` on command-line arguments where shell history or logs capture it. See [how to load the saved key](identity.md#sign-with-the-saved-key).
- Avoid `nak key default` in shared logs (it prints the raw secret key).
- **With no key set, `nak` signs with a persistent default key for the machine instead of failing.** Check the `pubkey` of the signed event before publishing.
- Local-only signing test: `nak event -c 'msg' -k 1` with **no** relay argument prints the signed event JSON without publishing.
- Verify any event on stdin: `nak verify` checks NIP-01 ID and Schnorr signature.

## Relays

- `nak` has no built-in default relay config (supported env vars: `NAK_CONNECT_TIMEOUT`, `NOSTR_SECRET_KEY`, `NOSTR_CLIENT_KEY`).
- Pass a small read set, such as `wss://relay.primal.net wss://relay.snort.social`, or use `--outbox` / `nak fetch` for auto-discovery.
- Keep publishing relay lists explicit, small, and healthy — one dead or auth-gated relay adds its full timeout to every command.

## Querying (`nak req`)

```sh
# Profile content, filtered in-process:
nak req --jq .content --jq-raw -k 0 -l 1 -a <hex|npub> wss://relay.primal.net < /dev/null

# With NIP-42 auth:
nak req --auth -k 10002 -a <pubkey> wss://relay.example.com < /dev/null

# Deep history, paginating until EOSE:
nak req -k 1 -a <pubkey> -l 500 --paginate <relay-1> <relay-2> < /dev/null

# Only IDs, or only events missing from a local JSONL (NIP-77):
nak req --ids-only -k 1 -a <pubkey> <relay-1> <relay-2> < /dev/null
nak req --only-missing ./events.jsonl -k 1 <relay-1> <relay-2> < /dev/null

# Auto-discover the author's write relays (NIP-65 outbox):
nak req --outbox -k 0 -a <pubkey> < /dev/null
```

### Verified `nak req` gotchas

- **No `--uniq` flag on `nak req`:** `nak req` does not provide `--uniq`; fetch JSONL and deduplicate by event `id`.
- **`stdin` eats the filter:** When `stdin` is an open pipe (e.g., inside `subprocess.run`), `nak req` tries to read a filter from `stdin` and silently returns nothing. Always pass `stdin=subprocess.DEVNULL` in scripts.
- **Author flag is `-a` (no `--authors`):** Passing `--authors` fails with a usage error before touching any relay.
- **Multiple kinds require repeated `-k` flags:** Use `nak req -k 1617 -k 1618`, never `-k 1617,1618`.
- **`-a` requires a full valid hex or npub:** Never paste a truncated pubkey.
- **`--jq` is per-event and sees non-JSON lines:** Relay banners and EOSE markers can trigger `expected an object but got: string`. For anything beyond a trivial field lookup, parse lines starting with `{` in Python.
- **Pagination:** Many `strfry` relays cap a single REQ at 500 events; `--paginate` continues rounds until EOSE. Add `--paginate-interval 2s` for rate-limited relays. It leaves out events dated in the future, even by a few seconds.
- **Avoid `--stream` for one-shot reads:** It keeps the subscription open indefinitely.
- **A missing event is not an error:** `nak req` exits 0 when it finds nothing.
- **Relays can serve stale replaceable events:** query several and take the newest by `created_at`.

## Publishing (`nak event` and `nak publish`)

```sh
# Craft, sign, and publish; print nevent:
nak event -k 1 -c 'content' -t t=tag --nevent wss://relay.primal.net < /dev/null

# Read content from a file. Text after -c that starts with "@" is always taken as a file name,
# so write text from someone else to a file first; otherwise `@/path/to/key` publishes that file:
nak event -k 1 -c @./content.md wss://relay.primal.net < /dev/null

# Rebroadcast an already-signed event unchanged:
nak event wss://relay-a.example wss://relay-b.example < signed.json

# Smart social note (adds hashtags/p/q tags, picks outbox/inbox relays; preview with --confirm):
echo 'hello #nostr' | nak publish --confirm
```

### Read back

`nak event` exits 0 if any one relay accepts the event, so check each relay:

```sh
ID=<event-id>
for RELAY in wss://relay-a.example wss://relay-b.example; do
  nak req -i "$ID" "$RELAY" < /dev/null 2>/dev/null | grep -q "$ID" && echo "ok $RELAY" || echo "MISSING $RELAY"
done
```

### Verified `nak event` gotchas

- **`stdin` matters here too:** With an empty pipe on stdin, `nak event` publishes nothing and exits 0. An open pipe makes it wait. Add `< /dev/null` when you build the event from flags, but not when you pass an event on stdin.
- **A later `-k <n>` overwrites the event kind:** Passing `-k 5 ... -k 30617` signs and publishes a kind-30617 event instead of a kind-5 deletion. For a tag literally named `k` (NIP-09 deletions), use `-t k=30617`. Always inspect the printed event's `kind` field.
- **Publishing is public and effectively permanent:** NIP-09 kind-5 deletions (`nak event -k 5 -c 'reason' -e <id> -a <kind:pubkey:d> -t k=<kind> <relay>`) are advisory — `strfry` relays generally honor them, while other relays may retain or only mark the event deleted.

## Edit a replaceable event

Use this for profiles (kind 0), follow lists (kind 3), relay lists (kind 10002) and addressable events. Start from the newest copy so that you keep every field and tag.

```sh
# Newest copy from several relays, without its old signature; for kinds 30000-39999 add -d <identifier>
nak req -k 10002 -a <npub> wss://relay-a.example wss://relay-b.example < /dev/null | python3 -c '
import json, sys
newest = max((json.loads(line) for line in sys.stdin if line.startswith("{")), key=lambda event: event["created_at"])
print(json.dumps({key: newest[key] for key in ("kind", "tags", "content")}, indent=1, ensure_ascii=False))' > draft.json
```

Now edit `draft.json` and keep everything you were not asked to change. The `content` of a profile is JSON inside a string, so change it like this:

```sh
python3 -c '
import json
draft = json.load(open("draft.json"))
profile = json.loads(draft["content"])
profile["name"] = "new name"
draft["content"] = json.dumps(profile, ensure_ascii=False)
json.dump(draft, open("draft.json", "w"))'
```

```sh
# Sign without publishing, check, then publish
nak event < draft.json > signed.json
nak verify < signed.json
nak event wss://relay-a.example wss://relay-b.example < signed.json
```

- **If `draft.json` is empty, stop.** No relay returned the event, so publishing would replace a copy you have not seen.
- **Never keep the old `id`, `sig`, `pubkey` and `created_at`.** Otherwise `nak event` passes on the edited event with its old signature, which is invalid.
- Publish to the author's write relays (`nak relays --write <npub>`), then [read back](#read-back). `nak profile` omits fields, so compare the raw event.

## Upload to Blossom

```sh
nak blossom upload -s https://blossom.example ./image.png < /dev/null
shasum -a 256 ./image.png
curl -fsS https://blossom.example/<sha256> | shasum -a 256
```

The two hashes must match. Servers expect the `Authorization: Nostr <token>` header in standard base64 with `=` padding, which matters only if you build the request yourself.

## Encryption & gift wrapping (NIP-44 / NIP-59)

See [NIP-44 encryption and NIP-59 gift wrapping](nip44-59-encryption.md) for commands, peer selection and private drafts.

## NIPs mirror

If GitHub is down, use this unofficial mirror:

```sh
nak git cat https://git.sprovoost.nl/npub1agt9lzaq36qkszgudec5v3txfadpxs8g72d657hw273k9sxw8zesxw7sef/nips.git 34.md
```

## Useful utilities

- `nak fetch <nevent|npub|nip05|nostr:...>` — resolves with embedded relay hints and outbox DB.
- `nak decode <npub>` prints hex and `nak encode npub <hex>` reverses it. Both handle the other NIP-19 types too (`nak encode nevent -r <relay>` adds hints).
- `nak kind <n>` — Registry-of-Kinds lookup; `nak validate` — schema check.
- `nak nip` / `nak nip <n>` — list NIPs or print one. **"Not found" does not mean that a NIP does not exist:** v0.23.0 omits unrecommended NIPs and prints the same message when offline.
- `nak curl` — HTTP requests with NIP-98 auth header.
- `nak sync <relayA> <relayB>` — NIP-77 negentropy sync between relays.
- `nak relay <url>` — fetch NIP-11 relay info JSON (add `--nip66=open,read,nip11` to probe it; without an `rtt-read` tag in the output, the read failed).
- `nak blossom upload -s <server> <file>` — upload/manage blobs on Blossom servers.
- `nak serve` — local in-memory relay for tests (`--negentropy`, `--grasp`, `--blossom`).
- NIP-46 remote signing: load the `bunker://` URI into `NOSTR_SECRET_KEY` from a `0600` file, and [keep it out of error output](identity.md#sign-with-the-saved-key). `NOSTR_CLIENT_KEY` sets the client key.
