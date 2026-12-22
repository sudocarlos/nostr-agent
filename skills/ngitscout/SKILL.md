---
name: ngitscout
version: 1.0.0
description: Scout Nostr NIP-34 git repositories (first), GitHub, and GitLab for existing open-source code, tools, and conventions before building from scratch. Use before designing a new Nostr feature, tool, or skill; skip for trivial local edits or non-Nostr projects.
author: sudocarlos
license: MIT
tags: "nostr, nip34, git, scout, search, open-source"
related_skills: "nostr, nostr-git"
---

# ngitscout — Nostr-first open-source scouting

One stdlib-only command that answers "has someone already built this, and how is it done elsewhere?" across **Nostr NIP-34** (always shown first), **GitHub**, and **GitLab**. Run `python3 scripts/ngitscout.py ...` from this skill directory. No login and no `gh` CLI required; `nak` is used only for `fresh` live relay crawls (auto-bootstrapped from a pinned, SHA-256-verified release asset if not on `PATH`).

## When to use

- Starting a new Nostr feature, client, relay tool, or skill -> run `search "<keywords>"` or `nostr "<keywords>"` first.
- Looking for conventions or reference implementations -> search for real examples, then `peek` a few files without cloning.

## Commands

Run `python3 scripts/ngitscout.py --help` (or `<subcmd> --help`) for all flags (`-n/--limit`, `--max-rows`, `--github-only`, `--gitlab-only`, `--no-gitlab`, `--ref`, `--max`, `--json`, `--debug`, `-V/--version`).

```bash
# full sweep: Nostr NIP-34 (first, never buried) + GitHub + GitLab
python3 scripts/ngitscout.py search 'git relay' -n 5

# Nostr NIP-34 repos only — cached after first use
python3 scripts/ngitscout.py nostr 'lightning wallet'

# live Nostr relay re-crawl via nak (updates $XDG_CACHE_HOME/ngitscout/fresh.jsonl)
python3 scripts/ngitscout.py fresh 'nostr nip17'

# read a few GitHub files via unauthenticated REST/raw API — no clone
python3 scripts/ngitscout.py peek owner/repo README.md src/config.py --max 16000

# list a GitHub repo's file tree
python3 scripts/ngitscout.py tree owner/repo
```

## Decision & fairness rules

- **Decision order:** adopt as-is -> vendor & adapt (keeping license and credit) -> build new only when nothing fits.
- **License & safety:** always report repo URL and license (prefer permissive licenses such as MIT/Apache-2.0 when vendoring). Never clone-and-run unreviewed third-party code — inspect via `peek` first.
- **Nostr priority:** Nostr NIP-34 results always print in their own section before GitHub and GitLab rows so star counts never bury Nostr-native projects.
- **Scoring (GitHub/GitLab):** `score = 10 * term_hits + 2 * log10(1 + stars) + log10(1 + forks) + freshness - archived` (freshness: `+2` <=180d, `+1` <=365d, `0` <=730d, `-2` >730d; archived: `-5`).
- **GitLab search note:** GitLab's `api/v4/projects?search=` matches multi-word queries strictly — use fewer, distinct keywords if GitLab returns empty.

## Nostr corpus & `nak` bootstrap

- The first Nostr search downloads `repos.jsonl` and `fresh.jsonl` from the pinned v0.4.0 commit on GitHub. Each file must match its SHA-256 digest before use. The baseline lives in `$XDG_CACHE_HOME/ngitscout/baseline/` (cache root defaults to `$HOME/.cache`). Crawl relays live in `references/ngit-crawl-relays.txt`.
- `fresh` merges live `nak req -k 30617 --paginate` announcements into `$XDG_CACHE_HOME/ngitscout/fresh.jsonl` (deduped by `(pubkey, repo name)`, newest announcement winning) so the skill directory stays read-only.
- Resolution order for `nak`: `$NGITSCOUT_NAK` -> `$GITSCOUT_NAK` -> `nak` on `PATH` -> (Linux only) cached pinned binary in `$XDG_CACHE_HOME/ngitscout/bin/` verified against `scripts/nak-checksums.txt`. On macOS/FreeBSD, install `nak` on `PATH` or set `NGITSCOUT_NAK`. A digest mismatch is refused and never executed.

## Rate limits & etiquette

- Unauthenticated GitHub search allows ~10 req/min; keep `--limit` small (default 10).
- On HTTP 403/429, the tool skips that forge with a stderr note — do not hammer retries.
- **Query hygiene & offline fallback:** search with generic capability keywords only (never proprietary codenames or secrets); when offline, `nostr` searches available baseline and crawl data. Missing or invalid files produce a stderr note. An empty cache means no results, not that no project exists. If a sandbox blocks cache writes, set `XDG_CACHE_HOME` to a writable directory and search again.
