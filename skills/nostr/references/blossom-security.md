# Blossom server security — mirror SSRF (BUD-04)

`PUT /mirror` makes a server fetch an attacker-supplied URL. It is the most commonly abused Blossom surface: check the implementation before trusting a server that can reach an internal network.

Auth is not a barrier on open/public endpoints: a valid signed kind-24242 event with `t=upload` and an unexpired `expiration` tag can be signed by any key.

## Implementation status (verified by code inspection)

| Implementation | Mirror (`PUT /mirror`) status |
|---|---|
| `hzrd149/blossom-server` (Deno) | Guarded since v6.4.0 (blocks private/local addresses including after redirects). v6.4.1 serves HTML/SVG/XML as downloads with `nosniff`. 6.4.x adds IPv6 coverage, DNS resolve-validate of all A/AAAA records, manual redirect re-validation (max 3 hops), and stream-side byte caps. Residual DNS-rebinding race documented. |
| `github.com/fiatjaf/khatru` (archived) | **Vulnerable:** `handleMirror` calls bare `http.Get(body.URL)` — no scheme check, no private-IP filter, no DNS validation, unbounded `io.ReadAll`, fetch error echoed to caller, and **fetch runs before `RejectUpload` hooks** (whitelists do not block SSRF). Blob GET lacks `nosniff`. Archived; migrate to `fiatjaf.com/nostr/khatru`. |
| `fiatjaf.com/nostr/khatru` (successor `nostrlib`) | SSRF fixed via `mirrorHTTPClient` validating scheme and blocking private/loopback/link-local/unspecified/multicast at dial time with `net.Dialer.Control` (DNS-rebinding-safe). Still check for body size caps and `X-Content-Type-Options: nosniff` on blob GET/HEAD. |
| Relays pinning archived `github.com/fiatjaf/khatru` (e.g. legacy Haven) | Inherit the vulnerable `PUT /mirror` unconditionally. Relay write policies do not cover the Blossom mux; migrate to `fiatjaf.com/nostr` or block `PUT /mirror` at the reverse proxy. |

## Impact model

- **Probe/scan oracle:** any key can drive outbound fetches; status codes and error strings distinguish refused vs timeout vs TLS.
- **Storage/exfil:** storing fetched content requires the auth event's `x` tag to match the SHA-256 of the fetched body and pass upload hooks, whereas internal probing stays open whenever the fetch precedes hooks.
- **Content-Type XSS:** without `X-Content-Type-Options: nosniff`, uploaded SVG/HTML can execute in browsers on the Blossom origin.

## Operator checklist

- Egress-restrict the host (firewall / NetworkPolicy) so the Blossom server cannot reach internal or link-local services.
- Disable `PUT /mirror` if unused, or block it at the reverse proxy.
- Grep access logs for mirror requests targeting private IPs or internal hostnames.
- Grep stored blobs for polyglots such as `<!--ftypavif-->` (SVG disguised as AVIF) and keep `sharp`/`libvips` patched if processing media server-side.

## Read-only audit method

1. Inspect the mirror handler in source without executing untrusted code.
2. Verify execution order: does the outbound fetch happen **before** or **after** auth/whitelist hooks?
3. Check for: `https`-only scheme allowlist, private-IP blocking on literals and resolved DNS (ideally at dial time), redirect re-validation, response byte cap, `nosniff` on blob GET, and a toggle to disable mirror.
4. Live check: inspect NIP-11 (`Accept: application/nostr+json`) for software/version; a single unauthenticated `PUT /mirror` expecting `401` confirms whether the endpoint is mounted. Never probe internal targets on someone else's server.
