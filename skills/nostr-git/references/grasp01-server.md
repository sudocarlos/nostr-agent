# Implementing a GRASP-01 Git Server

Server-side notes for turning a Nostr relay into a GRASP-01 git hosting service (social relay + git smart-HTTP in one binary). Client-side publishing lives in `SKILL.md`.

## Repo lifecycle & purgatory

- **State machine:** accepted kind-30617 announcement -> **purgatory** (stored, not served; smart-HTTP returns 404 and linked events stay unserved) -> first git push lands -> **served**.
- **Purgatory TTL (30 minutes):** run a timer-based sweeper (not per request; inject clock for deterministic tests) that deletes never-served announcements/state/PRs while **retaining** linked issues (1621) and patches (1617).
- **Persist the registry:** save announcement ID, maintainers, served flag, and `accepted_at` to a versioned state file reloaded at boot. An in-memory registry resets served repos to unserved and breaks expiry across restarts.
- **Conjure on first push:** create the bare repo on the first authorized push, not on announcement arrival. Surface `CreateRepo` errors loudly — a swallowed error looks like a confusing 404 on the next `GET`.

## Relay acceptance & NIP-11

- **Single acceptance knob:** configure `whitelist` / `wot` / `open` (default `whitelist`) using the relay's existing auth/profile machinery — no parallel permission system. `wot` mode must fail closed if the WoT model is unavailable.
- **Recursive maintainer graph:** acceptance is claim-based on `maintainers` tags; real push enforcement rebuilds the maintainer graph from stored kind-30617 announcements per push (author + `maintainers` tags recursively). Kind-30618 state events must be signed by a listed maintainer.
- **Linked events:** accept issues (1621), patches (1617), and PRs (1618/1619) when their `a` tag references an accepted repo.
- **NIP-11:** add `34` to `supported_nips` and advertise `supported_grasps: ["GRASP-01"]`, `repo_acceptance_criteria`, and optional `curation` via a per-request catch-all without mutating the shared relay `Info` struct.

## Smart-HTTP & storage

- **CGI routing:** drive `git-http-backend` at `/<npub-hex-or-bech32>/<repo>.git` (percent-decode repo name; refuse path traversal; 404 unhosted repos). Enable `uploadpack.allowReachableSHA1InWant`, `allowTipSHA1InWant`, and `allowFilter` via CGI config env.
- **CORS on every response:** `Access-Control-Allow-Origin: *`, methods `GET, POST`, preflight `204`. Test with a real `Origin` header on `/info/refs?service=git-upload-pack` (bare-host probes mislead).
- **Storage:** content-addressed bare git directories (`data/git/<npub>/<repo>.git`) outperform DB bucket-per-repo layouts on real disk (benchmark on real disk, never tmpfs) and keep dedup, recovery, and per-npub accounting as directory walks cross-checked with `git count-objects -v`. Ingest packs through `git index-pack`'s verifier so truncated packs fail cleanly.

## Push authorization & pkt-line framing

- **Per-repo lock:** serialize the entire receive path per repo so concurrent pushes cannot corrupt last-writer-wins git refs.
- **Authorization:** parse receive-pack pkt-lines *before* running the CGI and authorize inside the per-repo lock. Every pushed tip must match the latest maintainer-signed kind-30618 (latest `created_at`, ties by event ID) or be a `refs/nostr/<event-id>` push backed by a stored PR whose signed `c` tag tip matches. Refuse anything else with a report-status the git client prints.
- **Pkt-line framing:** every line is `<4-hex-len><payload>` including its 4 length bytes, terminated by `0000`; the first line carries `ref<SP>tip\0caps`. Unit-test the parser and refusal report with hand-built bodies before integration.
- **Bootstrap window & HEAD:** before any valid kind-30618 exists, the purgatory-window bootstrap push is allowed; once a state event lands, it becomes authoritative. `HEAD` follows the state announcement's named branch (fallback `main` > `master` > first while unborn).
- **`refs/nostr/<event-id>` GC:** sweep stale nostr refs on a timer (~20 minutes from spec, or when the event is gone / tip no longer matches `c`). Pushers remain anonymous until GRASP-08 NIP-98 git credentials.

## Real `ngit` interop & integration tests

- **Pin real event shapes:** capture real events from a live GRASP relay (`nak req -k 30617 -k 30618 wss://relay.ngit.dev`) — real announcements carry multi-value `clone`/`relays` naming *other* servers, `web`, `alt`, optional `maintainers`/`m`, and kind-30618s include peeled `^{}` tag entries (store them; validate pushes against plain refs).
- **Leniency knob:** because real `ngit` announcements name multiple servers, a strict mode that rejects external URLs in `clone`/`relays` blocks every real `ngit` publish — ship a `lenient` mode that serves your subset.
- **End-to-end test suite:** run real `git clone` + `git fsck` against the actual relay HTTP stack (not stubs): announce -> purgatory 404 -> first push -> served -> clone/fetch/second-push -> restart persistence -> expired purgatory sweep -> concurrent push serialization -> unhosted 404 -> CORS preflight.
