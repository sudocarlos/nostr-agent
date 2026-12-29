# Static sites (nsites, NIP-5A)

A site is a signed manifest that maps paths to files on Blossom servers: kind 15128 for an account's one root site, kind 35128 with a `d` tag for a named site. Use `ngit nsite publish`. It signs with the login that `ngit` already has, so do not ask for a new bunker connection before you [check the signer](#choose-the-signer). Tested with ngit 3.3.0; read `ngit nsite --help` for the installed version.

`git push` does not update a site. Publish again after each build.

## Check the build

Build first, then pass the output directory, not the source. `ngit` runs no build, applies no ignore files and uploads every regular file, so look for secrets and source files too. This lists the files that cause trouble:

```sh
find <build-dir> \( -type l -o -type f -empty -o -type f ! -name '?*.*' \)
```

- **A symlink, or a file without an extension such as `CNAME` or `.nojekyll`, stops the whole publish.** Remove it from the build output.
- **The command above does not find everything that `ngit` refuses:** names with `#`, `%` or `?`, names that end in a dot, and files with the same bytes but different types, such as an empty `a.css` and an empty `b.js`.
- **Some servers reject empty files.** `nak serve --blossom` did, with a missing `Content-Length` error. VitePress 1.6.4 has been seen to write an empty `vp-icons.css`; a one-line CSS comment in it avoids the problem. `ngit` itself accepts an empty file, but public servers are untested.

Run `ngit` inside a git repository that has a `nostr://` remote, or add `--repo <nostr-url>`. It fails outside a git repository even with `--repo`.

## Fetch the current manifest

Before an update, get the newest copy from several relays. For a root site, use `-k 15128` and leave out `-d`.

```sh
nak req -k 35128 -a <owner-npub> -d <site-id> wss://<relay-1> wss://<relay-2> < /dev/null | python3 -c '
import json, sys
newest = max((json.loads(line) for line in sys.stdin if line.startswith("{")), key=lambda event: event["created_at"])
print(*(tag for tag in newest["tags"] if tag[0] not in ("path", "x") or tag[1] == "/404.html"), sep="\n")'
```

If it finds nothing, it stops with a `max()` error. Then ask the operator for the site's id and relays. Do not assume that the site is new.

Reuse the `d`, `title`, `description`, `source`, `server` and `relay` values:

- **Without `--id`, `ngit` publishes the account's root site** and replaces the one that is there. An id has 1 to 13 characters: `a-z`, `0-9` and `-`, but no `-` at the end.
- **What you leave out is lost.** A missing title or description is removed, and a missing source becomes the selected repository. `ngit` also drops tags it has no option for, such as `app`: if the manifest has any, ask the operator first.
- **If it prints a `/404.html` that the build does not have, the site uses `--fallback`.** Pass the option again, usually as `--fallback /index.html`, or the page is lost.
- **Name every relay and server.** With `--relay`, other relays, even the repository's own, can keep the old version.
- A `.nsite/config.json` in the project supplies defaults. Options win over it, but an `id` in it makes a named site even without `--id`: add `--no-config` to publish the root site.

## Choose the signer

```sh
ngit account whoami --offline --json
git config nostr.signer
```

The `npub` must be the site's owner, not the agent's own identity. If it is not listed, ask the operator.

One npub can have several saved connections. `--signer <npub>` uses the one marked `npub_default`, which can differ from the one that `git push` uses. Prefer the alias from `git config nostr.signer`, but only if `whoami` lists it under the owner's npub: it can be the agent's own profile. Otherwise use one of the owner's `aliases`. In practice, an npub has picked a stale connection and failed with "Invalid or missing bunker secret", while the alias worked.

## Publish

Publishing is public. With a remote signer it also needs several approvals, so tell the operator what will be published and how many approvals to expect, and wait until they are ready. ngit 3.3.0 asks for one upload authorization per 20 new files, plus one signature for the manifest: 24 new files took two and one. The signer may ask for more, for example to log in to a relay.

```sh
ngit --signer <alias> nsite publish <build-dir> --id <site-id> \
  --title "<title>" --description "<description>" \
  --source "nostr://<npub>/<relay-host>/<repo>" \
  --blossom-server https://<server> \
  --relay wss://<relay-1> --relay wss://<relay-2> --json < /dev/null
```

Read the JSON, not only the exit code:

- `command_status` is `ok` or `error`. `result.changed` is `false` if the site was already up to date.
- `result.blossom.problems[]` lists uploads that were not confirmed.
- `result.publication.relays[]` has a `status` per relay. One `accepted` is enough for `ok`, so look for `rejected`. The list is empty if nothing changed.
- `warnings[]`, and after a failed upload `error.details.blobs`.

**A failed upload leaves the live site as it was.** The manifest is signed only after every file is confirmed on a server. Rerun the same command: it skips the files that are stored.

**Rerunning the same command does not repair a relay that missed the manifest**, because `ngit` does not send an unchanged site again. Copy the signed event instead, which needs no approval. For a root site, use `-k 15128` and leave out `-d`.

```sh
nak req -k 35128 -a <owner-npub> -d <site-id> wss://<good-relay> < /dev/null | nak event wss://<missing-relay>
```

## Read back

An accepted publish does not prove that a relay serves it. This compares the manifest on each relay with the build, then downloads every file from every server and checks its SHA-256. It exits 1 if anything is missing or different, or if the relays have different versions. The ID after each relay must be the `result.event_id` of the publish. For a root site, pass `""` as the site id.

```sh
python3 -c '
import hashlib, json, pathlib, subprocess, sys, urllib.request
owner, site, build, *relays = sys.argv[1:]
sha256 = lambda data: hashlib.sha256(data).hexdigest()
root = pathlib.Path(build)
files = {"/" + path.relative_to(root).as_posix(): sha256(path.read_bytes()) for path in root.rglob("*") if path.is_file()}
query = ["-k", "35128", "-d", site] if site else ["-k", "15128"]
servers, versions, failed = set(), set(), not files
for relay in relays:
    out = subprocess.run(["nak", "req", *query, "-a", owner, relay], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, text=True).stdout
    events = [json.loads(line) for line in out.splitlines() if line.startswith("{")]
    newest = max(events, key=lambda event: event["created_at"], default={"id": "", "tags": []})
    tags = newest["tags"]
    versions.add(newest["id"])
    same = files == {tag[1]: tag[2] for tag in tags if tag[0] == "path"}
    servers |= {tag[1].rstrip("/") for tag in tags if tag[0] == "server"}
    failed |= not same
    print("ok" if same else "DIFFERENT" if events else "MISSING", relay, newest["id"])
for server in sorted(servers):
    for path, digest in files.items():
        try:
            request = urllib.request.Request(server + "/" + digest, headers={"User-Agent": "nsite-check"})
            problem = "" if sha256(urllib.request.urlopen(request, timeout=30).read()) == digest else "wrong hash"
        except OSError as error:
            problem = error
        if problem:
            failed = True
            print("BAD FILE", server, path, problem)
if len(versions) > 1:
    print("The relays have different versions")
sys.exit(failed or not servers or len(versions) > 1)' <owner-npub> <site-id> <build-dir> wss://<relay-1> wss://<relay-2>
```

With `--fallback`, the manifest has an extra `/404.html`, so the relays show `DIFFERENT`.

## If ngit cannot do it

`nak nsite upload` is only a fallback. In nak v0.23.0 its upload authorization expires after 60 seconds, which is tight when a person approves by hand; ngit's lasted for hours in a test. `nak` also does not use the `ngit` login, so it needs [its own key](identity.md#sign-with-the-saved-key).
