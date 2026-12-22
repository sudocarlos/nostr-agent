#!/usr/bin/env python3
"""nostrctl — agent identity, inbound event watching and replies on top of nak.

Subcommands:
  nostrctl identity show|init|set-operator|allow  inspect or configure persistent agent identity & allowlist
  nostrctl watch ...                      stream or poll (--once) operator/allowlist notes & NIP-17 DMs
  nostrctl reply ...                      send a NIP-17 DM or kind-1 reply as the saved identity

Design rules:
- 100% Python stdlib + `nak` binary on PATH (zero third-party Python dependencies).
- Signing key comes ONLY from NOSTR_SECRET_KEY env or --nsec-file <0600-path>.
  Never accepts nsec as a positional/value arg and never prints or logs secrets.
"""
import argparse
import json
import os
import queue
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse

VERSION = "0.3.0"
CHARSET = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"
DEFAULT_RELAYS = ["wss://relay.primal.net", "wss://relay.snort.social"]
MAX_ALLOWLIST = 20
MAX_SEEN_IDS = 10000
MAX_THREAD_CONTEXT = 10
LOOKBACK_SECONDS = 3 * 24 * 3600
# Senders may date a gift wrap up to two days back (NIP-59)
DM_LOOKBACK_SECONDS = LOOKBACK_SECONDS + 2 * 24 * 3600
# nak keeps streaming without a relay that was down or restarted, so watch reconnects regularly
RECONNECT_SECONDS = 600
SEEN_TTL_SECONDS = 7 * 24 * 3600
DEBUG = False


def _debug(msg):
    if DEBUG:
        print(f"[debug] {msg}", file=sys.stderr)


def _redact(text):
    """nak puts the full bunker:// URI, secret included, in its connection errors."""
    return re.sub(r"bunker://\S+", "bunker://<redacted>", text)


def _debug_lines(pipe):
    for line in pipe:
        _debug(_redact(line.rstrip()))


def _err(msg, code=1):
    print(f"[nostrctl: {msg}]", file=sys.stderr)
    sys.exit(code)


# ---------- bech32 (npub <-> hex, stdlib BIP-173) ----------


def _polymod(values):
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


def _convertbits(data, frombits, tobits, pad=True):
    acc = 0
    bits = 0
    ret = []
    maxv = (1 << tobits) - 1
    max_acc = (1 << (frombits + tobits - 1)) - 1
    for value in data:
        if value < 0 or (value >> frombits):
            raise ValueError("invalid bech32 value")
        acc = ((acc << frombits) | value) & max_acc
        bits += frombits
        while bits >= tobits:
            bits -= tobits
            ret.append((acc >> bits) & maxv)
    if pad:
        if bits > 0:
            ret.append((acc << (tobits - bits)) & maxv)
    elif bits >= frombits or ((acc << (tobits - bits)) & maxv):
        raise ValueError("invalid bech32 padding")
    return ret


def npub_to_hex(addr):
    addr = addr.strip()
    if len(addr) == 64:
        try:
            bytes.fromhex(addr)
            return addr.lower()
        except ValueError:
            pass
    low = addr.lower()
    if low != addr and addr.upper() != addr:
        raise ValueError("mixed-case bech32 string")
    pos = low.rfind("1")
    if pos < 1 or pos + 7 > len(low):
        raise ValueError("invalid bech32 format")
    hrp = low[:pos]
    if hrp != "npub":
        raise ValueError(f"expected hrp 'npub', got {hrp!r}")
    try:
        data = [CHARSET.index(c) for c in low[pos + 1 :]]
    except ValueError as e:
        raise ValueError("invalid bech32 character") from e
    if _polymod(_hrp_expand(hrp) + data) != 1:
        raise ValueError("invalid bech32 checksum")
    raw = bytes(_convertbits(data[:-6], 5, 8, pad=False))
    if len(raw) != 32:
        raise ValueError(f"expected 32 bytes, got {len(raw)}")
    return raw.hex()


def hex_to_npub(hex_str):
    hex_str = hex_str.strip().lower()
    if len(hex_str) != 64:
        raise ValueError("hex pubkey must be 64 hex chars")
    raw = bytes.fromhex(hex_str)
    data = _convertbits(raw, 8, 5, pad=True)
    poly = _polymod(_hrp_expand("npub") + data + [0] * 6) ^ 1
    checksum = [(poly >> 5 * (5 - i)) & 31 for i in range(6)]
    return "npub1" + "".join(CHARSET[d] for d in data + checksum)


# ---------- nak & key custody helpers ----------


def find_nak():
    found = shutil.which("nak")
    if found:
        return found
    local_bin = os.path.join(os.path.expanduser("~"), ".local", "bin", "nak")
    if os.path.isfile(local_bin) and os.access(local_bin, os.X_OK):
        return local_bin
    _err("nak binary not found on PATH (install nak first)", code=1)


def _identity_dir():
    root = os.environ.get("XDG_CONFIG_HOME") or os.path.join(
        os.path.expanduser("~"), ".config"
    )
    return os.path.join(root, "nostr-agent")


def _state_dir():
    root = os.environ.get("XDG_STATE_HOME") or os.path.join(
        os.path.expanduser("~"), ".local", "state"
    )
    return os.path.join(root, "nostr-agent")


def _watch_seen_path():
    return os.path.join(_state_dir(), "watch-seen.json")


def _identity_meta_path():
    return os.path.join(_identity_dir(), "identity.json")


def _default_key_path():
    return os.path.join(_identity_dir(), "agent.nsec")


def _default_bunker_path():
    return os.path.join(_identity_dir(), "bunker.uri")


def _write_secret_file(path, secret):
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(secret.strip() + "\n")


def _check_secret_permissions(path, label):
    if os.name != "posix":
        return
    try:
        mode = stat.S_IMODE(os.stat(path).st_mode)
    except OSError as e:
        _err(f"cannot stat {label} {path}: {e.strerror or e}", code=2)
    if mode & 0o077:
        _err(
            f"{label} {path} has insecure permissions ({oct(mode)}); run: chmod 600 {path}",
            code=2,
        )


def _read_first_line(path, label, require_0600=False):
    if require_0600:
        _check_secret_permissions(path, label)
    try:
        with open(path, encoding="utf-8") as fh:
            lines = [ln.strip() for ln in fh.read().splitlines() if ln.strip()]
    except OSError as e:
        _err(f"cannot read {label} {path}: {e.strerror or e}", code=2)
    if not lines:
        _err(f"empty {label}: {path}", code=2)
    return lines[0]


def load_saved_identity():
    meta_path = _identity_meta_path()
    try:
        with open(meta_path, encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        return None
    except PermissionError as e:
        _err(
            f"permission denied reading {meta_path} ({e.strerror or e}) — "
            "retry with home-config access outside sandbox",
            code=2,
        )
    except (OSError, json.JSONDecodeError):
        return None


def load_signing_env(nsec_file=None):
    env = os.environ.copy()
    if nsec_file:
        env["NOSTR_SECRET_KEY"] = _read_first_line(nsec_file, "--nsec-file", require_0600=True)
        return env
    if env.get("NOSTR_SECRET_KEY"):
        return env
    saved = load_saved_identity()
    if saved:
        key_path = saved.get("secret_file") or saved.get("nsec_file")
        if key_path and os.path.isfile(key_path):
            env["NOSTR_SECRET_KEY"] = _read_first_line(
                key_path, "saved identity secret", require_0600=True
            )
            return env
    _err(
        "no signing identity configured — ask the operator on first use and run "
        "`nostrctl identity init --generate|--nsec-file|--bunker-file`, "
        "or set NOSTR_SECRET_KEY / --nsec-file",
        code=2,
    )


def run_nak(args, stdin_text=None, timeout=60, env=None, exit_on_timeout=True):
    nak_bin = find_nak()
    cmd = [nak_bin] + list(args)
    _debug("RUN " + " ".join(cmd))
    try:
        res = subprocess.run(
            cmd,
            input=stdin_text,
            stdin=None if stdin_text is not None else subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
        )
        res.stderr = _redact(res.stderr)
        return res
    except subprocess.TimeoutExpired:
        if not exit_on_timeout:
            return subprocess.CompletedProcess(cmd, 124, "", f"nak timed out after {timeout}s")
        _err(f"nak timed out after {timeout}s", code=1)
    except OSError as e:
        _err(f"failed to run nak: {e}", code=1)


def _normalize_relay_url(url):
    raw = url.strip()
    parsed = urllib.parse.urlsplit(raw)
    if parsed.scheme and parsed.netloc:
        path = parsed.path.rstrip("/")
        return urllib.parse.urlunsplit(
            (parsed.scheme.lower(), parsed.netloc.lower(), path, parsed.query, "")
        )
    return raw.rstrip("/")


def parse_relays(raw_list):
    out = []
    for item in raw_list or []:
        for part in item.split(","):
            part = part.strip()
            if part:
                if not part.startswith(("ws://", "wss://")):
                    part = "wss://" + part
                out.append(part)
    return out


def parse_jsonl_events(text):
    events = []
    for line in (text or "").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and "id" in obj and "kind" in obj:
            events.append(obj)
    return events


# ---------- subcommands ----------


def _parse_pubkey_arg(val, label):
    try:
        return npub_to_hex(val)
    except ValueError as e:
        _err(f"invalid {label} {val!r}: {e}", code=2)


def _normalize_allowlist(values, exclude_hex=None):
    out = []
    seen = set()
    for raw in values or []:
        for part in str(raw).split(","):
            part = part.strip()
            if not part:
                continue
            pk = _parse_pubkey_arg(part, "allowlist pubkey")
            if pk == exclude_hex or pk in seen:
                continue
            seen.add(pk)
            out.append(pk)
    if len(out) > MAX_ALLOWLIST:
        _err(f"allowlist exceeds maximum of {MAX_ALLOWLIST} pubkeys (got {len(out)})", code=2)
    return out


def cmd_identity_show(args):
    saved = load_saved_identity()
    if not saved:
        if args.json:
            print(json.dumps({"configured": False, "config_dir": _identity_dir()}))
        else:
            print("unconfigured (ask operator on first use: generate new npub, provide key, or use bunker)")
        sys.exit(1)
    safe = {k: v for k, v in saved.items() if k != "secret"}
    safe["configured"] = True
    if args.json:
        print(json.dumps(safe, indent=1))
    else:
        parts = [
            f"mode={safe.get('mode')}",
            f"npub={safe.get('npub') or '(bunker)'}",
            f"secret_file={safe.get('secret_file')}",
        ]
        if safe.get("operator_npub"):
            parts.append(f"operator={safe['operator_npub']}")
        if safe.get("allowlist"):
            parts.append(f"allowlist={len(safe['allowlist'])}")
        print(" ".join(parts))


def cmd_identity_init(args):
    existing = load_saved_identity()
    if existing and not args.force:
        _err(
            f"identity already saved ({existing.get('mode')} {existing.get('npub') or ''}) — "
            "pass --force only if the operator explicitly asked to replace it",
            code=2,
        )
    op_hex = _parse_pubkey_arg(args.operator, "--operator") if getattr(args, "operator", None) else None
    allow_hex = _normalize_allowlist(getattr(args, "allow", None), exclude_hex=op_hex)
    meta_path = _identity_meta_path()
    if args.dry_run:
        mode = (
            "generated"
            if args.generate
            else "operator-key"
            if args.nsec_file
            else "bunker"
            if args.bunker_file
            else None
        )
        if not mode:
            _err("choose one of --generate, --nsec-file <path>, or --bunker-file <path>", code=2)
        plan = {
            "dry_run": True,
            "mode": mode,
            "meta_path": meta_path,
            "secret_file": (
                _default_key_path()
                if args.generate
                else os.path.abspath(args.nsec_file)
                if args.nsec_file
                else _default_bunker_path()
            ),
        }
        if op_hex:
            plan["operator"] = op_hex
            plan["operator_npub"] = hex_to_npub(op_hex)
        if allow_hex:
            plan["allowlist"] = allow_hex
        if args.json:
            print(json.dumps(plan, indent=1))
        else:
            print(f"[dry-run] would save {mode} identity to {meta_path}")
        return

    os.makedirs(_identity_dir(), mode=0o700, exist_ok=True)

    if args.generate:
        # identity.json can be missing or damaged while the key is still the only copy
        if os.path.exists(_default_key_path()) and not args.force:
            _err(
                f"key file already exists: {_default_key_path()} — reuse it with --nsec-file, or "
                "pass --force only if the operator explicitly asked to replace it",
                code=2,
            )
        gen = run_nak(["key", "generate"], timeout=15)
        if gen.returncode != 0 or not gen.stdout.strip():
            _err(gen.stderr.strip() or "nak key generate failed", code=1)
        sec_hex = gen.stdout.strip().splitlines()[0].strip()
        pub = run_nak(["key", "public"], stdin_text=sec_hex + "\n", timeout=15)
        if pub.returncode != 0 or not pub.stdout.strip():
            _err(pub.stderr.strip() or "nak key public failed", code=1)
        pub_hex = pub.stdout.strip().splitlines()[0].strip()
        npub = hex_to_npub(pub_hex)
        key_path = _default_key_path()
        _write_secret_file(key_path, sec_hex)
        meta = {"mode": "generated", "npub": npub, "pubkey": pub_hex, "secret_file": key_path}
    elif args.nsec_file:
        sec = _read_first_line(args.nsec_file, "--nsec-file", require_0600=True)
        pub = run_nak(["key", "public"], stdin_text=sec + "\n", timeout=15)
        if pub.returncode != 0 or not pub.stdout.strip():
            _err(pub.stderr.strip() or "invalid key in --nsec-file", code=2)
        pub_hex = pub.stdout.strip().splitlines()[0].strip()
        npub = hex_to_npub(pub_hex)
        meta = {
            "mode": "operator-key",
            "npub": npub,
            "pubkey": pub_hex,
            "secret_file": os.path.abspath(args.nsec_file),
        }
    elif args.bunker_file:
        uri = _read_first_line(args.bunker_file, "--bunker-file", require_0600=True)
        if not uri.startswith("bunker://"):
            _err("--bunker-file must contain a bunker:// URI", code=2)
        dest = _default_bunker_path()
        _write_secret_file(dest, uri)
        meta = {"mode": "bunker", "npub": args.npub or "", "secret_file": dest}
    else:
        _err("choose one of --generate, --nsec-file <path>, or --bunker-file <path>", code=2)

    if op_hex:
        meta["operator"] = op_hex
        meta["operator_npub"] = hex_to_npub(op_hex)
    if allow_hex:
        meta["allowlist"] = allow_hex

    _write_secret_file(meta_path, json.dumps(meta, indent=2))
    if args.json:
        print(json.dumps(meta, indent=1))
    else:
        print(f"saved {meta['mode']} identity: {meta.get('npub') or '(bunker)'}")


def _require_saved_identity():
    saved = load_saved_identity()
    if not saved:
        _err("no saved identity — run `nostrctl identity init ...` first", code=2)
    return saved


def cmd_identity_set_operator(args):
    saved = _require_saved_identity()
    op_hex = _parse_pubkey_arg(args.pubkey, "operator pubkey")
    op_npub = hex_to_npub(op_hex)
    allow = [pk for pk in saved.get("allowlist", []) if pk != op_hex]
    updated = dict(saved)
    updated["operator"] = op_hex
    updated["operator_npub"] = op_npub
    if allow:
        updated["allowlist"] = allow
    elif "allowlist" in updated:
        updated["allowlist"] = []
    if args.dry_run:
        plan = {"dry_run": True, "operator": op_hex, "operator_npub": op_npub, "meta_path": _identity_meta_path()}
        print(json.dumps(plan, indent=1) if args.json else f"[dry-run] would set operator={op_npub}")
        return
    _write_secret_file(_identity_meta_path(), json.dumps(updated, indent=2))
    if args.json:
        print(json.dumps({"operator": op_hex, "operator_npub": op_npub}, indent=1))
    else:
        print(f"saved operator: {op_npub}")


def cmd_identity_allow(args):
    saved = _require_saved_identity()
    op_hex = saved.get("operator")
    allow = list(saved.get("allowlist", []))
    action = args.allow_cmd
    if action == "list":
        entries = [{"pubkey": pk, "npub": hex_to_npub(pk)} for pk in allow]
        if args.json:
            print(json.dumps({"operator": op_hex, "allowlist": entries, "max": MAX_ALLOWLIST}, indent=1))
        else:
            if not entries:
                print("(allowlist empty)")
            for e in entries:
                print(f"{e['npub']} ({e['pubkey']})")
        return
    pk = _parse_pubkey_arg(args.pubkey, "allowlist pubkey")
    if action == "add":
        if pk == op_hex:
            _err("pubkey is already the primary operator", code=2)
        if pk not in allow:
            if len(allow) >= MAX_ALLOWLIST:
                _err(f"allowlist already at maximum of {MAX_ALLOWLIST} pubkeys", code=2)
            allow.append(pk)
    elif action == "remove":
        if pk not in allow:
            _err(f"pubkey not in allowlist: {hex_to_npub(pk)}", code=2)
        allow = [x for x in allow if x != pk]
    updated = dict(saved)
    updated["allowlist"] = allow
    _write_secret_file(_identity_meta_path(), json.dumps(updated, indent=2))
    if args.json:
        print(json.dumps({"action": action, "pubkey": pk, "npub": hex_to_npub(pk), "count": len(allow)}, indent=1))
    else:
        print(f"{action}: {hex_to_npub(pk)} ({len(allow)}/{MAX_ALLOWLIST})")


# ---------- watch (hybrid stream / --once poller) ----------


def load_seen_ids(path, now=None):
    now = int(time.time()) if now is None else int(now)
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, encoding="utf-8") as fh:
            raw = json.load(fh)
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(raw, dict):
        return {}
    cutoff = now - SEEN_TTL_SECONDS
    return {
        str(k): int(v)
        for k, v in raw.items()
        if isinstance(v, (int, float)) and int(v) >= cutoff
    }


def save_seen_ids(path, seen, now=None, max_entries=MAX_SEEN_IDS):
    now = int(time.time()) if now is None else int(now)
    # Keep what another watch saved; shortcut: no lock, add one if two runs must save at the same instant
    for k, v in load_seen_ids(path, now).items():
        seen.setdefault(k, v)
    cutoff = now - SEEN_TTL_SECONDS
    for k in [k for k, v in seen.items() if int(v) < cutoff]:
        del seen[k]
    if max_entries and len(seen) > max_entries:
        excess = len(seen) - max_entries
        for k, _ in sorted(seen.items(), key=lambda kv: int(kv[1]))[:excess]:
            del seen[k]
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, mode=0o700, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".watch-seen-", dir=parent)
    try:
        os.chmod(tmp_path, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(seen, fh, separators=(",", ":"))
        os.replace(tmp_path, path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _check_rate_limit(buckets, sender_hex, limit, now, window=60):
    if limit <= 0:
        return True
    cutoff = now - window
    recent = [ts for ts in buckets.get(sender_hex, []) if ts >= cutoff]
    if len(recent) >= limit:
        buckets[sender_hex] = recent
        return False
    recent.append(now)
    buckets[sender_hex] = recent
    return True


def classify_sender(pubkey_hex, operator_hex, allowlist_hex, agent_hex=None):
    if not pubkey_hex:
        return None
    pk = pubkey_hex.lower()
    if agent_hex and pk == agent_hex.lower():
        return None
    if operator_hex and pk == operator_hex.lower():
        return "operator"
    if pk in {a.lower() for a in (allowlist_hex or [])}:
        return "allowlist"
    return None


def extract_thread_e_tags(tags):
    root_id = None
    ancestor_ids = []
    seen = set()
    for tag in tags or []:
        if not isinstance(tag, list) or len(tag) < 2 or tag[0] != "e":
            continue
        ev_id = str(tag[1]).strip().lower()
        if len(ev_id) != 64:
            continue
        try:
            bytes.fromhex(ev_id)
        except ValueError:
            continue
        marker = str(tag[3]).strip().lower() if len(tag) >= 4 else ""
        if marker == "root" and not root_id:
            root_id = ev_id
        if ev_id not in seen and len(ancestor_ids) < MAX_THREAD_CONTEXT:
            seen.add(ev_id)
            ancestor_ids.append(ev_id)
    if not root_id and ancestor_ids:
        root_id = ancestor_ids[0]
    return root_id, ancestor_ids


def fetch_note_thread(ancestor_ids, relays, timeout=15):
    if not ancestor_ids:
        return []
    cmd = ["req"]
    for ev_id in ancestor_ids[:MAX_THREAD_CONTEXT]:
        cmd += ["-i", ev_id]
    cmd += list(relays)
    res = run_nak(cmd, timeout=timeout, exit_on_timeout=False)
    if res.returncode != 0 or not res.stdout.strip():
        return []
    by_id = {}
    for ev in parse_jsonl_events(res.stdout):
        by_id[ev["id"]] = ev
    ordered = sorted(by_id.values(), key=lambda e: int(e.get("created_at", 0)))[-MAX_THREAD_CONTEXT:]
    out = []
    for ev in ordered:
        pk = ev.get("pubkey", "").lower()
        try:
            npub = hex_to_npub(pk) if len(pk) == 64 else pk
        except ValueError:
            npub = pk
        out.append({
            "id": ev["id"],
            "pubkey": pk,
            "npub": npub,
            "created_at": int(ev.get("created_at", 0)),
            "content": ev.get("content", ""),
        })
    return out


def normalize_watch_event(
    ev, event_type, trust, outer_id=None, reply_relays=None, thread_context=None, root_id=None
):
    pubkey = ev["pubkey"].lower()
    hint = {
        "mode": "nip17" if event_type == "dm" else "note",
        "to": pubkey,
        "reply_to": None if event_type == "dm" else ev["id"],
        "relays": list(reply_relays or []),
    }
    if event_type == "note" and root_id:
        hint["root_id"] = root_id
    return {
        "type": event_type,
        "id": outer_id or ev["id"],
        "rumor_id": ev["id"] if event_type == "dm" else None,
        "pubkey": pubkey,
        "npub": hex_to_npub(pubkey),
        "trust": trust,
        "created_at": int(ev.get("created_at", 0)),
        "kind": ev.get("kind"),
        "content": ev.get("content", ""),
        "tags": ev.get("tags", []),
        "thread_context": list(thread_context or []),
        "reply_hint": hint,
    }


def unwrap_gift_wrap(wrap_ev, env, timeout=20):
    res = run_nak(
        ["gift", "unwrap"],
        stdin_text=json.dumps(wrap_ev, separators=(",", ":")) + "\n",
        timeout=timeout,
        env=env,
        exit_on_timeout=False,
    )
    # A remote signer can refuse a good wrap, so its failures never prove the wrap is bad
    remote = env.get("NOSTR_SECRET_KEY", "").startswith("bunker://")
    if res.returncode == 124 or (remote and res.returncode != 0):
        raise ConnectionError(res.stderr.strip())
    if res.returncode != 0 or not res.stdout.strip():
        _debug(f"gift unwrap failed for {wrap_ev.get('id', '?')}: {res.stderr.strip()}")
        return None
    events = parse_jsonl_events(res.stdout)
    return events[0] if events else None


def resolve_dm_relays(pubkey_hex, fallback_relays, env, timeout=20):
    res = run_nak(
        ["req", "--auth", "-k", "10050", "-a", pubkey_hex, "-l", "1"] + list(fallback_relays),
        timeout=timeout,
        env=env,
        exit_on_timeout=False,
    )
    # No answer is not the same as no list: the fallback relays would be the wrong inbox
    if res.returncode != 0:
        raise ConnectionError(f"DM relay lookup failed: {res.stderr.strip()}")
    relays = []
    events = parse_jsonl_events(res.stdout)
    if events:
        latest = max(events, key=lambda e: e.get("created_at", 0))
        for tag in latest.get("tags", []):
            if isinstance(tag, list) and len(tag) >= 2 and tag[0] == "relay":
                try:
                    url = _normalize_relay_url(str(tag[1]))
                except ValueError:
                    continue
                if url.startswith(("ws://", "wss://")) and url not in relays:
                    relays.append(url)
    return relays or list(fallback_relays)


def dispatch_event(payload, on_event_cmd, timeout=120):
    encoded = json.dumps(payload, ensure_ascii=False) + "\n"
    if not on_event_cmd:
        sys.stdout.write(encoded)
        sys.stdout.flush()
        return True
    argv = shlex.split(on_event_cmd)
    if not argv:
        _err("--on-event command cannot be empty", code=2)
    child_env = os.environ.copy()
    child_env["NOSTR_EVENT_TYPE"] = str(payload["type"])
    child_env["NOSTR_EVENT_ID"] = str(payload["id"])
    child_env["NOSTR_EVENT_PUBKEY"] = str(payload["pubkey"])
    child_env["NOSTR_EVENT_TRUST"] = str(payload["trust"])
    child_env["NOSTR_EVENT_KIND"] = str(payload["kind"])
    try:
        proc = subprocess.run(
            argv,
            input=encoded,
            text=True,
            env=child_env,
            timeout=timeout,
        )
        if proc.returncode != 0:
            print(
                f"[nostrctl: --on-event exited {proc.returncode} for {payload['id']}]",
                file=sys.stderr,
            )
            return False
        return True
    except subprocess.TimeoutExpired:
        print(
            f"[nostrctl: --on-event timed out after {timeout}s for {payload['id']}]",
            file=sys.stderr,
        )
        return False
    except OSError as e:
        print(f"[nostrctl: --on-event failed to start: {e}]", file=sys.stderr)
        return False


def _resolve_agent_pubkey(saved, env):
    # The loaded key wins over identity.json: another identity's DMs would fail to open and be dropped
    key = (env or {}).get("NOSTR_SECRET_KEY", "")
    if key and not key.startswith("bunker://"):
        pub = run_nak(["key", "public"], stdin_text=key + "\n", timeout=15)
        lines = pub.stdout.split()
        return lines[0].lower() if pub.returncode == 0 and lines else None
    if saved and saved.get("pubkey"):
        return saved["pubkey"].lower()
    if saved and saved.get("npub"):
        try:
            return npub_to_hex(saved["npub"])
        except ValueError:
            pass
    return None


def _build_notes_nak_args(senders, agent_hex, all_notes, since_ts, relays, stream):
    cmd = ["req"]
    if stream:
        cmd.append("--stream")
    cmd += ["-k", "1"]
    for pk in senders:
        cmd += ["-a", pk]
    if not all_notes and agent_hex:
        cmd += ["-p", agent_hex]
    if since_ts is not None:
        cmd += ["-s", str(int(since_ts))]
    cmd += list(relays)
    return cmd


def _build_dms_nak_args(agent_hex, since_ts, relays, stream):
    # Inbox relays may serve DMs only to their recipient (NIP-17), so run this with the signing env
    cmd = ["req", "--auth"]
    if stream:
        cmd.append("--stream")
    cmd += ["-k", "1059", "-p", agent_hex, "-s", str(int(since_ts))]
    cmd += list(relays)
    return cmd


def cmd_watch(args):
    saved = load_saved_identity()
    op_hex = (
        _parse_pubkey_arg(args.operator, "--operator")
        if args.operator
        else (saved.get("operator") if saved else None)
    )
    saved_allow = list(saved.get("allowlist", [])) if saved else []
    cli_allow = _normalize_allowlist(args.allow, exclude_hex=op_hex) if args.allow else []
    allow_hex = _normalize_allowlist(saved_allow + cli_allow, exclude_hex=op_hex)
    senders = ([op_hex] if op_hex else []) + allow_hex
    if not senders:
        _err(
            "no operator or allowlist configured — pass --operator <npub> or run "
            "`nostrctl identity set-operator <npub>`",
            code=2,
        )

    kinds = {k.strip().lower() for k in (args.kinds or "notes,dms").split(",") if k.strip()}
    if not kinds or not kinds.issubset({"notes", "dms"}):
        _err("--kinds must be a comma-separated subset of: notes,dms", code=2)

    sign_env = None
    if not args.dry_run:
        if "dms" in kinds:
            sign_env = load_signing_env(args.nsec_file)
        elif args.nsec_file or os.environ.get("NOSTR_SECRET_KEY"):
            sign_env = load_signing_env(args.nsec_file)

    # A bunker's pubkey is only known from identity.json, so another bunker would watch the wrong inbox
    key = (sign_env or {}).get("NOSTR_SECRET_KEY", "")
    saved_file = (saved or {}).get("secret_file")
    if key.startswith("bunker://") and saved_file and key != _read_first_line(saved_file, "saved identity secret"):
        _err(
            "this remote signer is not the saved identity's; give it its own XDG_CONFIG_HOME and run "
            "`nostrctl identity init --bunker-file <0600-path> --npub <npub>` there",
            code=2,
        )
    agent_hex = _resolve_agent_pubkey(saved, sign_env)
    if "dms" in kinds and not agent_hex:
        _err("cannot determine agent pubkey for DM watching; run `nostrctl identity init`", code=2)
    if "notes" in kinds and not args.all_notes and not agent_hex:
        _err(
            "cannot determine agent pubkey for mentions-only note watching; "
            "run `nostrctl identity init` or pass --all-notes",
            code=2,
        )

    notes_relays = parse_relays(args.relay) or list(DEFAULT_RELAYS)
    dm_relays = parse_relays(args.dm_relay) or list(notes_relays)
    if "dms" in kinds and not args.dm_relay and not args.dry_run:
        try:
            dm_relays = resolve_dm_relays(agent_hex, notes_relays, sign_env)
        except ConnectionError as e:
            _err(f"{e}; start watch again once the relays answer, or pass --dm-relay")
    seen_path = args.state_file or _watch_seen_path()
    now_ts = int(time.time())
    stream = not args.once

    if args.dry_run:
        plan = {
            "dry_run": True,
            "mode": "stream" if stream else "once",
            "kinds": sorted(kinds),
            "mentions_only": not args.all_notes,
            "agent_pubkey": agent_hex,
            "operator": op_hex,
            "allowlist": allow_hex,
            "notes_relays": notes_relays if "notes" in kinds else [],
            "dm_relays": dm_relays if "dms" in kinds else [],
            "state_file": seen_path,
            "on_event": args.on_event,
            "ack_on_success": bool(args.ack_on_success),
            "backfill": bool(args.backfill),
            "rate_limit": args.rate_limit,
        }
        print(json.dumps(plan, indent=1))
        return

    first_run = not os.path.isfile(seen_path)
    seen = load_seen_ids(seen_path, now=now_ts)
    nak_bin = find_nak()

    # Cold-start: seed existing DM wraps without triggering callbacks unless --backfill
    if first_run and not args.backfill and "dms" in kinds:
        seed_args = _build_dms_nak_args(agent_hex, now_ts - DM_LOOKBACK_SECONDS, dm_relays, stream=False)
        res = run_nak(seed_args, timeout=30, env=sign_env, exit_on_timeout=False)
        if res.returncode != 0:
            _err("could not read the waiting DMs to skip them; start watch again once the relays answer")
        for ev in parse_jsonl_events(res.stdout):
            seen[ev["id"]] = now_ts
        save_seen_ids(seen_path, seen)

    ev_queue = queue.Queue()
    stop_event = threading.Event()
    procs_lock = threading.Lock()
    active_procs = []

    def _terminate_procs():
        with procs_lock:
            for p in list(active_procs):
                try:
                    p.terminate()
                except OSError:
                    pass

    def _on_signal(_signum, _frame):
        stop_event.set()
        _terminate_procs()

    prev_int = signal.signal(signal.SIGINT, _on_signal)
    prev_term = signal.signal(signal.SIGTERM, _on_signal)

    def _reader(source_type, build_args_fn):
        backoff = 2
        while not stop_event.is_set():
            cmd = [nak_bin] + build_args_fn()
            _debug("WATCH " + " ".join(cmd))
            try:
                proc = subprocess.Popen(
                    cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE if DEBUG else subprocess.DEVNULL,
                    text=True,
                    bufsize=1,
                    env=sign_env,
                )
            except OSError as e:
                print(f"[nostrctl: watch {source_type} failed to spawn nak: {e}]", file=sys.stderr)
                if not stream:
                    break
                stop_event.wait(backoff)
                backoff = min(backoff * 2, 60)
                continue

            with procs_lock:
                active_procs.append(proc)
            log_thread = threading.Thread(target=_debug_lines, args=(proc.stderr or [],), daemon=True)
            log_thread.start()
            reconnect = threading.Timer(RECONNECT_SECONDS, proc.terminate)
            reconnect.daemon = True
            if stream:
                reconnect.start()
            try:
                assert proc.stdout is not None
                for raw_line in proc.stdout:
                    if stop_event.is_set():
                        break
                    line = raw_line.strip()
                    if not line.startswith("{"):
                        continue
                    try:
                        ev = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(ev, dict) and "id" in ev and "kind" in ev:
                        backoff = 2
                        ev_queue.put((source_type, ev))
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
            finally:
                reconnect.cancel()
                log_thread.join(timeout=5)
                with procs_lock:
                    if proc in active_procs:
                        active_procs.remove(proc)

            if not stream or stop_event.is_set():
                break
            _debug(f"watch {source_type} exited rc={proc.returncode}; reconnecting in {backoff}s")
            stop_event.wait(backoff)
            backoff = min(backoff * 2, 60)

        ev_queue.put(("__done__", source_type))

    threads = []
    notes_since = (now_ts - LOOKBACK_SECONDS) if args.backfill else now_ts
    dm_relay_cache = {}
    dm_history = {}
    rate_buckets = {}
    if "notes" in kinds:
        t = threading.Thread(
            target=_reader,
            args=(
                "note",
                lambda: _build_notes_nak_args(
                    senders,
                    agent_hex,
                    args.all_notes,
                    max(notes_since, int(time.time()) - LOOKBACK_SECONDS),
                    notes_relays,
                    stream,
                ),
            ),
            daemon=True,
        )
        threads.append(t)
    if "dms" in kinds:
        t = threading.Thread(
            target=_reader,
            args=(
                "dm",
                lambda: _build_dms_nak_args(
                    agent_hex, int(time.time()) - DM_LOOKBACK_SECONDS, dm_relays, stream
                ),
            ),
            daemon=True,
        )
        threads.append(t)

    for t in threads:
        t.start()

    remaining_readers = len(threads)
    try:
        while remaining_readers > 0 and not stop_event.is_set():
            try:
                item = ev_queue.get(timeout=0.5)
            except queue.Empty:
                continue
            source_type, ev = item
            if source_type == "__done__":
                remaining_readers -= 1
                continue

            outer_id = ev["id"]
            if outer_id in seen:
                continue

            now_ev = int(time.time())
            if source_type == "dm":
                try:
                    rumor = unwrap_gift_wrap(ev, sign_env)
                except ConnectionError as e:
                    print(
                        f"[nostrctl: signer failed on {outer_id}: {e}; left unseen, retry with --backfill]",
                        file=sys.stderr,
                    )
                    continue
                if not rumor:
                    seen[outer_id] = now_ev
                    save_seen_ids(seen_path, seen)
                    continue
                trust = classify_sender(rumor.get("pubkey"), op_hex, allow_hex, agent_hex=agent_hex)
                if not trust:
                    seen[outer_id] = now_ev
                    save_seen_ids(seen_path, seen)
                    continue
                cached = dm_relay_cache.get(rumor["pubkey"])
                if cached and (now_ev - cached[1]) < 3600:
                    reply_relays = cached[0]
                else:
                    try:
                        lookup_relays = list(dict.fromkeys(notes_relays + dm_relays))
                        reply_relays = resolve_dm_relays(rumor["pubkey"], lookup_relays, sign_env)
                        dm_relay_cache[rumor["pubkey"]] = (reply_relays, now_ev)
                    except ConnectionError as e:
                        _debug(e)
                        reply_relays = dm_relays
                # A retried DM is already in the history
                peer_hist = [h for h in dm_history.get(rumor["pubkey"], []) if h["id"] != rumor["id"]]
                payload = normalize_watch_event(
                    rumor,
                    "dm",
                    trust,
                    outer_id=outer_id,
                    reply_relays=reply_relays,
                    thread_context=peer_hist,
                )
                hist_entry = {
                    "id": rumor["id"],
                    "pubkey": payload["pubkey"],
                    "npub": payload["npub"],
                    "created_at": payload["created_at"],
                    "content": payload["content"],
                }
                peer_hist = sorted(peer_hist + [hist_entry], key=lambda h: h["created_at"])
                dm_history[rumor["pubkey"]] = peer_hist[-MAX_THREAD_CONTEXT:]
            else:
                trust = classify_sender(ev.get("pubkey"), op_hex, allow_hex, agent_hex=agent_hex)
                if not trust:
                    continue
                root_id, ancestor_ids = extract_thread_e_tags(ev.get("tags", []))
                thread_ctx = fetch_note_thread(ancestor_ids, notes_relays)
                payload = normalize_watch_event(
                    ev,
                    "note",
                    trust,
                    reply_relays=notes_relays,
                    thread_context=thread_ctx,
                    root_id=root_id,
                )

            if args.nsec_file:
                payload["reply_hint"]["nsec_file"] = os.path.abspath(args.nsec_file)

            if not _check_rate_limit(rate_buckets, payload["pubkey"], args.rate_limit, now_ev):
                if not args.ack_on_success:
                    seen[outer_id] = now_ev
                    save_seen_ids(seen_path, seen, now=now_ev)
                print(
                    f"[nostrctl: rate-limited {payload['trust']} {payload['npub']} "
                    f"({args.rate_limit}/min); skipped {outer_id}]",
                    file=sys.stderr,
                )
                continue

            if not args.ack_on_success:
                seen[outer_id] = now_ev
                save_seen_ids(seen_path, seen, now=now_ev)

            ok = dispatch_event(payload, args.on_event, timeout=args.timeout)
            if args.ack_on_success and ok:
                seen[outer_id] = now_ev
                save_seen_ids(seen_path, seen, now=now_ev)
    finally:
        stop_event.set()
        _terminate_procs()
        signal.signal(signal.SIGINT, prev_int)
        signal.signal(signal.SIGTERM, prev_term)


def cmd_reply(args):
    to_hex = _parse_pubkey_arg(args.to, "--to")
    message = sys.stdin.read() if args.message == "-" else args.message
    if not message or not message.strip():
        _err("reply message cannot be empty", code=2)

    saved = load_saved_identity() if not args.dry_run else None
    sign_env = None if args.dry_run else load_signing_env(args.nsec_file)
    agent_hex = _resolve_agent_pubkey(saved, sign_env) if not args.dry_run else None

    relays = parse_relays(args.relay)
    if not relays:
        if args.mode == "nip17" and not args.dry_run:
            try:
                relays = resolve_dm_relays(to_hex, DEFAULT_RELAYS, sign_env)
            except ConnectionError as e:
                _err(f"{e}; nothing was sent, try again or pass --relay")
        else:
            relays = list(DEFAULT_RELAYS)

    if args.mode == "note" and not args.reply_to:
        _err("--reply-to <event-id> is required for --mode note", code=2)
    if args.mode == "note":
        for ev_id in filter(None, (args.reply_to, args.root)):
            if not re.fullmatch(r"[0-9a-fA-F]{64}", ev_id):
                _err(f"event id must be 64 hex characters, got {ev_id!r}; convert it with `nak decode`", code=2)

    if args.dry_run:
        plan = {
            "dry_run": True,
            "mode": args.mode,
            "to": to_hex,
            "to_npub": hex_to_npub(to_hex),
            "reply_to": args.reply_to,
            "root": args.root,
            "relays": relays,
            "message_len": len(message),
        }
        print(json.dumps(plan, indent=1) if args.json else f"[dry-run] would send {args.mode} reply to {hex_to_npub(to_hex)} via {', '.join(relays)}")
        return

    if args.mode == "nip17":
        if not agent_hex:
            _err("cannot determine agent pubkey for NIP-17 reply", code=2)
        rumor = {
            "kind": 14,
            "pubkey": agent_hex,
            "created_at": int(time.time()),
            "tags": [["p", to_hex]],
            "content": message,
        }
        wrap = run_nak(
            ["gift", "wrap", "-p", to_hex],
            stdin_text=json.dumps(rumor, ensure_ascii=False) + "\n",
            timeout=args.timeout,
            env=sign_env,
        )
        if wrap.returncode != 0 or not wrap.stdout.strip():
            _err(wrap.stderr.strip() or "nak gift wrap failed", code=1)
        wrapped_events = parse_jsonl_events(wrap.stdout)
        if not wrapped_events or wrapped_events[0].get("kind") != 1059:
            _err("nak gift wrap did not produce a kind-1059 event", code=1)
        wrapped_ev = wrapped_events[0]
        pub = run_nak(
            ["event", "--auth"] + relays,
            stdin_text=json.dumps(wrapped_ev, separators=(",", ":"), ensure_ascii=False) + "\n",
            timeout=args.timeout,
            env=sign_env,
        )
        if pub.returncode != 0:
            _err(pub.stderr.strip() or "failed to publish NIP-17 gift wrap", code=1)
        result = {"mode": "nip17", "id": wrapped_ev["id"], "to": to_hex, "relays": relays}
    else:
        reply_to = args.reply_to.lower()
        if args.root and args.root.lower() != reply_to:
            tags = [["e", args.root.lower(), "", "root"], ["e", reply_to, "", "reply"]]
        else:
            tags = [["e", reply_to, "", "root"]]
        # On stdin, because `nak event -c` publishes the named file when the text starts with "@"
        note = {"kind": 1, "created_at": int(time.time()), "tags": tags + [["p", to_hex]], "content": message}
        pub = run_nak(
            ["event", "--auth"] + relays,
            stdin_text=json.dumps(note, ensure_ascii=False) + "\n",
            timeout=args.timeout,
            env=sign_env,
        )
        if pub.returncode != 0:
            _err(pub.stderr.strip() or "failed to publish kind-1 reply", code=1)
        published = parse_jsonl_events(pub.stdout)
        ev_id = published[0]["id"] if published else ""
        result = {
            "mode": "note",
            "id": ev_id,
            "to": to_hex,
            "reply_to": args.reply_to,
            "root": args.root,
            "relays": relays,
        }

    if args.json:
        print(json.dumps(result, indent=1))
    else:
        print(f"sent {result['mode']} reply id={result['id']} relays={','.join(relays)}")


# ---------- CLI wiring ----------


ROOT_EXAMPLES = """Examples:
  nostrctl identity show --json
  nostrctl watch --dry-run
  nostrctl reply --mode nip17 --to npub1... --message 'hi' --dry-run

Environment:
  NOSTR_SECRET_KEY   Signing key (nsec/hex/bunker://) when --nsec-file is not passed
  XDG_CONFIG_HOME    Base config dir for saved identity (default: $HOME/.config)
"""

IDENTITY_EXAMPLES = """Examples:
  nostrctl identity show --json
  nostrctl identity init --generate --operator npub1... --dry-run
  nostrctl identity set-operator npub1...
  nostrctl identity allow add npub1...
"""

IDENTITY_SHOW_EXAMPLES = """Examples:
  nostrctl identity show
  nostrctl identity show --json
"""

IDENTITY_INIT_EXAMPLES = """Examples:
  nostrctl identity init --generate --operator npub1... --dry-run
  nostrctl identity init --generate --operator npub1... --allow npub1...
  nostrctl identity init --nsec-file /path/to/0600.nsec
  nostrctl identity init --bunker-file /path/to/0600.bunker --npub npub1...
"""

WATCH_EXAMPLES = """Examples:
  nostrctl watch --dry-run
  nostrctl watch --once --backfill --rate-limit 0
  nostrctl watch --on-event 'python3 skills/nostr/scripts/on_event_conversation.py'
  nostrctl watch --all-notes --kinds notes,dms --relay wss://relay.primal.net
"""

def _add_debug_flag(parser):
    parser.add_argument("--debug", action="store_true", default=argparse.SUPPRESS)


def main(argv=None):
    global DEBUG
    ap = argparse.ArgumentParser(
        prog="nostrctl",
        description=__doc__.split("\n")[0],
        epilog=ROOT_EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("-V", "--version", action="version", version=f"%(prog)s {VERSION}")
    ap.add_argument("--debug", action="store_true", help="log commands to stderr")
    sub = ap.add_subparsers(dest="cmd", required=True)

    id_p = sub.add_parser(
        "identity",
        help="inspect or initialize persistent agent identity",
        epilog=IDENTITY_EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    _add_debug_flag(id_p)
    id_sub = id_p.add_subparsers(dest="id_cmd", required=True)

    p = id_sub.add_parser(
        "show",
        help="show saved agent identity (public info only)",
        epilog=IDENTITY_SHOW_EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--json", action="store_true")
    _add_debug_flag(p)
    p.set_defaults(func=cmd_identity_show)

    p = id_sub.add_parser(
        "init",
        help="save agent identity after asking operator on first use",
        epilog=IDENTITY_INIT_EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--generate", action="store_true", help="generate and save a new static keypair")
    mode.add_argument("--nsec-file", help="point to an operator-provided 0600 key file")
    mode.add_argument("--bunker-file", help="copy a 0600 file containing a bunker:// URI")
    p.add_argument("--npub", help="optional public npub to record alongside --bunker-file")
    p.add_argument("--operator", help="operator npub or hex pubkey allowed to trigger the agent")
    p.add_argument(
        "--allow",
        action="append",
        help=f"additional allowed npub or hex pubkey (repeatable, max {MAX_ALLOWLIST})",
    )
    p.add_argument("--force", action="store_true", help="overwrite an existing saved identity")
    p.add_argument("--dry-run", action="store_true", help="preview identity setup without writing files")
    p.add_argument("--json", action="store_true")
    _add_debug_flag(p)
    p.set_defaults(func=cmd_identity_init)

    p = id_sub.add_parser(
        "set-operator",
        help="set or update the primary operator npub/hex in identity.json",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("pubkey", help="operator npub or 64-char hex pubkey")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--json", action="store_true")
    _add_debug_flag(p)
    p.set_defaults(func=cmd_identity_set_operator)

    allow_p = id_sub.add_parser(
        "allow",
        help=f"manage limited allowlist of additional pubkeys (max {MAX_ALLOWLIST})",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    _add_debug_flag(allow_p)
    allow_sub = allow_p.add_subparsers(dest="allow_cmd", required=True)

    p = allow_sub.add_parser("list", help="list allowlisted pubkeys")
    p.add_argument("--json", action="store_true")
    _add_debug_flag(p)
    p.set_defaults(func=cmd_identity_allow)

    p = allow_sub.add_parser("add", help="add a pubkey to the allowlist")
    p.add_argument("pubkey", help="npub or 64-char hex pubkey")
    p.add_argument("--json", action="store_true")
    _add_debug_flag(p)
    p.set_defaults(func=cmd_identity_allow)

    p = allow_sub.add_parser("remove", help="remove a pubkey from the allowlist")
    p.add_argument("pubkey", help="npub or 64-char hex pubkey")
    p.add_argument("--json", action="store_true")
    _add_debug_flag(p)
    p.set_defaults(func=cmd_identity_allow)

    p = sub.add_parser(
        "watch",
        help="stream (or --once poll) operator/allowlist kind-1 mentions and NIP-17 DMs",
        epilog=WATCH_EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--operator", help="override operator npub or hex pubkey")
    p.add_argument("--allow", action="append", help=f"extra allowed npub/hex (max {MAX_ALLOWLIST})")
    p.add_argument("--kinds", default="notes,dms", help="comma-separated subset of notes,dms (default: notes,dms)")
    p.add_argument(
        "--all-notes",
        action="store_true",
        help="watch all kind-1 notes from operator/allowlist (default: mentions/replies tagging the agent)",
    )
    p.add_argument("--relay", action="append", help="relay URL(s) for notes (and DM fallback)")
    p.add_argument("--dm-relay", action="append", help="override kind-10050 DM inbox relay URL(s)")
    p.add_argument("--once", action="store_true", help="one-shot poll until EOSE instead of streaming")
    p.add_argument("--backfill", action="store_true", help="process unseen events from the lookback window on first run")
    p.add_argument("--on-event", help="command to run per event (receives normalized JSON on stdin)")
    p.add_argument("--ack-on-success", action="store_true", help="mark event seen only after --on-event exits 0")
    p.add_argument("--state-file", help="override watch-seen.json path")
    p.add_argument("--nsec-file", help="path to 0600 key file for DM unwrapping")
    p.add_argument("--rate-limit", type=int, default=10, help="max callbacks per sender per minute; 0 disables (default 10)")
    p.add_argument("--timeout", type=int, default=120, help="per-callback timeout in seconds (default 120)")
    p.add_argument("--dry-run", action="store_true", help="print resolved watch plan as JSON and exit")
    _add_debug_flag(p)
    p.set_defaults(func=cmd_watch)

    p = sub.add_parser(
        "reply",
        help="send a NIP-17 DM or kind-1 note reply using the saved agent identity",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--mode", choices=["nip17", "note"], required=True, help="reply transport mode")
    p.add_argument("--to", required=True, help="recipient npub or 64-char hex pubkey")
    p.add_argument("--reply-to", help="event ID being replied to (required for --mode note)")
    p.add_argument("--root", help="optional NIP-10 root event ID for threaded kind-1 replies")
    p.add_argument("--relay", action="append", help="target relay URL(s) (repeatable or comma-separated)")
    p.add_argument("--message", "-m", required=True, help="reply text (or '-' to read from stdin)")
    p.add_argument("--nsec-file", help="path to 0600 key file for signing")
    p.add_argument("--timeout", type=int, default=45)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--json", action="store_true")
    _add_debug_flag(p)
    p.set_defaults(func=cmd_reply)

    args = ap.parse_args(argv)
    DEBUG = bool(getattr(args, "debug", False))
    args.func(args)


if __name__ == "__main__":
    main()
