# OCI container images (`ncontainer.io`)

A container repository on Nostr is a signed kind `30624` addressable event (`d` tag = lowercase OCI repository name) that maps OCI tags to manifest SHA-256 digests (`["tag", "<tag>", "<64-hex>"]`) and lists the Blossom servers (`["server", "<url>"]`) holding every reachable layer, config, and manifest blob.

Read-only OCI gateways such as `ncontainer.io` resolve those events and serve blobs so standard runtimes can pull without a registry account:

```sh
docker pull ncontainer.io/<npub>/<repo>:<tag>
docker pull ncontainer.io/<naddr>:<tag>
docker pull ncontainer.io/<nip05-domain>/<repo>:<tag>
```

Use `ngit container publish` (alias `ngit oci publish`) when publishing from a NIP-34 git repository. It signs with the login that `ngit` already has, so check the signer before asking for a new bunker connection. Tested with `ngit` 3.3.0; read `ngit container --help` for the installed version.

When there is no NIP-34 git repository, use the [`nak` + Blossom fallback](#without-a-nip-34-repository-nak--blossom).

## Export an OCI image layout

`ngit` does not build images or push to registries. Export an OCI image-layout directory (`oci-layout`, `index.json`, `blobs/sha256/*`) first:

```sh
# Podman
podman push <image>:<tag> oci:/tmp/<repo>:<tag>

# Docker (buildx writes a tar; unpack it into a layout directory)
docker buildx build --output type=oci,dest=/tmp/<repo>.tar,name=<tag> .
mkdir -p /tmp/<repo> && tar -xf /tmp/<repo>.tar -C /tmp/<repo>

# Skopeo (copy an existing local or remote image into an OCI layout)
skopeo copy containers-storage:<image>:<tag> oci:/tmp/<repo>:<tag>
```

- **Tags come from `org.opencontainers.image.ref.name` annotations in `index.json`.** Directory names, tar filenames, and git tags are ignored. Check that every manifest entry you want published has that annotation before running `ngit container publish`.
- **Disk headroom:** `ngit` needs temporary disk space roughly equal to the largest layer.

## Choose the signer

Run `ngit container publish` inside a git repository as a confirmed maintainer (it fails outside a git repository even with `--repo`). Pass `--repo <REMOTE|NADDR|NOSTR-URL>` to pick the target repository when there are multiple or no `nostr://` remotes.

```sh
ngit account whoami --offline --json
git config nostr.signer
```

The `npub` must be a confirmed maintainer of the repository, not an unrelated identity. Prefer the alias from `git config nostr.signer` when `whoami` lists it under that `npub`; otherwise pick one of its `aliases` (see [nsites.md](nsites.md#choose-the-signer) for why aliases are more reliable than bare npubs).

## Publish with `ngit container publish`

Publishing is public and permanent. Tell the operator what repository, tags, Blossom servers, and relays will be used before signing.

```sh
ngit --signer <alias> container publish <repo> \
  --layout <layout-dir> \
  --blossom-server https://<server-1> \
  --blossom-server https://<server-2> \
  --relay wss://<relay-1> --relay wss://<relay-2> \
  --title "<title>" --description "<description>" \
  --source "https://<source-url>" --json < /dev/null
```

- **Merge is the default:** publishing updates the tags present in `<layout-dir>` and keeps older tags, server hints, omitted metadata, and unknown event tags. Pass `--replace` only when the operator explicitly asks to drop old tags and replace the entire tag map.
- **Keep a relay holding the current event reachable** when changing relay sets, or a merge could miss older tags.
- **Blossom servers:** omitting `--blossom-server` falls back to the publisher's kind `10063` Blossom server list. Passing `--blossom-server` replaces the configured list; passing `--relay` adds to the repository's relay set. Use two or more Blossom servers for redundancy.
- **Checked-in config:** `.ngit/containers.yaml` in the repo root supplies defaults (`schema: 1`, `publication.blossom_servers`, `publication.relays`, `containers.<repo>.layout`, `containers.<repo>.source`). Pass `--manifest <path>` for another file or `--no-manifest` to ignore it.

Read the JSON output, not only the exit code:

- `command_status` is `"ok"` or `"error"`.
- `result.relays[]` lists `{"url": "...", "accepted": true|false}`. One accepted relay is enough for `"ok"`, so inspect every entry when full fanout matters.
- `result.event_id` is raw 64-char hex (not `nevent1...`), alongside `result.naddr`.
- `result.blobs[]` reports per-server upload status (`uploaded`, `already_present`, `failed`).
- On failure, `error.details.blobs[]` and `error.details.possible_orphan_blobs[]` show what failed. No kind `30624` event is signed until every blob is confirmed on at least one selected server; a failed preflight is safe to retry.

If a relay missed the signed event, copy it from a relay that has it (no new signature needed):

```sh
nak req -k 30624 -a <owner-npub> -d <repo> wss://<good-relay> < /dev/null | nak event wss://<missing-relay>
```

## Read back and verify

An accepted publish does not prove that every relay serves the same version or that every Blossom server serves every reachable blob (manifests, nested image indexes, configs, and layers). This checks each relay's newest kind `30624` event and verifies the SHA-256 of every reachable blob on every advertised Blossom server:

```sh
python3 -c '
import hashlib, json, subprocess, sys, urllib.request
owner, repo, *relays = sys.argv[1:]
def fetch_blob(server, digest, keep=False):
    req = urllib.request.Request(server + "/" + digest, headers={"User-Agent": "container-check"})
    h, chunks = hashlib.sha256(), []
    with urllib.request.urlopen(req, timeout=30) as resp:
        while chunk := resp.read(65536):
            h.update(chunk)
            if keep:
                chunks.append(chunk)
    if h.hexdigest() != digest:
        raise ValueError("wrong hash")
    return b"".join(chunks) if keep else b""
def walk_manifest(server, digest, seen):
    if digest in seen:
        return
    seen.add(digest)
    doc = json.loads(fetch_blob(server, digest, keep=True))
    if "config" in doc:
        cfg = doc["config"]["digest"].removeprefix("sha256:")
        if cfg not in seen:
            seen.add(cfg); fetch_blob(server, cfg)
    for layer in doc.get("layers", []):
        ld = layer["digest"].removeprefix("sha256:")
        if ld not in seen:
            seen.add(ld); fetch_blob(server, ld)
    for child in doc.get("manifests", []):
        walk_manifest(server, child["digest"].removeprefix("sha256:"), seen)
versions, servers, tag_digests, failed = set(), set(), {}, False
for relay in relays:
    out = subprocess.run(["nak", "req", "-k", "30624", "-a", owner, "-d", repo, relay], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, text=True).stdout
    events = [json.loads(line) for line in out.splitlines() if line.startswith("{")]
    if not events:
        failed = True; print("MISSING", relay); continue
    newest = max(events, key=lambda e: e["created_at"])
    versions.add(newest["id"])
    tags = newest["tags"]
    servers |= {t[1].rstrip("/") for t in tags if t[0] == "server"}
    tag_digests.update({t[1]: t[2] for t in tags if t[0] == "tag" and len(t) >= 3})
    print("ok", relay, newest["id"])
for server in sorted(servers):
    seen = set()
    for tag, digest in sorted(tag_digests.items()):
        try:
            walk_manifest(server, digest, seen)
        except Exception as err:
            failed = True; print("BAD BLOB", server, tag, digest, err)
if len(versions) > 1:
    print("The relays have different versions")
sys.exit(failed or not servers or not tag_digests or len(versions) > 1)' <owner-npub> <repo> wss://<relay-1> wss://<relay-2>
```

## Without a NIP-34 repository (`nak` + Blossom)

`ngit container publish` requires a NIP-34 git repository. To publish an OCI layout for `ncontainer.io` without a git repository, upload every blob in `<layout-dir>/blobs/sha256/` to your Blossom servers and publish a kind `30624` event with `nak`.

Load the signing key per [identity.md](identity.md#sign-with-the-saved-key) first (`export NOSTR_SECRET_KEY=` right before reading a `0600` key file so a failed read never falls back to `nak`'s machine default key).

1. Upload every blob in `<layout-dir>/blobs/sha256/` (layers, config, and manifest JSON) to each Blossom server:

```sh
(set -e
for blob in <layout-dir>/blobs/sha256/*; do
  nak blossom upload -s https://<server-1> "$blob" < /dev/null
done)
```

2. Build and publish the kind `30624` event (each `tag` entry uses the bare 64-char hex digest from `index.json`, without the `sha256:` prefix):

```sh
python3 -c '
import json, pathlib, sys
layout, repo, title, desc, source, *servers = sys.argv[1:]
index = json.loads((pathlib.Path(layout) / "index.json").read_text())
tags = [["d", repo]]
for m in index.get("manifests", []):
    ref = (m.get("annotations") or {}).get("org.opencontainers.image.ref.name")
    if ref:
        tags.append(["tag", ref, m["digest"].removeprefix("sha256:")])
if not any(t[0] == "tag" for t in tags):
    sys.exit("no org.opencontainers.image.ref.name tags in index.json")
for s in servers:
    tags.append(["server", s])
if title: tags.append(["title", title])
if desc: tags.append(["description", desc])
if source: tags.append(["source", source])
print(json.dumps({"kind": 30624, "tags": tags, "content": ""}))' <layout-dir> <repo> "<title>" "<description>" "https://<source-url>" https://<server-1> > draft.json && \
nak event wss://<relay-1> wss://<relay-2> < draft.json
```

When updating an existing standalone image, fetch the newest kind `30624` event first (`nak req -k 30624 -a <owner-npub> -d <repo> wss://<relay-1> < /dev/null`) and preserve any existing `tag` and `server` entries you intend to keep, then run the [read-back check](#read-back-and-verify).
