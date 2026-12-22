# Nostr Agent Harness Notes (Antigravity)

- **Skills:** Load `nostr`, `nostr-git`, `nostr-security`, `nostr-dms`, or `ngitscout` directly when working on Nostr tasks.
- **Networked `nak` & live crawls:** `ngitscout.py nostr` downloads its baseline on first use, then searches locally. Cached queries and offline helpers (`nostrctl.py hex`, `verify-ids`) run sandboxed; live relay queries, `ngitscout.py fresh`, and `ngit` pushes require network access.
- **Browser inspection:** When auditing Nostr web clients or NIP-34 frontends, apply `nostr-security` checks alongside browser QA.
