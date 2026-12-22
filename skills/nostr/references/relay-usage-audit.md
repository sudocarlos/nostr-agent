# Relay-usage audit: discovering a network's top relays and software

Answers: "which relays do an author's contacts use, and what software do the top relays run?"
Pipeline: kind-3 contacts -> NIP-65 (kind-10002) relay lists -> NIP-11 software identification -> reachability screen.

## Steps

1. **Contact list (kind 3):** Fetch kind 3 from several relays with `nak req -k 3 -a <npub> <relay-1> <relay-2> < /dev/null`, keep the newest event and extract its unique `p` tags.
2. **NIP-65 tally (kind 10002):**
   - Chunk authors (~50–75 pubkeys per filter): some relays return empty EOSE for oversized author arrays.
   - Expect partial coverage on any single pass: relays fail differently across passes (HTTP 503s are transient, handshake timeouts can be sticky). Run a second pass against an alternate relay set and dedupe by `(pubkey, latest created_at)`.
   - Good general first-pass read relays: `wss://relay.primal.net`, `wss://relay.damus.io`, `wss://relay.ditto.pub`, `wss://offchain.pub`, `wss://relay.mostr.pub`, `wss://relay.snort.social`.
3. **Normalize URLs before tallying:** Strip trailing slashes and lowercase scheme/host (`wss://relay/x` and `wss://relay/x/` are the same relay; unnormalized URLs split counts).
4. **NIP-11 identification :**
   Run `nak relay <url>` on each relay and read `software`. It exits non-zero on failure. Bucket failures explicitly rather than guessing software from reputation:
   - `DEAD-DNS` — hostname no longer resolves (stale NIP-65 entries are common; ~10% dead domains in a top-10% list is normal).
   - `NIP-11 TIMEOUT` — no HTTP response (relay may still answer over `wss://`).
   - `BLOCKED/SPA` — Cloudflare challenge, 403/404, or an HTML SPA ignoring the `Accept` header.
   - `HTTP-5xx` — transient server error; retry later.
   - `NO SOFTWARE FIELD` — valid NIP-11 JSON returned without `software`.
5. **Reachability screen :**
   When building an operational seed list (not just a software census), run `nak relay --nip66=open,read,nip11 <url>` from the host that will consume the list:
   - The probe exits 0 even when the read fails. `OK` means that the output has an `rtt-read` tag. If it is missing, run `nak req -k 1 -l 1 <url> < /dev/null` and read stderr for the reason.
   - Distinguish `OK` (EOSE received) from `RESTRICTED` (immediate `CLOSED`/`NOTICE` policy refusal) and `FAIL` (timeout/DNS/TLS).
   - Retry once before marking `FAIL` to filter transient 503s.
6. **Report coverage explicitly:** State `authors_with_kind_10002 / total_contacts`. Contacts without NIP-65 lists are invisible to this method, and single-author tail relays are noise.
