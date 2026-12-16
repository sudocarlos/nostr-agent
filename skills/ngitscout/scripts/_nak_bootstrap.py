"""Bootstrap helper: resolve the `nak` binary for `ngitscout fresh`.

Resolution order:
  1. $NGITSCOUT_NAK or $GITSCOUT_NAK if set (explicit override).
  2. `nak` already on $PATH (shutil.which) or user-local bin.
  3. Cached pinned release binary in $XDG_CACHE_HOME/ngitscout/bin/ (Linux only).
  4. Download the pinned Linux nak-nodb release asset from github.com/fiatjaf/nak
     (capped at MAX_DOWNLOAD_BYTES) and verify its SHA-256 against
     scripts/nak-checksums.txt. A download whose digest does not match the pin
     is NEVER executed.
"""
import hashlib
import os
import platform
import shutil
import ssl
import sys
import urllib.request

UA = "ngitscout/1.0.0 (open-source-first lookup; stdlib-only)"
NAK_VERSION = "v0.22.3"
MAX_DOWNLOAD_BYTES = 100 * 1024 * 1024  # 100 MiB safety cap
RELEASE_URL = (
    "https://github.com/fiatjaf/nak/releases/download/"
    "{ver}/nak-nodb-{ver}-{goos}-{goarch}"
)
SSL_CONTEXT = ssl.create_default_context()


def _cache_dir():
    root = os.environ.get("XDG_CACHE_HOME") or os.path.join(
        os.path.expanduser("~"), ".cache"
    )
    return os.path.join(root, "ngitscout", "bin")


def _load_checksums(path):
    out = {}
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.split("#", 1)[0].strip()
            if not line:
                continue
            sha, name = line.split(None, 1)
            out[name.strip()] = sha.lower()
    return out


def _sha256_file(path, buf=1 << 20):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(buf), b""):
            h.update(chunk)
    return h.hexdigest()


def ensure_nak(skill_dir):
    """Return an executable nak path, or None (with a stderr note)."""
    for var in ("NGITSCOUT_NAK", "GITSCOUT_NAK"):
        env = os.environ.get(var)
        if env:
            if os.path.isfile(env) and os.access(env, os.X_OK):
                return env
            print(f"[nak: {var}={env} is not an executable file]", file=sys.stderr)

    found = shutil.which("nak")
    if found:
        return found

    local_bin = os.path.join(os.path.expanduser("~"), ".local", "bin", "nak")
    if os.path.isfile(local_bin) and os.access(local_bin, os.X_OK):
        return local_bin

    goos = platform.system().lower()
    goarch = {"x86_64": "amd64", "aarch64": "arm64"}.get(
        platform.machine().lower(), platform.machine().lower()
    )
    if goos != "linux":
        print(
            f"[nak: auto-bootstrap is Linux-only (current OS: {goos}); "
            "install nak on PATH or set NGITSCOUT_NAK]",
            file=sys.stderr,
        )
        return None
    asset = f"nak-nodb-{NAK_VERSION}-{goos}-{goarch}"
    dest = os.path.join(_cache_dir(), asset)
    try:
        sums = _load_checksums(os.path.join(skill_dir, "scripts", "nak-checksums.txt"))
    except OSError as e:
        print(f"[nak: checksum table unreadable: {e.__class__.__name__}]", file=sys.stderr)
        return None
    expected = sums.get(asset)
    if not expected:
        print(f"[nak: no pinned checksum for {asset} — refusing to execute]", file=sys.stderr)
        return None
    if os.path.isfile(dest) and _sha256_file(dest) == expected:
        return dest
    if os.path.isfile(dest):
        print("[nak: cached binary fails pinned sha256 — re-downloading]", file=sys.stderr)

    url = RELEASE_URL.format(ver=NAK_VERSION, goos=goos, goarch=goarch)
    tmp = dest + ".part"
    try:
        os.makedirs(_cache_dir(), exist_ok=True)
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        written = 0
        with urllib.request.urlopen(req, timeout=60, context=SSL_CONTEXT) as r:
            with open(tmp, "wb") as fh:
                while True:
                    chunk = r.read(1 << 20)
                    if not chunk:
                        break
                    written += len(chunk)
                    if written > MAX_DOWNLOAD_BYTES:
                        raise ValueError(
                            f"download exceeded {MAX_DOWNLOAD_BYTES} byte cap"
                        )
                    fh.write(chunk)
        os.chmod(tmp, 0o755)
    except Exception as e:
        print(f"[nak: download failed: {e.__class__.__name__}]", file=sys.stderr)
        try:
            os.unlink(tmp)
        except OSError:
            pass
        return None
    if _sha256_file(tmp) != expected:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        print(f"[nak: SHA-256 MISMATCH for {asset} — refusing to use {url}]", file=sys.stderr)
        return None
    os.replace(tmp, dest)
    print(f"[nak: bootstrapped {NAK_VERSION} ({asset}) — sha256 pinned OK]", file=sys.stderr)
    return dest
