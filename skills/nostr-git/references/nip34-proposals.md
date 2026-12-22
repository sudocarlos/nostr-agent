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

### Option B: Noninteractive branch PRs with `nak event`

Use the approved `NOSTR_SECRET_KEY` signer. From the target's kind-30617 announcement, set `REPO` to `30617:<owner-hex>:<repo-id>`, `OWNER` to the owner's hex pubkey, `EUC` to the earliest unique commit and `CLONE` to a reviewed GRASP HTTP clone URL. Use `git rev-parse HEAD` for the full `TIP`, `git branch --show-current` for `BRANCH` and `git merge-base HEAD origin/main` for `BASE` (adjust the target branch). Save each preview outside the checkout.

For a new PR, sign a kind-1618 event without relay arguments.

```sh
nak event -k 1618 -t a="$REPO" -p "$OWNER" -t r="$EUC" -t subject="Handle empty retention range" \
  -t c="$TIP" -t clone="$CLONE" -t branch-name="$BRANCH" -t merge-base="$BASE" \
  -c @pr.md < /dev/null > pr.json
```

`nak` splits `-t` values at `;`, so leave it out of subjects and branch names.

For an update, refresh `TIP` and `BASE`. Sign as the original PR author. Use the original kind-1618 event's full ID for `ROOT` and its hex pubkey for `AUTHOR`. Keep the content empty.

```sh
nak event -k 1619 -t a="$REPO" -p "$OWNER" -t r="$EUC" \
  -t E="$ROOT" -t e="$ROOT" -t P="$AUTHOR" -p "$AUTHOR" \
  -t c="$TIP" -t clone="$CLONE" -t merge-base="$BASE" -c '' < /dev/null > update.json
```

For **each** PR or update, review the signed JSON and [publish the saved file](nip34-issues.md#publish-and-verify-a-saved-event) to the repo relays **before pushing**. Use that file's own `id` as `ID`, including for kind 1619. Keep the original PR ref intact. Repeat the push and comparison for each target server (list multiple URLs in one `clone` tag separated by semicolons).

```sh
git push "$CLONE" "${TIP:?}:refs/nostr/$ID"
git ls-remote --exit-code "$CLONE" "refs/nostr/$ID"
```

Require the exact `TIP` on each server and confirm event readback. In a local `nak serve --grasp` test, pushing first could return HTTP 403. If a push fails, check event delivery and server policy before retrying the same ref.

### Option C: `git format-patch` + `nak` fallback (email-style patch `kind 1617`)
Useful when `ngit` is not installed or when contributing a single clean patch directly to a repo's relays:
```bash
# 1. Generate a clean patch file for the top commit
git format-patch -1 HEAD --stdout > 0001-fix.patch

# 2. Fetch the target repo's kind-30617 to read its relays and euc commit
nak req -k 30617 -a <owner-hex> -d <repo> wss://relay.ngit.dev wss://gitnostr.com

# 3. Preview a patch with the approved NOSTR_SECRET_KEY signer (no `;` in the subject: nak splits -t values there)
nak event -k 1617 \
  -t a="30617:<owner-hex>:<repo>" \
  -t p="<owner-hex>" \
  -t r="<euc-sha>" \
  -t t=root \
  -t subject="Handle empty retention range" \
  -c @0001-fix.patch < /dev/null > patch.json
```
Review the patch and [publish and verify the saved event](nip34-issues.md#publish-and-verify-a-saved-event).

## 2. Maintainer workflow: triage, apply, merge, and close

### Inspect and merge

In a clean checkout with `nip34.json`, set `ROOT` to the full PR ID and `TARGET` to the intended local target branch. Use `--all` for closed items or append a unique ID prefix to inspect a thread.

```sh
nak git patch
nak git pr
nak git pr "$ROOT"
```

`nak git pr` shows the root ID even when an update supplies the tip. Fetch the signed root on each reviewed relay. Verify its ID and repo coordinate, then set `AUTHOR` to its hex `pubkey`.

```sh
nak req -k 1618 -i "$ROOT" "$RELAY"
```

Query each relay for updates by that author.

```sh
nak req -k 1619 -a "$AUTHOR" -t E="$ROOT" "$RELAY"
```

From the newest valid update across those relays, or the original PR if there are none, record the full event ID as `SOURCE_ID`, the full `c` commit ID as `TIP` and one reviewed HTTPS clone URL as `CLONE`. For GRASP, fetch that event's ref directly. `nak git pr pull` can pick up a new clone URL after review. Stop on any error.

```sh
git switch "$TARGET" &&
  git -c http.followRedirects=false fetch --no-tags --no-recurse-submodules "$CLONE" "refs/nostr/$SOURCE_ID" &&
  git rev-parse --verify 'FETCH_HEAD^{commit}'
```

Require the printed SHA to equal `TIP`. Review `git diff "HEAD...$TIP"` and test that exact commit. Keep `TIP` fixed through the merge. In v0.23.0, `nak git pr merge "$ROOT"` can fetch a newer, unreviewed update and publishes kind 1631 before the push. For a reviewed merge, confirm authorization and merge the pinned SHA with Git.

```sh
git symbolic-ref --short HEAD | grep -Fxq -- "$TARGET" &&
  git merge --no-ff --no-edit "$TIP"
```

Check that a new merge commit was created with `TIP` as its second parent. Test the result and record the full `git rev-parse HEAD` as `MERGE`.

### Push and check status

**Before pushing a merge or applied patch**, check the helper's publication settings and destinations, including the signer's write relays. [ngit v3.3.0](https://github.com/DanConwayDev/ngit-cli/blob/v3.3.0/src/bin/ngit/git_remote_helper/push.rs#L252-L273) can publish kind 1631 during a push to `nostr://`, even if no relay accepts the new state. If status publication must wait for verification, stop before using an auto-publishing helper.

Review every incoming commit message. On the default branch, text such as `implements #0afd5344` can [resolve a separate issue under the maintainer's signature](https://github.com/DanConwayDev/ngit-cli/blob/v3.3.0/tests/git_push_merge.rs#L1353-L1398). Set `REMOTE_TIP` to the verified current target SHA and `MERGE` to the proposed tip, including for applied patches.

```sh
git log --format=%B "$REMOTE_TIP..$MERGE"
```

Resolve references to full issue IDs. Stop if any automatic action is unclear or lacks approval. With the push and all resulting publications authorized, push the reviewed commit.

```sh
git push origin "${MERGE:?}:refs/heads/$TARGET"
```

After **every** push attempt, even on error, check each destination relay for the proposal root and then each affected issue ID. Repeat the query with each ID as `ROOT`. A [relay refusal](nip34-issues.md#publish-and-verify-a-saved-event) leaves status unknown even if the command exits zero.

```sh
nak req -k 1631 -t e="$ROOT" "$RELAY"
```

Check the signer, root and exact commit (`merge-commit`, ngit's `merge-commit-id`, or `applied-as-commits`). For issue resolutions, check the source commit in `c`. Follow [multi-GRASP verification](../SKILL.md) with explicit relays. Require the pushed SHA in signed state and on every server. If verification fails, report any premature status and stop.

Restore `ROOT` to the proposal ID before handling its status.

- If a matching status exists, [verify and reuse its signed JSON](nip34-issues.md#publish-and-verify-a-saved-event) for missing repo relays only.
- If all queries succeeded and no matching status exists, use the [status recipe](nip34-issues.md#inspect-create-and-change-status) with kind 1631 and `-t merge-commit="$MERGE" -t r="$MERGE"`. Review, publish and read back the saved event.

For patches, set `PATCH_ID` to the full kind-1617 event ID and save its content as the patch file.

```sh
nak req --jq .content --jq-raw -k 1617 -i "$PATCH_ID" "$RELAY" > 0001.patch
```

Inspect the file, run `git apply --check 0001.patch`, then `git am 0001.patch`. Follow the same push and status checks with the patch root and applied SHA. For a manual 1631, use `-t q="$PATCH_ID" -t applied-as-commits="$COMMIT" -t r="$COMMIT"`.

## 3. Authorization & reconciliation rules

- **Who can change status:** Only the proposal/issue **author** OR an **authorized maintainer** (the repo owner pubkey from `30617:<owner>:<repo>` plus any hex pubkeys listed in the repo's `kind 30617` `maintainers` tag). Status events from any other pubkey must be ignored.
- **Most recent wins:** Among authorized status events referencing `<root-event-id>` via an `e` tag, the event with the highest `created_at` (ties broken by event ID) determines current state (`open`, `applied`, `closed`, `draft`).
- **Multi-relay consistency:** Always publish status events to **every** relay in the repo's `kind 30617` `relays` tag and verify readback on each one. If a relay drops a write, verbatim-republish the signed JSON (`nostrctl.py republish`) rather than signing a duplicate event.
