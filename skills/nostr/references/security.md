# Nostr Client & UI Security

*Adapted from [ikaros](https://git.shakespeare.diy/npub1q3sle0kvfsehgsuexttt3ugjd8xdklxfwwkh559wxckmzddywnws6cd26p/ikaros.git) `nostr-security` (MIT).*

## Threat model

- In web clients storing keys in `localStorage`, any XSS on the origin is silent, irreversible key theft (no key rotation or revocation).
- With external signers (**NIP-07**, **NIP-46**) — including relay admin panels — XSS can still invoke the active signer to issue arbitrary **NIP-86** admin calls, sign forged events, drain funds via zaps, or decrypt DMs.
- **Treat every piece of event data as an injection vector:** tags, `content`, kind-0 profile metadata, URL params, and relay responses.

## Rendering untrusted data

1. **No raw HTML interpolation:** Never insert event data with `innerHTML`, `insertAdjacentHTML`, `document.write`, or unescaped server template blocks. Build DOM via `textContent` / `createElement` (or rely on Go `html/template` context-aware auto-escaping without `template.HTML` bypasses).
2. **Strict sanitizer if HTML is unavoidable:** Pipe through an allowlist sanitizer (e.g., DOMPurify) at the **parse layer**, never ad-hoc per render site.
3. **URL canonicalization:** Every event-sourced URL (`picture`, `banner`, `website`, `nip05`, `imeta`, relay hints) is untrusted. Parse and allow only canonical `https:` URLs (or `wss:` where specifically expecting relay WebSocket URLs). Drop `javascript:`, `data:`, `http:` (IP/cleartext leaks), and relative paths (same-origin request abuse) at the parse layer.
4. **CSS injection:** Never interpolate event strings into `url(...)`, `font-family`, or inline `style` attributes. Allowlist characters for non-URL identifiers; only insert URLs that passed canonical `https:` parsing (which percent-encodes `"`, `)`, `\`).
5. **Restrictive CSP:** Ship a strict Content Security Policy (e.g., `default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; base-uri 'none'; form-action 'self'`). Only narrow it; never add `'unsafe-eval'`, `script-src 'unsafe-inline'`, `http:`, or wildcards.

## Author filtering for trust-sensitive queries

Relays are untrusted pipes — any matching event can be returned. A `d`-tag alone is **not** a trust boundary; the `(kind, pubkey, d)` triple is.

```sh
# BAD — anyone can publish kind 30078 with this d-tag and spoof state:
nak req -k 30078 -d app-admins <relay-1> <relay-2> < /dev/null

# GOOD — constrain to the trusted author pubkey set:
nak req -k 30078 -a <owner-pubkey> -d app-admins <relay-1> <relay-2> < /dev/null
```

Always constrain `-a` / `authors` when querying:
- Admin, moderator, or owner configuration events (hardcoded/verified pubkey list)
- User-owned replaceable events (kind 0 profile, kind 10002 relay list, mute lists -> the user's own pubkey)
- Addressable app-data events (kinds 30000–39999)

Do **not** filter by authors on open public UGC feeds (kind 1, reactions, zaps, discovery).

### NIP-72 community moderation (two-step author filter)

NIP-72 is unrecommended. Use NIP-29 for new work, and this only for existing NIP-72 communities.

```sh
# 1. Fetch community definition constrained to its owner:
nak req -k 34550 -a <owner> -d <community-id> <relay-1> <relay-2> < /dev/null
# 2. Extract 'p' tags with role "moderator", then query approvals ONLY from mods + owner:
nak req -k 4550 -a <mod1> -a <mod2> -a <owner> -t a=<a-tag-value> <relay-1> <relay-2> < /dev/null
```

## Pre-ship checklist

- [ ] No raw HTML insertion (`innerHTML` / unescaped template bypass) of untrusted strings anywhere.
- [ ] Every event-sourced URL canonicalized to `https:` (or `wss:` for relays) at the parse layer before any `href`/`src`/CSS use.
- [ ] Every event-sourced CSS string allowlist-filtered (or avoided completely).
- [ ] Strict CSP header/meta present, with no `unsafe-eval` or `script-src 'unsafe-inline'`.
- [ ] Every trust-sensitive relay query constrains `authors` (`-a`).
- [ ] No private key material or decrypted DM content logged or written to shared workspaces.
