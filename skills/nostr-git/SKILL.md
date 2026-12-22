---
name: nostr-git
version: 1.0.0
description: Publish code, manage NIP-34 issues/PRs, clone/evaluate repos on Nostr git forges (NIP-34 GRASP / ngit / gitworkshop.dev, and legacy htree), or build a NIP-34 browser UI. Do not use for general Nostr protocol work or open-source scouting — use nostr or ngitscout.
author: sudocarlos
license: MIT
tags: "nostr, git, nip34, grasp, ngit, forge, pr"
related_skills: "nostr, nostr-security, ngitscout"
---

# Nostr Git (NIP-34 GRASP / ngit, and legacy htree)

## When to use

Load when publishing a repo, submitting a PR, managing NIP-34 issues, cloning/inspecting a repo hosted on a Nostr-native git forge (NIP-34 GRASP / `ngit` / `gitworkshop.dev`, or legacy `htree://`), or evaluating/building a NIP-34 browser frontend.

**Standing preference:** Publish through standard **NIP-34 + multi-GRASP** (`ngit` CLI, `nostr://` remotes, replicated across 2+ GRASP servers) as the primary path — plain git smart-HTTP plus one signed state event (kind 30618), instant `ls-remote`, no blob-pack upload dance, and interchangeable static web viewers (`gitano`, `gitworkshop.dev`, `viewsource.win`). Include a personal GRASP server (e.g., Pyramid / `khatru/grasp`) when available, and **default to 2+ public GRASP servers** (such as `relay.ngit.dev`, `gitnostr.com`, `basspistol.org`) when no personal GRASP server exists. Use `htree` only for repos already hosted on `htree`.

Supporting references (relative to this skill):
- `references/nip34-proposals.md` — submitting, reviewing, merging, and closing NIP-34 patches (1617) and branch PRs (1618/1619) with `ngit` and `nak`.
- `references/nip34-issues.md` — kind-1621 issues and kind-1630..1633 status events as a protocol-native task queue.
- `references/grasp01-server.md` — server-side GRASP-01 implementation, push auth, pkt-line framing, interop, and testing.

## Publishing to NIP-34 multi-GRASP (`ngit` CLI — primary path)

1. Install `ngit` + `git-remote-nostr` into your user-local bin directory on `PATH` (ask before installing packages/binaries).
2. Configure identity without putting keys on argv/stdout:
   ```bash
   ngit --nsec-file <0600-key-file> account login --offline --secret-storage file
   ngit account whoami --json   # public npub only
   ```
3. Initialize announcement across **2+ GRASP servers** (include your personal GRASP server if you run one; otherwise use 2+ healthy public GRASP servers such as `relay.ngit.dev`, `gitnostr.com`, `basspistol.org`):
   ```bash
   ngit init -d -q --name <repo>
   ```
   Publishes kind-30617 with `d=<repo>`, earliest unique commit `["r", "<root-sha>", "euc"]` (identifies the repo across forks and mirrors), multiple `clone` URLs (`https://<grasp-host>/<npub>/<repo>.git`), matching `relays` (`wss://<grasp-host>`), and optional `web` URL, and switches `origin` to `nostr://...`. Keep `--name` identical to any existing `d`-tag so `a=30617:<pubkey>:<repo>` issue and proposal anchors do not break.
4. **First-publish gotcha:** `ngit` can miss a target GRASP relay. Fetch the latest signed announcement from a known relay that received it. Set `OWNER` to the hex pubkey and `IDENTIFIER` to the repo's `d` tag.
   ```bash
   nak req -k 30617 -a "$OWNER" -d "$IDENTIFIER" -l 1 "$SOURCE_RELAY" > event.json
   ```
   Check the owner, identifier, relays and clone URLs. [Republish the saved event and verify delivery](references/nip34-issues.md#publish-and-verify-a-saved-event) on the intended relays.
5. Set `TARGET` to the default branch. Push the kind-30618 state and Git objects with Git. `ngit sync` requires an existing state event.
   ```bash
   git push -u origin "$TARGET"
   ```
6. **Multi-GRASP read-back verification (mandatory):**
   On **each** reviewed relay, fetch the latest signed state for the owner and repo identifier. Require a `refs/heads/$TARGET` tag with the exact pushed SHA. Stop if the event or tag is missing or stale. `git verify` can succeed when the signed state omits a branch.
   ```bash
   nak req -k 30618 -a "$OWNER" -d "$IDENTIFIER" -l 1 "$RELAY"
   ```
   Compare the target SHA on **each** reviewed GRASP clone with that same commit.
   ```bash
   git -c http.followRedirects=false ls-remote --exit-code "$CLONE" "refs/heads/$TARGET"
   ```
   For a cross-check of all signed refs, set `REPO` to `30617:<owner-hex>:<repo-id>` and `CTL` to the path to `skills/nostr/scripts/nostrctl.py`. Pass one `--relay` per reviewed relay to avoid public defaults. The verifier fetches the current announcement and contacts every HTTP clone it lists. Skip this extra check when destinations must be restricted.
   ```bash
   python3 "$CTL" git verify "$REPO" --relay "${RELAY1:?}" --relay "${RELAY2:?}"
   ```
   Future pushes are plain `git push origin <branch>`.

### Issues and proposals

- In a checkout with a local `nip34.json`, use `nak git issue`, `nak git pr`, or `nak git patch`. Append an ID or unique prefix to inspect one item. These commands produce text and require local repo configuration. Check [author closures](references/nip34-issues.md#publish-and-verify-a-saved-event) against raw status events. For raw JSON by address, use `nak req` with the repo's `a` tag and explicit relays.
- With `nak` v0.23.0, issue creation, PR send/update and close require interactive input. Piping `y` can abort. For agents, use [signed issue and status events](references/nip34-issues.md) and [PR submission and updates](references/nip34-proposals.md). Preview without relays, review, publish the saved JSON unchanged and run `nostrctl.py readback` explicitly.
- **Publishing warning** — `nak git push` also attempted to announce a local-only repo on `relay.damus.io` and `nos.lol` in testing. Avoid it when destinations must be restricted. Check the configured remotes and relay list before publishing.

### Visual verification & interchangeable static viewers

Because repo metadata, issues, proposals, and status events live on Nostr relays and git objects live on CORS-enabled GRASP HTTP servers, any NIP-34 frontend can view the same repo without lock-in:
- **Gitano (`nsite` static client):** `https://36j5hgdu9ox7cjssae4rk1mc9fqb1ibd6ibbmi9h1fzzr095skgitano.nsite.lol/<npub>/<repo>` (reads relays + fetches git trees over CORS Smart HTTP via `@fiatjaf/git-natural-api`).
- **GitWorkshop:** `https://gitworkshop.dev/<npub>/<repo>`
- **ViewSource:** `https://viewsource.win/<npub>/<repo>`
- **Running `gitano` locally** (offline/operator-controlled verification without vendoring JS bundles): clone fiatjaf's `gitano` repo directly from GRASP (`https://relay.ngit.dev/npub180cvv07tjdrrgpa0j7j7tmnyl2yr6yr7l8j4s3evf6u64th6gkwsyjh6w6/gitano.git` or `gitnostr.com`), inspect `package.json`, install dependencies with user approval, and start its local dev/static server.

### Go modules over GRASP (`grasp-go-proxy`)

- Go projects hosted purely on NIP-34/GRASP (no GitHub mirror) can still be consumed as standard Go modules by placing a `grasp-go-proxy` service (fiatjaf's NIP-34 Go module proxy, hosted on GRASP under his npub) behind your vanity import domain so `go get <domain>/<repo>` resolves `go-import` / `GOPROXY` requests directly from NIP-34 announcements and GRASP git servers.

### Co-maintainers & mirror teardown

- **Co-maintainers:** `ngit init` omits the `maintainers` tag (only the author pubkey is implicit). To authorize co-maintainers (making their status events valid on issues/patches), update the kind-30617 event with `["maintainers", "<hex-pubkey>", ...]`, publish to all relays listed in the announcement, and read back from each relay to confirm.
- **Migrating off GitHub:** Keep Go module/import paths and data filenames stable while updating user-facing links (README, docs, NIP-11 `software` URL, build clone URLs). Once the GRASP push verifies via `git ls-remote`, stop pushing to the old mirror and remove the local mirror remote; leave archiving or deleting the hosted mirror to explicit user approval.

## Authoritative clone, browser UI & contribution rules

1. Resolve the authoritative home via `git ls-remote` before cloning — use the GRASP smart-HTTP URL (`https://<grasp-host>/<npub>/<repo>.git`), never a stale GitHub mirror.
2. **CORS-verified GRASP smart-HTTP hosts** (`access-control-allow-origin: *` on real `/info/refs?service=git-upload-pack` endpoints): `relay.ngit.dev`, `gitnostr.com`, `git.shakespeare.diy`, `laantungir.net` (`/grasp/<npub>/<repo>.git`), `grasp.t5.st`, `grasp.budabit.club`, `code.srcz.one`. Always probe CORS against a real repo path (bare hosts return misleading 404 headers).
3. **NIP-34 browser UI reference & license caution:**
   - `gitano` (MIT, Vite + React + TypeScript + `@fiatjaf/git-natural-api`): proven copyable reference for browser-side packfile reading and NIP-34 browsing. Trust model: distinguish *authorized* (listed in `maintainers` tags) from *confirmed* (reciprocated) maintainers — never display merely-listed maintainers as confirmed.
   - `nostr-git-ui` (MIT, Svelte 5): copyable UI components.
   - `gitworkshop` (DanConwayDev): **no license on GitHub** — never copy its code; observe behavior only.
   - `@nostr-git/core` (npm): missing license metadata — do not import without verifying license.
   - **Data-quality traps in kind-30617 feeds:** expect empty `description` (~52%), missing `t` tags (~67%), template floods, malformed clone URLs, and repos with no clone URL. Always apply `nostr-security` rendering rules to repo names, descriptions, and clone/web URLs.
4. **Public-by-default hygiene:** Repos, commits, branch names, PRs, and issue events are public Nostr events — never put secrets, credentials, or private URLs in them.

## Legacy `htree://` notes (existing htree repos only)

- Keep `htree` and `git-remote-htree` on identical versions (mismatch aborts with `MDB_VERSION_MISMATCH`).
- Never cat or print the hashtree 0600 `keys` file; never pass an `nsec` in logged command arguments when avoidable.
- Objects live on Blossom servers, while relays hold kind-30617 announcements and kind-30064 root pointers. Always verify publishes by querying kind-30617/30064 on the **consumer's** relays and checking `git ls-remote`, not just the push output.
- If a push fails due to relay mismatch between the announcement's `relays` tag and local config, verbatim-republish the newest kind-30064 event to the reader relays.
- Retracting a mistaken fork announcement requires a NIP-09 kind-5 deletion with `e`, `a` (`30617:<pubkey>:<repo>`), and `-t k=30617` tags (never a second `-k` flag).

## Common pitfalls

- **Concurrent push (`fast-forward-check-failed`):** Fetch and diff against the remote branch before resolving; never force-push over valid remote commits you did not author.
- **Never `rm -rf` a working clone to retry a flaky fetch:** clone retries into a fresh directory instead.
- **Archived upstreams:** Check `gh api repos/<owner>/<repo> --jq .archived` before staging work against a GitHub repo.
- **Unhealthy public relays:** Keep publish relay lists small and healthy; rate-limited or auth-gated relays turn lookups into timeouts.
