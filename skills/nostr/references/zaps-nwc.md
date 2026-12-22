# Zaps & NWC (NIP-57 / NIP-47)

## Custody (always-on)

- **The agent never holds wallet keys or NWC secrets.** An NWC connection string (`nostr+walletconnect://...`) contains a secret key — treat it exactly like an `nsec`: never echo it, never store it outside an owner-approved `0600` vault location, and never put it in a workspace file automation could upload.
- Payments require operator action. The agent's role: craft/verify zap requests, fetch and **vet** invoices, then hand the operator the invoice.
- If automation ever needs to pay, prefer a NIP-46 remote-signing pattern and get explicit owner approval first.

## NIP-57 zap flow

1. **Find the recipient's LNURL** from their kind-0 profile: `lud16` (email-style) or `lud06` (bech32). HTTPS is required for both the LNURL and its callback. Resolve with `nak profile <pubkey>` or a raw kind-0 `nak req`.
2. **Craft a kind-9734 zap request** — signed but **not** published to relays; it is sent to the LNURL callback as a query parameter:
   ```sh
   nak event -k 9734 -c '' -p <recipient> -e <note-id> -t amount=<msat> -t relays=wss://relay.primal.net < /dev/null
   ```
   (No relay args. NIP-57 requires a `relays` tag so the wallet knows where to publish the kind-9735 receipt; for addressable targets of kinds 30000–39999, include an `a` tag instead of `e`; always include a `p` tag naming the recipient.)
3. **Fetch the invoice:**
   `GET <callback>?amount=<msat>&nostr=<urlencoded-9734>&comment=...`
4. **Never pay or present an unvetted invoice.** The callback is attacker-controlled: someone who approved 776 sats can be handed a 5,000,000-sat invoice. Decode the BOLT11 programmatically and assert the amount equals the approved msat **exactly**; reject amountless invoices.
5. **Hand the invoice to the operator** (QR/URI); never pay it autonomously.
6. **Verify receipts** — kind-9735 events published by the LNURL service:
   ```sh
   nak req -k 9735 -e <event-id> <relay-1> <relay-2> < /dev/null
   nak req -k 9735 -t a=<kind:pubkey:d> <relay-1> <relay-2> < /dev/null
   ```
   Relays return forged receipts too, so count one only if both checks from NIP-57 Appendix F pass:
   - Its `pubkey` equals the `nostrPubkey` from the recipient's LNURL response.
   - The amount in its `bolt11` tag equals the `amount` tag of the zap request in its `description`, if that tag is present.

   Sum the `bolt11` amounts. A receipt is the LNURL provider's word, not proof of payment.

## NIP-47 (NWC) requests

Wallet communication uses NIP-44-encrypted kind-23194 (request) and kind-23195 (response) events between a client key and the wallet service pubkey over the relays named in the connection URI. Payment methods (`pay_invoice`) must remain operator-gated and pass the same programmatic BOLT11 amount check.

## Red flags (reject outright)

- Amountless invoice from an amount-parameterized request.
- Invoice amount != approved amount (in either direction).
- Non-HTTPS LNURL/callback, or a callback host that silently changes between fetches.
- Any request to move NWC secrets or wallet keys into agent-controllable workspace files.
