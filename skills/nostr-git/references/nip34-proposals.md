# NIP-34 Proposals: Patches (1617) and Pull Requests (1618/1619)

End-to-end contributor and maintainer workflow for NIP-34 code proposals on GRASP-hosted repositories, following fiatjaf's multi-GRASP pattern (patches and branch PRs live on the repo's relays, git objects live on GRASP HTTP servers, and status events close the loop).

## Event kinds

| Kind | Meaning | Key tags |
|---|---|---|
| `1617` | Patch (`git format-patch` text in `content`) | `a` (`30617:<owner>:<repo>`), `p` (`<owner>`), optional `r` (`<euc>`), `t` (`root` on first patch of a series), `commit`, `parent-commit`, `subject` |
| `1618` | Pull Request (branch-based proposal) | `a`, `p`, `subject`, `c` (tip commit SHA), `clone` (GRASP/HTTP URL holding the tip), `branch-name`, `merge-base`, optional `r` (`<euc>`) |
| `1619` | Pull Request Update (new tip commit for an existing `1618`) | `E` / `e` (root `1618` event ID), `P` / `p` (PR author + repo owner), `a`, `c` (updated tip SHA), `clone`, `merge-base` |
| `1630` | Status: Open (default; also reopens a closed proposal) | `e` (`<root-id>`, `""`, `root`), `p`, `a` |
| `1631` | Status: Applied / Merged / Resolved | `e` (`<root-id>`, `""`, `root`), `p`, `a`, `merge-commit`, `applied-as-commits`, optional `q` (`<patch-id>`) |
| `1632` | Status: Closed (rejected / abandoned) | `e` (`<root-id>`, `""`, `root`), `p`, `a` |
| `1633` | Status: Draft | `e` (`<root-id>`, `""`, `root`), `p`, `a` |

## 1. Contributor workflow: submitting a proposal

### Option A: `ngit` CLI (primary path)
From a clone with a `nostr://` remote (or inside a repo with a valid `kind 30617` announcement):
```bash
# Send commits since upstream default branch as a NIP-34 proposal
ngit send main --subject "fix: handle empty retention range"

# List open proposals on the repo (JSON for scripts/agents)
ngit pr list --json
```
`ngit send` pushes branch refs to GRASP (for PRs) or formats patches and publishes the NIP-34 events to the repo's announced relays.

### Option B: `nostrctl.py git pr` / `pr-update` (branch PR `kind 1618` / `1619`, no `ngit` required)
Publishes `kind 1618` or `kind 1619`, pushes `<tip>:refs/nostr/<event-id>` to the target GRASP server(s), and runs multi-relay readback + `git ls-remote` verification automatically:
```bash
# Preview tags and target relays/clones offline
python3 ../nostr/scripts/nostrctl.py git pr \
  --repo 30617:<owner-hex>:<repo> \
  --subject "fix: handle empty retention range" \
  --body-file pr.md \
  --dry-run --json

# Publish kind-1618 PR and push refs/nostr/<pr-id> (auto-detects branch, tip, merge-base from cwd)
python3 ../nostr/scripts/nostrctl.py git pr \
  --repo 30617:<owner-hex>:<repo> \
  --subject "fix: handle empty retention range" \
  --body-file pr.md

# After rebasing or adding commits, publish kind-1619 update (accepts 8+ char prefix or full ID)
python3 ../nostr/scripts/nostrctl.py git pr-update <pr-id-or-prefix> \
  --repo 30617:<owner-hex>:<repo>
```

### Option C: `git format-patch` + `nak` fallback (email-style patch `kind 1617`)
Useful when `ngit` is not installed or when contributing a single clean patch directly to a repo's relays:
```bash
# 1. Generate a clean patch file for the top commit
git format-patch -1 HEAD --stdout > 0001-fix.patch

# 2. Fetch the target repo's kind-30617 to read its relays and euc commit
nak req -k 30617 -a <owner-hex> -d <repo> wss://relay.ngit.dev wss://gitnostr.com

# 3. Publish kind-1617 patch using NOSTR_SECRET_KEY or --sec (never pass raw nsec in logs)
nak event -k 1617 \
  -t a="30617:<owner-hex>:<repo>" \
  -t p="<owner-hex>" \
  -t r="<euc-sha>" \
  -t t=root \
  -t subject="fix: handle empty retention range" \
  -c @0001-fix.patch \
  wss://relay.ngit.dev wss://gitnostr.com
```
Read back the published patch ID from every target relay before considering it delivered.

## 2. Maintainer workflow: triage, apply, merge, and close

### Triage open proposals mechanically
Never rely on eyeballing a single relay. Reconcile proposals (`1617`, `1618`, `1619`) against status events (`1630`–`1633`) across all announced repo relays:
```bash
python3 ../nostr/scripts/nostrctl.py git list 30617:<owner-hex>:<repo> --type proposals --state open
python3 ../nostr/scripts/nostrctl.py git show <id-or-8char-prefix> --repo 30617:<owner-hex>:<repo>
```

### Apply or merge locally
- **For a `kind 1617` patch:** Save the event's `content` to a `.patch` file, inspect the diff, and apply with `git am 0001.patch` (or `git apply --check 0001.patch` first).
- **For a `kind 1618` / `1619` PR:** Read the latest tip SHA (`c` tag — use the newest `kind 1619` update from the PR author if present) and `clone` URL, then fetch and review locally:
  ```bash
  git fetch https://<grasp-host>/<contributor-npub>/<repo>.git <tip-sha>
  git diff HEAD...FETCH_HEAD
  git merge --ff-only FETCH_HEAD   # or git merge FETCH_HEAD / git cherry-pick
  ```

### Push updated refs and publish status (`1631` / `1632`)
1. Push the updated branch to your `nostr://` remote (`git push origin <default-branch>`), which signs and publishes the new `kind 30618` state event and pushes git objects to all configured GRASP servers.
2. Verify multi-GRASP sync:
   ```bash
   python3 ../nostr/scripts/nostrctl.py git verify 30617:<owner-hex>:<repo>
   ```
3. Publish the NIP-34 status event (`1631` Applied/Merged or `1632` Closed) with `merge-commit` and `applied-as-commits` tags, plus automatic multi-relay readback:
   ```bash
   # Mark merged/applied (kind 1631)
   python3 ../nostr/scripts/nostrctl.py git status <root-event-id> \
     --repo 30617:<owner-hex>:<repo> \
     --status applied \
     --merge-commit <merge-sha> \
     --applied-commit <commit-sha> \
     -c "Merged into main and verified tests."

   # Or close without merging (kind 1632)
   python3 ../nostr/scripts/nostrctl.py git status <root-event-id> \
     --repo 30617:<owner-hex>:<repo> \
     --status closed \
     -c "Superseded by newer patch."
   ```

## 3. Authorization & reconciliation rules

- **Who can change status:** Only the proposal/issue **author** OR an **authorized maintainer** (the repo owner pubkey from `30617:<owner>:<repo>` plus any hex pubkeys listed in the repo's `kind 30617` `maintainers` tag). Status events from any other pubkey must be ignored.
- **Most recent wins:** Among authorized status events referencing `<root-event-id>` via an `e` tag, the event with the highest `created_at` (ties broken by event ID) determines current state (`open`, `applied`, `closed`, `draft`).
- **Multi-relay consistency:** Always publish status events to **every** relay in the repo's `kind 30617` `relays` tag and verify readback on each one. If a relay drops a write, verbatim-republish the signed JSON (`nostrctl.py republish`) rather than signing a duplicate event.
