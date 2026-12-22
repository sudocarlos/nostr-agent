# fiatjaf Go module migration map (`github.com/fiatjaf/*` -> `fiatjaf.com/nostr`)

Scope: migrating Go Nostr projects (relays, Blossom servers, clients) off the archived `github.com/fiatjaf/khatru`, `github.com/fiatjaf/eventstore`, and `github.com/nbd-wtf/go-nostr` modules onto `fiatjaf.com/nostr` (`nostrlib`, docs at https://pkg.go.dev/fiatjaf.com/nostr).

## Module resolution trap

`khatru` and `eventstore` are **subpackages** inside `fiatjaf.com/nostr`, not separate Go modules. Querying `go get fiatjaf.com/nostr/khatru` fails with "unrecognized import path". Bump the root module with `go get fiatjaf.com/nostr@<version>` and import subpackages normally.

## Import path map

- `github.com/nbd-wtf/go-nostr` -> `fiatjaf.com/nostr`
- `github.com/fiatjaf/khatru` -> `fiatjaf.com/nostr/khatru`
- `github.com/fiatjaf/eventstore` -> `fiatjaf.com/nostr/eventstore`
- `nip11`, `nip19`, `nip86` -> `fiatjaf.com/nostr/nip11` (etc.)
- Blossom `BlobDescriptor` -> `fiatjaf.com/nostr/nipb7/blossom` (`fiatjaf.com/nostr/khatru/blossom` keeps `BlossomServer` and `EventStoreBlobIndexWrapper`)

## Core type changes (vs `nbd-wtf/go-nostr`)

- `ID` and `PubKey` are `[32]byte` with `.Hex()`. Compare as arrays and stringify at I/O boundaries; string-keyed maps key off `.Hex()`.
- `Filter.IDs []ID`, `Filter.Authors []PubKey` (previously `[]string`). `Since` and `Until` are values where `0` means unset (previously pointers).
- `Kind` is `uint16` with methods `IsRegular`, `IsReplaceable`, `IsEphemeral`, `IsAddressable` (free functions like `nostr.IsRegularKind` were removed).
- `Tags.FindAll(key)` returns `iter.Seq[Tag]`.
- `Filter.GetTheoreticalLimit()` is used by `eventstore` to cap queries.

## `eventstore.Store` interface (breaking)

```go
QueryEvents(filter, maxLimit int) iter.Seq[nostr.Event] // hard cap, pull iterator
DeleteEvent(nostr.ID) error                             // by ID, not Event
SaveEvent(nostr.Event) error                            // value, not pointer
ReplaceEvent(nostr.Event) ([]nostr.Event, error)
CountEvents(nostr.Filter) (uint32, error)
```

- `maxLimit` is a **hard cap** per query (no `MaxLimit` struct field on backends).
- **Iterator leak trap:** Returning early from a `range` loop over `QueryEvents` without cleanly yielding `false` can leak the backend's read transaction guard and block subsequent queries. Prefer driving the iterator explicitly or ensuring clean early termination.
- `RelayWrapper` was removed — replicate its publish semantics explicitly: skip ephemeral kinds, `SaveEvent` for regular kinds (swallowing `ErrDupEvent`), and `ReplaceEvent` for replaceable/addressable kinds.
- **No Badger backend:** Available backends are `lmdb` (cgo), `boltdb`, `bleve`, `mmm`, `nullstore`, and `slicestore`. Existing Badger deployments require an explicit data migration (silently remapping opens a fresh empty DB).

## Critical LMDB codec migration gotcha

`eventstore <= v0.17.15` stored raw events in a deprecated big-endian binary codec (`internal/binary`), whereas `fiatjaf.com/nostr/eventstore/lmdb` uses `eventstore/codec/betterbinary` (little-endian).

- **Symptom:** After upgrading against an existing LMDB directory, the relay boots with a burst of `lmdb: value read error` logs and serves **empty history** for legacy events because index lookups find serials whose raw blobs fail `betterbinary` decoding.
- **Why built-in migration misses it:** Legacy DBs stored the schema version under byte `'v'` (`0x76`), while the new migrator checks key `"version"` and only rebuilds indexes without re-encoding legacy raw blobs.
- **Fix:** Before opening the upgraded store against legacy LMDB data, re-encode legacy raw blobs into `betterbinary` (validating every event's NIP-01 SHA-256 ID before writing), drop the legacy `'v'` key, and set `"version"=1` so the new migrator rebuilds indexes cleanly.

## `khatru.Relay` hooks (breaking)

Every old hook **slice** is now a **single function** — compose or wrap before assigning:
- `RejectFilter` / `RejectEvent` -> `OnRequest(ctx, Filter) (bool, string)` / `OnEvent(ctx, Event) (bool, string)` (events by value).
- `QueryEvents` -> `QueryStored(ctx, Filter) iter.Seq[Event]`.
- `CountEvents` -> `Count(ctx, Filter) (uint32, error)`.
- `DeleteEvent` takes `nostr.ID`; `OverwriteDeletionOutcome` -> `AllowDeleting(ctx, target, deletion Event) bool`.
- Removed: `OverwriteFilter`, `RejectCountFilter`. `OnEventSaved` takes `Event` by value; NIP-11 `Info.PubKey` is `*nostr.PubKey`.

## Pool & Blossom API changes

- `NewPool()` takes no options: set `pool.RelayOptions = RelayOptions{...}` and call `pool.StartPenaltyBox()`. `FetchMany` / `SubscribeMany` take a trailing `SubscriptionOptions{}` struct.
- Blossom hooks are single functions (`StoreBlob`, `LoadBlob` -> `(io.ReadSeeker, *url.URL, error)`, `DeleteBlob`, `ReceiveReport`). `BlobIndex` adds `Delete(sha256, pubkey)`, `ListAllBlobs`, `OwnersForBlob`, and `List` returns `iter.Seq`. See [blossom-security.md](blossom-security.md) for `/mirror` SSRF hardening details.
