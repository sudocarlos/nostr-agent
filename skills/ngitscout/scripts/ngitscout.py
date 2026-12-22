#!/usr/bin/env python3
"""ngitscout — Nostr-first open-source scouting across NIP-34, GitHub, and GitLab.

Open-source-first lookup for coding agents:

  ngitscout search "<terms>"      Nostr NIP-34 (first) + GitHub + GitLab repos
  ngitscout nostr  "<terms>"      Nostr NIP-34 repos only (cached after first use)
  ngitscout fresh  "<terms>"      re-crawl Nostr git relays via nak, then search
  ngitscout peek   owner/repo <path> [path ...]   read GitHub files via REST/raw API
  ngitscout tree   owner/repo     list a GitHub repo's file tree via the REST API

Design rules:
- python3 stdlib only; `fresh` additionally uses `nak` (resolved via PATH,
  NGITSCOUT_NAK/GITSCOUT_NAK, or SHA-256-pinned bootstrap).
- Unauthenticated GitHub & GitLab REST endpoints — no login, no gh CLI.
- Nostr NIP-34 results always print FIRST so star counts never bury Nostr projects.
- Never clone a repo to evaluate it: peek reads a handful of files over HTTP.
"""
import argparse
import datetime
import glob
import hashlib
import http.client
import json
import math
import os
import ssl
import subprocess
import sys
import tempfile
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import _nak_bootstrap as nak_bootstrap

VERSION = "1.0.0"
UA = f"ngitscout/{VERSION} (open-source-first lookup; stdlib-only)"
GITHUB_API = "https://api.github.com"
GITLAB_API = "https://gitlab.com/api/v4"
MAX_RESPONSE_BYTES = 5_000_000
SSL_CONTEXT = ssl.create_default_context()
DEBUG = False

SKILL_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASELINE_URL = (
    "https://raw.githubusercontent.com/sudocarlos/nostr-agent/"
    "c4cafa38d8cf057859406a217f94ed18965e689d/skills/ngitscout/data"
)
BASELINE_SHA256 = {
    "fresh.jsonl": "f4dc709b8c280d6a3b22209060a9d2319c2797d0e911926a78ae08bc9e48704c",
    "repos.jsonl": "12584d19786bd0b7827f3a38c78718c6287d9647ba7d3cd210464329a01c3fb9",
}
RELAYS_FILE = os.path.join(SKILL_DIR, "references", "ngit-crawl-relays.txt")


def _fresh_cache_path():
    root = os.environ.get("XDG_CACHE_HOME") or os.path.join(
        os.path.expanduser("~"), ".cache"
    )
    return os.path.join(root, "ngitscout", "fresh.jsonl")

CHARSET = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"


# ---------- tiny HTTP (stdlib only) ----------


def _debug(msg):
    if DEBUG:
        print(f"[debug] {msg}", file=sys.stderr)


def http_get(url, timeout=20, headers=None, max_bytes=MAX_RESPONSE_BYTES):
    _debug(f"GET {url}")
    req = urllib.request.Request(url, headers={"User-Agent": UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout, context=SSL_CONTEXT) as r:
        data = r.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ValueError(f"response exceeded {max_bytes} byte limit")
    return data


def http_json(url, timeout=20):
    return json.loads(http_get(url, timeout=timeout).decode("utf-8"))


def api_json(base_url, path, timeout=20):
    url = path if path.startswith("http") else base_url + path
    try:
        return http_json(url, timeout=timeout), None
    except urllib.error.HTTPError as e:
        if DEBUG:
            traceback.print_exc(file=sys.stderr)
        retry = e.headers.get("Retry-After") if e.headers else None
        return None, f"HTTP {e.code}" + (f" (Retry-After {retry}s)" if retry else "")
    except Exception as e:
        if DEBUG:
            traceback.print_exc(file=sys.stderr)
        return None, f"{e.__class__.__name__}: {e}" if str(e) else e.__class__.__name__


def github_json(path, timeout=20):
    return api_json(GITHUB_API, path, timeout=timeout)


def gitlab_json(path, timeout=20):
    return api_json(GITLAB_API, path, timeout=timeout)


# ---------- NIP-19 npub encoding (bech32, stdlib) ----------


def bech32_polymod(values):
    gen = [0x3B6A57B2, 0x26508E6D, 0x1EA119FA, 0x3D4233DD, 0x2A1462B3]
    chk = 1
    for v in values:
        b = chk >> 25
        chk = (chk & 0x1FFFFFF) << 5 ^ v
        for i in range(5):
            chk ^= gen[i] if ((b >> i) & 1) else 0
    return chk


def _hrp_expand(hrp):
    return [ord(c) >> 5 for c in hrp] + [0] + [ord(c) & 31 for c in hrp]


def npub_checksum(values):
    poly = bech32_polymod(_hrp_expand("npub") + list(values) + [0] * 6) ^ 1
    return [(poly >> 5 * (5 - i)) & 31 for i in range(6)]


def _convertbits_8_to_5(data):
    acc = 0
    bits = 0
    ret = []
    for b in data:
        acc = (acc << 8) | b
        bits += 8
        while bits >= 5:
            bits -= 5
            ret.append((acc >> bits) & 31)
    if bits:
        ret.append((acc << (5 - bits)) & 31)
    return ret


def npub_short(hexkey, n=12):
    try:
        data = bytes.fromhex(hexkey)
        if len(data) != 32:
            raise ValueError("expected 32-byte pubkey")
        values = _convertbits_8_to_5(data)
        checksum = npub_checksum(values)
        enc = "".join(CHARSET[v] for v in values + checksum)
        return "npub1" + (enc if n >= len(enc) else enc[:n] + "…")
    except Exception:
        return (hexkey or "?")[:10] + "…"


# ---------- scoring & matching ----------


def terms(kw):
    return [t.lower() for t in kw.split() if t.strip()]


def hits_in(text, kw_list):
    tl = text.lower()
    return sum(1 for t in kw_list if t in tl)


def freshness_adjustment(updated, today=None):
    if not updated:
        return 0.0
    try:
        dt = datetime.date.fromisoformat(str(updated)[:10])
    except ValueError:
        return 0.0
    age_days = ((today or datetime.date.today()) - dt).days
    if age_days <= 180:
        return 2.0
    if age_days <= 365:
        return 1.0
    if age_days <= 730:
        return 0.0
    return -2.0


def forge_score(hits, stars, forks, updated="", archived=False, today=None):
    base = hits * 10 + 2 * math.log10(1 + max(0, stars)) + math.log10(1 + max(0, forks))
    return round(
        base + freshness_adjustment(updated, today=today) - (5.0 if archived else 0.0), 1
    )


# ---------- nostr NIP-34 corpus ----------


def _first(ev_tags, key):
    for t in ev_tags:
        if t and t[0] == key and len(t) > 1 and t[1]:
            return t[1]
    return ""


def _row_from_distilled(d):
    return dict(
        pubkey=d.get("pubkey", ""),
        name=d.get("name", "?"),
        desc=d.get("desc", ""),
        clone=d.get("clone", ""),
        web=d.get("web", ""),
        tags=[x for x in (d.get("t") or []) if x],
        created=int(d.get("created") or 0),
    )


def _row_from_event(ev):
    tags = ev.get("tags", [])
    name = _first(tags, "name") or _first(tags, "d") or "?"
    created = ev.get("created_at", 0)
    tvals = [t[1] for t in tags if len(t) > 1 and t[0] == "t" and t[1]]
    return dict(
        pubkey=ev.get("pubkey", ""),
        name=name,
        desc=_first(tags, "description"),
        clone=_first(tags, "clone") or _first(tags, "web"),
        web=_first(tags, "web"),
        tags=[x for x in tvals if x],
        created=int(created or 0),
    )


def _corpus_paths():
    fresh = _fresh_cache_path()
    baseline = Path(fresh).parent / "baseline"
    for name, digest in BASELINE_SHA256.items():
        path = baseline / name
        try:
            if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                data = http_get(f"{BASELINE_URL}/{name}")
                if hashlib.sha256(data).hexdigest() != digest:
                    raise ValueError("SHA-256 mismatch")
                baseline.mkdir(parents=True, exist_ok=True)
                with tempfile.TemporaryDirectory(dir=baseline) as tmp:
                    staged = Path(tmp) / name
                    staged.write_bytes(data)
                    staged.replace(path)
            yield glob.escape(str(path))
        except (OSError, ValueError, http.client.HTTPException) as exc:
            print(f"[nostr: skipping baseline {name} ({exc}), searching available cache; if it is not writable, set XDG_CACHE_HOME to a writable directory]", file=sys.stderr)
    yield glob.escape(fresh)


def load_nostr_corpus(globs=None):
    """Dedupe (pubkey, name) across corpus files, newest announcement wins."""
    seen = {}
    loaded = 0
    patterns = globs if globs is not None else _corpus_paths()
    for pat in patterns:
        for path in sorted(glob.glob(pat)):
            try:
                fh = open(path, encoding="utf-8", errors="replace")
            except OSError:
                continue
            with fh:
                for line in fh:
                    line = line.strip()
                    if not line.startswith("{"):
                        continue
                    try:
                        obj = json.loads(line)
                    except Exception:
                        continue
                    if obj.get("kind") == 30617:
                        row = _row_from_event(obj)
                    elif obj.get("pubkey") and obj.get("name") is not None:
                        row = _row_from_distilled(obj)
                    else:
                        continue
                    loaded += 1
                    key = (row["pubkey"], row["name"].lower())
                    if key not in seen or row["created"] > seen[key]["created"]:
                        seen[key] = row
    return list(seen.values()), loaded


def search_nostr(kw_list, limit=None, globs=None):
    rows, loaded = load_nostr_corpus(globs=globs)
    out = []
    for r in rows:
        n = hits_in(f"{r['name']} {r['desc']} {' '.join(r['tags'])}", kw_list)
        if n:
            row = dict(r)
            row["hits"] = n
            out.append(row)
    out.sort(key=lambda r: (-r["hits"], -r["created"]))
    return (out[:limit] if limit else out), loaded


def crawl_fresh(limit=500, per_relay_timeout=90):
    try:
        with open(RELAYS_FILE, encoding="utf-8") as fh:
            relays = [
                line.strip()
                for line in fh
                if line.strip() and not line.startswith("#")
            ]
    except OSError:
        print(
            "[nostr: relay list missing at references/ngit-crawl-relays.txt] — skipping fresh crawl",
            file=sys.stderr,
        )
        return 0
    nak_bin = nak_bootstrap.ensure_nak(SKILL_DIR)
    if not nak_bin:
        print(
            "[nostr: fresh crawl needs nak and bootstrap failed — using corpus cache only]",
            file=sys.stderr,
        )
        return 0

    fresh_cache = _fresh_cache_path()
    os.makedirs(os.path.dirname(fresh_cache), exist_ok=True)
    seen = {}
    # Load existing fresh cache rows so we rewrite a clean, deduped file
    if os.path.isfile(fresh_cache):
        existing, _ = load_nostr_corpus(globs=[glob.escape(fresh_cache)])
        for row in existing:
            seen[(row["pubkey"], row["name"].lower())] = row

    total = 0
    for relay in relays[:10]:
        # Never pass --uniq (truncates/corrupts nak req streams); dedupe in Python.
        # Always pass stdin=DEVNULL so nak req does not wait on stdin filters.
        cmd = [nak_bin, "req", "-k", "30617", "--paginate", "-l", str(limit), relay]
        _debug("RUN " + " ".join(cmd))
        try:
            r = subprocess.run(
                cmd,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=per_relay_timeout,
            )
        except (subprocess.TimeoutExpired, FileNotFoundError, OSError) as e:
            print(f"[nostr: {relay} skipped: {e.__class__.__name__}]", file=sys.stderr)
            continue
        n = 0
        for line in r.stdout.splitlines():
            if not line.startswith("{"):
                continue
            try:
                ev = json.loads(line)
            except Exception:
                continue
            if ev.get("kind") == 30617:
                row = _row_from_event(ev)
                key = (row["pubkey"], row["name"].lower())
                if key not in seen or row["created"] > seen[key]["created"]:
                    seen[key] = row
                n += 1
        print(f"[nostr: {relay} -> {n} announcements]", file=sys.stderr)
        total += n

    if total > 0:
        tmp = fresh_cache + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            for row in sorted(seen.values(), key=lambda r: (-r["created"], r["name"].lower())):
                distilled = {
                    "pubkey": row["pubkey"],
                    "name": row["name"],
                    "desc": row["desc"],
                    "clone": row["clone"],
                    "web": row["web"],
                    "t": row["tags"],
                    "created": row["created"],
                }
                fh.write(json.dumps(distilled, ensure_ascii=False) + "\n")
        os.replace(tmp, fresh_cache)
    return total


def print_nostr_section(rows, max_rows=15, more_flag="--max-rows"):
    print(f"## Nostr NIP-34 repos ({len(rows)} hits — always shown first, never buried)")
    if not rows:
        print("  (no Nostr corpus hits; run `ngitscout fresh '<terms>'` to re-crawl relays)")
        return
    hdr = f"{'HITS':<4} {'UPDATED':<10} {'NPUB':<16} {'TAGS':<18} NAME — CLONE"
    print("  " + hdr)
    print("  " + "-" * len(hdr))
    for r in rows[:max_rows]:
        clone = r["clone"] or r["web"] or "-"
        npub = npub_short(r["pubkey"]) if r["pubkey"] else "?"
        updated = (
            time.strftime("%Y-%m-%d", time.gmtime(r["created"]))
            if r["created"]
            else "-"
        )
        tstr = ",".join(r["tags"][:3])[:18] or "-"
        print(f"  {r['hits']:<4} {updated:<10} {npub:<16} {tstr:<18} {r['name']} — {clone}")
        if r["desc"]:
            print(f"  {'':<4} {'':<10} {'':<16} {'':<18}   {r['desc'][:110]}")
    if len(rows) > max_rows:
        print(
            f"[nostr: showing {max_rows} of {len(rows)} rows — pass {more_flag} for more]",
            file=sys.stderr,
        )


# ---------- github ----------


def search_github(kw_list, per_page=10):
    q = urllib.parse.quote(" ".join(kw_list) + " in:name,description")
    rows, err = github_json(f"/search/repositories?q={q}&per_page={per_page}")
    if err or not isinstance(rows, dict):
        print(
            f"[github: search skipped — {err or 'unexpected response'}]",
            file=sys.stderr,
        )
        return None
    out = []
    for it in rows.get("items", []):
        stars = it.get("stargazers_count", 0) or 0
        forks = it.get("forks_count", 0) or 0
        hits = hits_in(
            f"{it.get('full_name', '')} {it.get('description') or ''}", kw_list
        )
        updated = (it.get("pushed_at") or "")[:10]
        archived = bool(it.get("archived"))
        out.append(
            dict(
                name=it.get("full_name", ""),
                desc=it.get("description") or "",
                url=it.get("html_url", ""),
                license=(it.get("license") or {}).get("spdx_id") or "",
                updated=updated,
                archived=archived,
                stars=stars,
                forks=forks,
                hits=hits,
                score=forge_score(
                    hits, stars, forks, updated=updated, archived=archived
                ),
                default_branch=it.get("default_branch") or "main",
            )
        )
    out.sort(key=lambda r: -r["score"])
    return out


# ---------- gitlab ----------


def search_gitlab(kw_list, per_page=10):
    q = urllib.parse.quote(" ".join(kw_list))
    rows, err = gitlab_json(
        f"/projects?search={q}&per_page={per_page}&order_by=last_activity_at"
    )
    if err or not isinstance(rows, list):
        print(
            f"[gitlab: search skipped — {err or 'unexpected response'}]",
            file=sys.stderr,
        )
        return None
    out = []
    for it in rows:
        stars = it.get("star_count", 0) or 0
        forks = it.get("forks_count", 0) or 0
        name = it.get("path_with_namespace", "")
        desc = it.get("description") or ""
        hits = hits_in(f"{name} {desc}", kw_list)
        updated = (it.get("last_activity_at") or "")[:10]
        archived = bool(it.get("archived"))
        out.append(
            dict(
                name=name,
                desc=desc,
                url=it.get("web_url", ""),
                license="",
                updated=updated,
                archived=archived,
                stars=stars,
                forks=forks,
                hits=hits,
                score=forge_score(
                    hits, stars, forks, updated=updated, archived=archived
                ),
                default_branch=it.get("default_branch") or "main",
            )
        )
    out.sort(key=lambda r: -r["score"])
    return out


def print_forge_section(label, rows, max_rows=15):
    print(f"## {label} repos ({len(rows)} hits — ranked term hits + stars/forks + freshness)")
    if not rows:
        print(f"  (no {label} hits)")
        return
    hdr = (
        f"{'SCORE':<6} {'STARS':<7} {'FORKS':<6} {'UPDATED':<10} "
        f"{'LICENSE':<9} NAME — URL"
    )
    print("  " + hdr)
    print("  " + "-" * len(hdr))
    for r in rows[:max_rows]:
        tag = " [archived]" if r.get("archived") else ""
        print(
            f"  {r['score']:<6} {r['stars']:<7} {r['forks']:<6} "
            f"{r['updated'] or '-':<10} {r['license'] or '-':<9} "
            f"{r['name']}{tag} — {r['url']}"
        )
        if r["desc"]:
            print(
                f"  {'':<6} {'':<7} {'':<6} {'':<10} {'':<9}   {r['desc'][:110]}"
            )
    if len(rows) > max_rows:
        print(
            f"[{label.lower()}: showing {max_rows} of {len(rows)} rows — pass --max-rows for more]",
            file=sys.stderr,
        )


# ---------- peek / tree (GitHub file reading, no clone) ----------


def validate_repo(repo):
    parts = repo.split("/")
    if (
        len(parts) != 2
        or not parts[0]
        or not parts[1]
        or any(c.isspace() for c in repo)
    ):
        print(
            f"[ngitscout: invalid repo {repo!r} — expected owner/name or https://github.com/owner/name]",
            file=sys.stderr,
        )
        sys.exit(2)


def normalize_repo(repo):
    if any(c.isspace() for c in repo):
        validate_repo(repo)
    cleaned = repo
    for prefix in ("https://github.com/", "http://github.com/", "github.com/"):
        if cleaned.lower().startswith(prefix):
            cleaned = cleaned[len(prefix):]
            break
    cleaned = cleaned.rstrip("/")
    if cleaned.endswith(".git"):
        cleaned = cleaned[:-4]
    validate_repo(cleaned)
    return cleaned


def resolve_repo(repo):
    repo = normalize_repo(repo)
    data, err = github_json(f"/repos/{repo}")
    if err or not data:
        print(
            f"[github: cannot resolve {repo} — {err or 'empty response'}; check repo name or network]",
            file=sys.stderr,
        )
        sys.exit(1)
    return data.get("default_branch") or "main", data.get("html_url", "")


def cmd_peek(repo, paths, ref=None, max_chars=16000, max_files=8, as_json=False):
    repo = normalize_repo(repo)
    branch = ref
    if not branch:
        branch, repo_url = resolve_repo(repo)
    else:
        repo_url = f"https://github.com/{repo}"
    enc_branch = urllib.parse.quote(branch, safe="/")
    if len(paths) > max_files:
        print(
            f"[peek: {len(paths)} paths > max {max_files}; read the rest in a second call]",
            file=sys.stderr,
        )
        paths = paths[:max_files]
    json_files = []
    fetched = 0
    for p in paths:
        p = p.lstrip("/")
        enc = urllib.parse.quote(p)
        raw = f"https://raw.githubusercontent.com/{repo}/{enc_branch}/{enc}"
        try:
            blob = http_get(raw, timeout=20)
        except Exception as e:
            if DEBUG:
                traceback.print_exc(file=sys.stderr)
            err_msg = e.__class__.__name__
            print(
                f"[peek: {repo}@{branch}:{p} — fetch failed ({err_msg})]",
                file=sys.stderr,
            )
            if as_json:
                json_files.append(dict(path=p, error=err_msg))
            continue
        fetched += 1
        binary = blob[:2048].find(b"\0") != -1
        text = "" if binary else blob.decode("utf-8", errors="replace")
        truncated = (not binary) and len(text) > max_chars
        shown = text[:max_chars] if truncated else text
        if as_json:
            json_files.append(
                dict(
                    path=p,
                    bytes=len(blob),
                    binary=binary,
                    truncated=truncated,
                    content=None if binary else shown,
                )
            )
            continue
        print(f"### {repo}@{branch}:{p} ({len(blob)} bytes, {repo_url})")
        if binary:
            print("[binary file — skipped]")
            continue
        print(shown)
        if truncated:
            print(
                f"[peek: truncated {p} at {max_chars} of {len(text)} chars — re-run with --max to read more]",
                file=sys.stderr,
            )
    if as_json:
        print(
            json.dumps(
                dict(repo=repo, ref=branch, url=repo_url, files=json_files), indent=1
            )
        )
    if fetched == 0:
        sys.exit(1)


def cmd_tree(repo, ref=None, max_entries=400, as_json=False):
    repo = normalize_repo(repo)
    branch = ref
    if not branch:
        branch, _ = resolve_repo(repo)
    enc_branch = urllib.parse.quote(branch, safe="/")
    data, err = github_json(f"/repos/{repo}/git/trees/{enc_branch}?recursive=1")
    if err or not data:
        print(
            f"[github: tree fetch failed for {repo}@{branch} — {err or 'empty response'}]",
            file=sys.stderr,
        )
        sys.exit(1)
    tree = data.get("tree", [])
    shown = tree[:max_entries]
    if as_json:
        print(
            json.dumps(
                dict(
                    repo=repo,
                    ref=branch,
                    total=len(tree),
                    truncated=bool(data.get("truncated")),
                    entries=[
                        dict(
                            path=e.get("path", ""),
                            type=e.get("type", ""),
                            size=e.get("size"),
                        )
                        for e in shown
                    ],
                ),
                indent=1,
            )
        )
    else:
        print(
            f"### {repo}@{branch} — {len(tree)} entries"
            f"{' (TRUNCATED by GitHub)' if data.get('truncated') else ''}"
        )
        for e in shown:
            kind = {"blob": "f", "tree": "d"}.get(e.get("type"), "?")
            size = e.get("size")
            print(f"{kind} {size or '':>9} {e.get('path', '')}")
    if len(tree) > max_entries:
        print(
            f"[tree: showing {max_entries} of {len(tree)} entries — pass --max to see more]",
            file=sys.stderr,
        )


# ---------- main ----------


ROOT_EXAMPLES = """Examples:
  ngitscout search "git relay" -n 5
  ngitscout nostr "lightning wallet"
  ngitscout fresh "nostr nip17"
  ngitscout peek owner/repo README.md src/config.py
  ngitscout tree https://github.com/owner/repo --max 200

Environment:
  NGITSCOUT_NAK      Explicit path to nak binary (overrides PATH)
  GITSCOUT_NAK       Legacy fallback env var for nak binary path
  XDG_CACHE_HOME     Base cache dir for baseline, fresh.jsonl and nak (default: $HOME/.cache)
"""

SEARCH_EXAMPLES = """Examples:
  ngitscout search "git relay" -n 5
  ngitscout search "markdown parser" --github-only -n 5
  ngitscout search "nip44 encryption" --json
"""

NOSTR_EXAMPLES = """Examples:
  ngitscout nostr "lightning wallet"
  ngitscout nostr "grasp" -n 10 --json
"""

FRESH_EXAMPLES = """Examples:
  ngitscout fresh "nostr nip17"
  ngitscout fresh "relay" --crawl-limit 500 --timeout 90
"""

PEEK_EXAMPLES = """Examples:
  ngitscout peek owner/repo README.md src/config.py --max 16000
  ngitscout peek https://github.com/owner/repo docs/STANDARDS.md --ref develop
  ngitscout peek owner/repo package.json --json
"""

TREE_EXAMPLES = """Examples:
  ngitscout tree owner/repo
  ngitscout tree https://github.com/owner/repo --ref main --max 200 --json
"""


def main(argv=None):
    global DEBUG
    ap = argparse.ArgumentParser(
        prog="ngitscout",
        description=__doc__.split("\n")[0],
        epilog=ROOT_EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("-V", "--version", action="version", version=f"%(prog)s {VERSION}")
    ap.add_argument(
        "--debug",
        action="store_true",
        help="log request URLs, commands, and tracebacks to stderr",
    )
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser(
        "search",
        help="search Nostr NIP-34 (first), GitHub, and GitLab repositories",
        epilog=SEARCH_EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("keywords")
    p.add_argument(
        "-n", "--limit", type=int, default=10, help="per-forge API page size (default 10)"
    )
    p.add_argument(
        "--max-rows", type=int, default=15, help="rows shown per section (default 15)"
    )
    p.add_argument("--json", action="store_true", help="machine-readable JSON output")
    p.add_argument("--github-only", dest="github_only", action="store_true")
    p.add_argument("--gitlab-only", dest="gitlab_only", action="store_true")
    p.add_argument(
        "--no-gitlab", dest="no_gitlab", action="store_true", help="skip GitLab search"
    )
    p.add_argument(
        "--no-nostr", dest="no_nostr", action="store_true", help="skip Nostr corpus search"
    )
    p.add_argument("--debug", action="store_true", default=argparse.SUPPRESS)

    p = sub.add_parser(
        "nostr",
        help="search NIP-34 repos (download once, then use cache)",
        description="Download the pinned baseline on first use. If offline, search available cached rows.",
        epilog=NOSTR_EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("keywords")
    p.add_argument(
        "-n", "--limit", type=int, default=15, help="max rows shown (default 15)"
    )
    p.add_argument("--json", action="store_true", help="machine-readable JSON output")
    p.add_argument("--debug", action="store_true", default=argparse.SUPPRESS)

    p = sub.add_parser(
        "fresh",
        help="re-crawl Nostr NIP-34 relays via nak, then search",
        epilog=FRESH_EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("keywords")
    p.add_argument(
        "-n", "--limit", type=int, default=15, help="max rows shown (default 15)"
    )
    p.add_argument(
        "--crawl-limit", type=int, default=500, help="per-round nak req limit (default 500)"
    )
    p.add_argument(
        "--timeout", type=int, default=90, help="per-relay timeout in seconds (default 90)"
    )
    p.add_argument("--json", action="store_true", help="machine-readable JSON output")
    p.add_argument("--debug", action="store_true", default=argparse.SUPPRESS)

    p = sub.add_parser(
        "peek",
        help="read a few GitHub repo files via the REST API",
        epilog=PEEK_EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("repo", help="owner/name or https://github.com/owner/name")
    p.add_argument("paths", nargs="+", help="repo-relative file paths")
    p.add_argument("--ref", help="branch/tag/sha (default: repo default)")
    p.add_argument(
        "--max", type=int, default=16000, help="max chars printed per file (default 16000)"
    )
    p.add_argument("--json", action="store_true", help="machine-readable JSON output")
    p.add_argument("--debug", action="store_true", default=argparse.SUPPRESS)

    p = sub.add_parser(
        "tree",
        help="list a GitHub repo's file tree via the REST API",
        epilog=TREE_EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("repo", help="owner/name or https://github.com/owner/name")
    p.add_argument("--ref", help="branch/tag/sha (default: repo default)")
    p.add_argument("--max", type=int, default=400, help="max entries printed")
    p.add_argument("--json", action="store_true", help="machine-readable JSON output")
    p.add_argument("--debug", action="store_true", default=argparse.SUPPRESS)

    args = ap.parse_args(argv)
    DEBUG = bool(getattr(args, "debug", False))

    if args.cmd == "peek":
        if args.max < 1:
            print("[ngitscout: --max must be >= 1]", file=sys.stderr)
            sys.exit(2)
        cmd_peek(
            args.repo, args.paths, ref=args.ref, max_chars=args.max, as_json=args.json
        )
        return
    if args.cmd == "tree":
        if args.max < 1:
            print("[ngitscout: --max must be >= 1]", file=sys.stderr)
            sys.exit(2)
        cmd_tree(args.repo, ref=args.ref, max_entries=args.max, as_json=args.json)
        return

    kw = terms(args.keywords)
    if not kw:
        print("[ngitscout: search keywords must not be empty]", file=sys.stderr)
        sys.exit(2)
    if args.limit < 1:
        print("[ngitscout: --limit must be >= 1]", file=sys.stderr)
        sys.exit(2)

    if args.cmd in ("nostr", "fresh"):
        if args.cmd == "fresh":
            crawled = crawl_fresh(limit=args.crawl_limit, per_relay_timeout=args.timeout)
            print(f"[nostr: fresh crawl collected {crawled} announcements]", file=sys.stderr)
        nostr_rows, loaded = search_nostr(kw)
        if args.json:
            print(
                json.dumps(
                    dict(
                        keywords=args.keywords,
                        corpus_rows=loaded,
                        nostr=nostr_rows[: args.limit],
                    ),
                    indent=1,
                )
            )
            return
        print(
            f"# ngitscout: {args.keywords!r} "
            f"({len(nostr_rows)} nostr hits from {loaded} corpus rows)"
        )
        print()
        print_nostr_section(nostr_rows, max_rows=args.limit, more_flag="--limit")
        return

    if args.max_rows < 1:
        print("[ngitscout: --max-rows must be >= 1]", file=sys.stderr)
        sys.exit(2)
    exclusive = args.github_only or args.gitlab_only
    if exclusive:
        want_nostr = False
        want_gh = args.github_only
        want_gl = args.gitlab_only
    else:
        want_nostr = not args.no_nostr
        want_gh = True
        want_gl = not args.no_gitlab

    nostr_rows = []
    if want_nostr:
        nostr_rows, _ = search_nostr(kw)
    requested = []
    gh_rows = []
    if want_gh:
        print("[github: searching …]", file=sys.stderr)
        gh_rows = search_github(kw, per_page=args.limit)
        requested.append(gh_rows)
    gl_rows = []
    if want_gl:
        print("[gitlab: searching …]", file=sys.stderr)
        gl_rows = search_gitlab(kw, per_page=args.limit)
        requested.append(gl_rows)
    if requested and all(r is None for r in requested) and not want_nostr:
        sys.exit(1)
    gh_rows = gh_rows or []
    gl_rows = gl_rows or []

    if args.json:
        print(
            json.dumps(
                dict(
                    keywords=args.keywords,
                    nostr=nostr_rows[: args.max_rows],
                    github=gh_rows,
                    gitlab=gl_rows,
                ),
                indent=1,
            )
        )
        return

    print(
        f"# ngitscout: {args.keywords!r} "
        f"({len(nostr_rows)} nostr hits, {len(gh_rows)} github hits, {len(gl_rows)} gitlab hits)"
    )
    print()
    if want_nostr:
        print_nostr_section(nostr_rows, max_rows=args.max_rows)
        print()
    if want_gh:
        print_forge_section("GitHub", gh_rows, max_rows=args.max_rows)
        print()
    if want_gl:
        print_forge_section("GitLab", gl_rows, max_rows=args.max_rows)


if __name__ == "__main__":
    main()
