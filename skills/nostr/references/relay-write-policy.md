# Relay write-acceptance probing (no NIP-42 dance)

Answers: does a relay accept a plain event without NIP-42 authentication?

## Method

1. Presign a test kind-1 note and a matching NIP-09 kind-5 deletion locally (`nak event` with **no** relay arguments prints the signed JSON without publishing).
2. Send the note to each candidate relay without answering `AUTH` challenges and record `OK true/false`, the reason string, and whether an `AUTH` challenge arrived.
3. On relays that accept the note, immediately publish the kind-5 deletion and read back to confirm deletion was honored.
4. Run probes from the vantage point that will actually publish — relay reachability and rate limits vary by IP/network.

## Classification rules

Classify from the `OK false` reason string:
- **Auth / paid gate:** `"auth-required..."`, `"restricted: sign up/pay"` (e.g., paid relays or WoT-gated relays).
- **Kind policy:** `"blocked: kind N not allowed"`, `"must reference an accepted repository"` (e.g., profile-only relays like `purplepag.es`, or GRASP git forges that only accept NIP-34 repo events).
- **Important:** A relay that sends an `AUTH` challenge on connect may still accept the event — a challenge alone is not a rejection.

## Verified baseline behavior

- **Plain public write relays:** `nos.lol`, `relay.primal.net`, `relay.snort.social`, `nostr.mom`, `nostr.oxtr.dev`, `offchain.pub`, `nostr.bitcoiner.social`, `relay.gittr.space`.
- **Paid / auth-gated:** `nostr.land`, `eden.nostr.land`, `nostr.wine`, `premium.primal.net`.
- **Kind-restricted:** `purplepag.es` (profiles/contacts/relay lists), GRASP git relays (NIP-34 repo kinds).
