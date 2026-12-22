import assert from "node:assert/strict";
import { execFileSync, spawnSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

const rootDir = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");

function readText(relPath) {
  return fs.readFileSync(path.join(rootDir, relPath), "utf8");
}

function readJson(relPath) {
  return JSON.parse(readText(relPath));
}

function walkFiles(dir) {
  const results = [];
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    if (entry.name === "__pycache__" || entry.name === ".DS_Store") continue;
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      results.push(...walkFiles(full));
    } else {
      results.push(full);
    }
  }
  return results;
}

test("all JSON manifests and hook configs parse cleanly, sync versions, and resolve existing paths", () => {
  assert.equal(fs.existsSync(path.join(rootDir, "plugin.json")), true, "root plugin.json (Hermes Portable Agent Plugins v1) must exist");

  const jsonFiles = [
    "plugin.json",
    ".antigravity-plugin/plugin.json",
    ".claude-plugin/plugin.json",
    ".claude-plugin/marketplace.json",
    ".codex-plugin/plugin.json",
    ".agents/plugins/marketplace.json",
    "hooks.json",
    "hooks/claude-code-hooks.json",
    "hooks/codex-hooks.json",
    "package.json",
  ];
  const parsed = Object.fromEntries(jsonFiles.map((f) => [f, readJson(f)]));

  assert.equal(parsed["plugin.json"].name, "nostr-agent");
  assert.equal(parsed["plugin.json"].name, parsed[".antigravity-plugin/plugin.json"].name);
  assert.equal(parsed["plugin.json"].description, parsed[".antigravity-plugin/plugin.json"].description);

  // Root plugin.json must pass Hermes Agent Plugins v1 manifest validation
  const rootPlugin = parsed["plugin.json"];
  assert.equal(rootPlugin.$schema, "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json");
  const allowedPluginFields = ["$schema", "name", "version", "description", "author", "homepage", "repository", "license", "keywords", "extensions"];
  assert.deepEqual(
    Object.keys(rootPlugin).filter((field) => !allowedPluginFields.includes(field)),
    [],
    "Root plugin.json contains non-v1 fields",
  );
  assert.ok(rootPlugin.author && typeof rootPlugin.author === "object" && !Array.isArray(rootPlugin.author));
  for (const [field, value] of Object.entries(rootPlugin.author)) {
    assert.ok(["name", "email", "url"].includes(field) && typeof value === "string", `invalid author field: ${field}`);
  }
  assert.ok(Array.isArray(rootPlugin.keywords) && rootPlugin.keywords.every((keyword) => typeof keyword === "string"));
  assert.equal(parsed[".claude-plugin/marketplace.json"].name, "nostr-agent-marketplace");
  assert.equal(parsed[".agents/plugins/marketplace.json"].name, "nostr-agent-marketplace");
  const codexSource = parsed[".agents/plugins/marketplace.json"].plugins[0].source;
  assert.deepEqual(codexSource, { source: "local", path: "./" });
  assert.ok(Array.isArray(parsed["hooks.json"]["nostr-agent-antigravity-rules"].SessionStart));

  const versions = [
    parsed["plugin.json"].version,
    parsed[".antigravity-plugin/plugin.json"].version,
    parsed[".claude-plugin/plugin.json"].version,
    parsed[".claude-plugin/marketplace.json"].plugins[0].version,
    parsed[".codex-plugin/plugin.json"].version,
    parsed["package.json"].version,
  ];
  assert.equal(new Set(versions).size, 1, `version mismatch across manifests: ${versions.join(", ")}`);

  const referencedPaths = [
    parsed[".claude-plugin/plugin.json"].hooks,
    parsed[".codex-plugin/plugin.json"].skills,
    parsed[".codex-plugin/plugin.json"].hooks,
    codexSource.path,
    parsed["package.json"].main,
  ];
  for (const rel of referencedPaths) {
    assert.ok(fs.existsSync(path.join(rootDir, rel)), `missing referenced path: ${rel}`);
  }
});

test("SessionStart hook emits Antigravity JSON and Claude Code / Codex hookSpecificOutput JSON", () => {
  const script = path.join(rootDir, "hooks/session-start.mjs");
  const core = readText("rules/AGENTS.md").trim();

  const agyOut = execFileSync(process.execPath, [script, "antigravity"], { encoding: "utf8" });
  const agyJson = JSON.parse(agyOut);
  assert.equal(agyJson.injectSteps.length, 1);
  assert.equal(
    agyJson.injectSteps[0].systemMessage.systemMessage,
    readText("harnesses/antigravity/AGENTS.md").trim(),
  );
  assert.equal(
    agyJson.injectSteps[0].systemMessage.systemMessage.includes("# Nostr Agent Rules"),
    false,
    "Antigravity SessionStart must not duplicate rules/AGENTS.md",
  );

  const claudeOut = execFileSync(process.execPath, [script, "claude-code"], { encoding: "utf8" });
  const claudeJson = JSON.parse(claudeOut);
  assert.equal(claudeJson.hookSpecificOutput.hookEventName, "SessionStart");
  assert.equal(
    claudeJson.hookSpecificOutput.additionalContext,
    `${core}\n\n${readText("harnesses/claude-code/AGENTS.md").trim()}`,
  );

  const codexOut = execFileSync(process.execPath, [script, "codex"], { encoding: "utf8" });
  const codexJson = JSON.parse(codexOut);
  assert.equal(codexJson.hookSpecificOutput.hookEventName, "SessionStart");
  assert.equal(
    codexJson.hookSpecificOutput.additionalContext,
    `${core}\n\n${readText("harnesses/codex/AGENTS.md").trim()}`,
  );

  const invalid = spawnSync(process.execPath, [script, "../etc/passwd"], { encoding: "utf8" });
  assert.notEqual(invalid.status, 0, "invalid harness argument must fail");
});

test("OpenCode V1 and V2 entrypoints load 5 skills and gate rule injection on child sessions", async () => {
  const { default: plugin } = await import("../index.js");
  const { loadSkills, loadRules } = await import("../.opencode/plugins/nostr-agent.js");

  const skills = loadSkills();
  assert.deepEqual(
    skills.map((s) => s.id),
    ["ngitscout", "nostr", "nostr-dms", "nostr-git", "nostr-security"],
  );
  const expectedRules = `${readText("rules/AGENTS.md").trim()}\n\n${readText("harnesses/opencode/AGENTS.md").trim()}`;
  assert.equal(loadRules(), expectedRules);

  const registeredSkills = [];
  const registeredCommands = [];
  const prompted = [];
  const v2Hooks = new Map();
  const sessions = new Map([
    ["root-1", { id: "root-1" }],
    ["child-1", { id: "child-1", parentID: "root-1" }],
  ]);

  await plugin.setup({
    skill: { transform: async (fn) => fn({ add: (s) => registeredSkills.push(s) }) },
    command: { transform: async (fn) => fn({ add: (c) => registeredCommands.push(c) }) },
    session: {
      get: async (id) => sessions.get(id),
      hook: async (name, fn) => v2Hooks.set(name, fn),
      prompt: async (args) => prompted.push(args),
    },
  });

  assert.equal(registeredSkills.length, 5);
  assert.equal(registeredCommands.length, 5);
  assert.ok(v2Hooks.has("context") && v2Hooks.has("compaction"));

  const rootEvent = { sessionID: "root-1", system: [] };
  await v2Hooks.get("context")(rootEvent);
  assert.equal(rootEvent.system.length, 1);
  assert.equal(rootEvent.system[0].text, expectedRules);
  await v2Hooks.get("compaction")(rootEvent);
  assert.equal(rootEvent.system.length, 1, "idempotent marker prevents double injection");

  const childEvent = { sessionID: "child-1", system: [] };
  await v2Hooks.get("context")(childEvent);
  assert.equal(childEvent.system.length, 0, "child subagent session must not receive controller rules");

  const v1 = await plugin.server({
    client: {
      session: {
        get: async ({ path: { id } }) => ({ data: sessions.get(id) }),
      },
    },
  });

  const config = {};
  await v1.config(config);
  assert.equal(config.skills.paths.length, 1);
  assert.equal(Object.keys(config.command).length, 5);

  const v1RootOut = { system: ["base system prompt"] };
  await v1["experimental.chat.system.transform"]({ sessionID: "root-1" }, v1RootOut);
  assert.ok(v1RootOut.system[0].includes(expectedRules));

  const v1ChildOut = { system: ["base system prompt"] };
  await v1["experimental.chat.system.transform"]({ sessionID: "child-1" }, v1ChildOut);
  assert.equal(v1ChildOut.system[0], "base system prompt");
});

test("rules/AGENTS.md is harness-neutral and skills/harnesses pass strict hygiene", () => {
  const core = readText("rules/AGENTS.md");
  for (const leak of ["Antigravity", "Claude Code", "Codex", "OpenCode", "Hermes", "Harness Tool Mapping ("]) {
    assert.equal(core.includes(leak), false, `rules/AGENTS.md must not mention ${leak}`);
  }

  // Shared ngit-crawl-relays.txt must stay byte-identical across nostr and ngitscout
  assert.equal(
    readText("skills/nostr/references/ngit-crawl-relays.txt"),
    readText("skills/ngitscout/references/ngit-crawl-relays.txt"),
    "ngit-crawl-relays.txt drifted between nostr and ngitscout",
  );

  // Every skill folder must have a SKILL.md whose frontmatter name matches its directory
  for (const entry of fs.readdirSync(path.join(rootDir, "skills"), { withFileTypes: true })) {
    if (!entry.isDirectory()) continue;
    const skillMd = readText(path.join("skills", entry.name, "SKILL.md"));
    const fm = skillMd.match(/^---\r?\n([\s\S]*?)\r?\n---/);
    assert.ok(fm, `skills/${entry.name}/SKILL.md missing YAML frontmatter`);
    const nameMatch = fm[1].match(/^name:\s*(\S+)/m);
    assert.equal(nameMatch?.[1], entry.name, `skills/${entry.name}/SKILL.md name must match folder`);

    // Agent Plugins v1 requires metadata to map string keys to string values (no nested maps)
    const fmLines = fm[1].split(/\r?\n/);
    const metadataIndex = fmLines.findIndex((line) => /^metadata:/.test(line));
    if (metadataIndex !== -1) {
      const metadataLines = [];
      for (const line of fmLines.slice(metadataIndex + 1)) {
        if (line.trim() && !/^[ \t]/.test(line)) break;
        if (line.trim()) metadataLines.push(line);
      }
      assert.ok(metadataLines.length > 0, `skills/${entry.name}/SKILL.md metadata must not be empty`);
      for (const line of metadataLines) {
        assert.match(
          line,
          /^[ \t]+[A-Za-z0-9_-]+:\s+("[^"\r\n]*"|'[^'\r\n]*')$/,
          `skills/${entry.name}/SKILL.md metadata must map string keys to string values`,
        );
      }
    }
  }

  for (const harness of ["antigravity", "claude-code", "codex", "opencode"]) {
    assert.equal(
      fs.existsSync(path.join(rootDir, "harnesses", harness, "skills")),
      false,
      `unexpected duplicate skills dir under harnesses/${harness}/skills`,
    );
  }

  const globalForbidden = [
    "/Users/",
    "/root/",
    "~/.hermes",
    "~/.hashtree",
    "sudoagent1",
    "nostr.sudocarlos.com",
    "wot.sudocarlos.com",
    "naughtypike",
    "NAKS_KEY_FILE",
  ];
  const codeForbidden = ["~/", "$("];
  const shellForbidden = ["~/", "$(", "<<"];
  const files = [
    ...walkFiles(path.join(rootDir, "skills")),
    ...walkFiles(path.join(rootDir, "harnesses")),
    path.join(rootDir, "rules/AGENTS.md"),
  ];
  for (const file of files) {
    if (file.endsWith(".jsonl")) continue;
    const text = fs.readFileSync(file, "utf8");
    const rel = path.relative(rootDir, file);
    for (const pattern of globalForbidden) {
      assert.equal(text.includes(pattern), false, `${rel} contains forbidden pattern: ${pattern}`);
    }
    const isShellFile = /\.sh$/.test(rel);
    const isCodeFile = /\.(py|js|mjs|cjs|toml)$/.test(rel);
    if (isShellFile) {
      for (const pattern of shellForbidden) {
        assert.equal(text.includes(pattern), false, `${rel} shell contains forbidden pattern: ${pattern}`);
      }
    } else if (isCodeFile) {
      for (const pattern of codeForbidden) {
        assert.equal(text.includes(pattern), false, `${rel} code contains forbidden pattern: ${pattern}`);
      }
    } else {
      for (const m of text.matchAll(/```([A-Za-z0-9_-]*)\r?\n([\s\S]*?)```/g)) {
        const lang = m[1] || "";
        const patterns = /^(bash|sh|zsh)$/.test(lang) ? shellForbidden : codeForbidden;
        for (const pattern of patterns) {
          assert.equal(
            m[2].includes(pattern),
            false,
            `${rel} ${lang || "untagged"} snippet contains forbidden pattern: ${pattern}`,
          );
        }
      }
    }
  }
});

test("ngitscout.py and nostrctl.py pass AST and offline unit checks", () => {
  const pyUnitScript = `
import contextlib, datetime, hashlib, io, json, os, stat, sys, tempfile

sys.path.insert(0, sys.argv[1])
sys.path.insert(0, sys.argv[2])
import _nak_bootstrap
import ngitscout
import nostrctl

# --- ngitscout checks ---
assert ngitscout.forge_score(0, 0, 0) == 0.0
fixed_today = datetime.date(2026, 12, 16)
assert ngitscout.forge_score(1, 0, 0, updated="2026-10-01", today=fixed_today) == 12.0
assert ngitscout.forge_score(1, 0, 0, updated="2026-10-01", archived=True, today=fixed_today) == 7.0
assert ngitscout.normalize_repo("https://github.com/octocat/hello-world.git") == "octocat/hello-world"

fiatjaf_hex = "3bf0c63fcb93463407af97a5e5ee64fa883d107ef9e558472c4eb9aaaefa459d"
fiatjaf_npub = "npub180cvv07tjdrrgpa0j7j7tmnyl2yr6yr7l8j4s3evf6u64th6gkwsyjh6w6"
assert ngitscout.npub_short(fiatjaf_hex, 60) == fiatjaf_npub
assert ngitscout.npub_short(fiatjaf_hex, 12) == fiatjaf_npub[:17] + "…"

from unittest.mock import patch
from pathlib import Path

def fixture(name):
    return json.dumps(dict(pubkey=fiatjaf_hex, name="nostr-" + name)).encode()

files = {"repos.jsonl": fixture("repo"), "fresh.jsonl": fixture("base")}
pins = {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}
with tempfile.TemporaryDirectory() as tmpdir, patch.dict(os.environ, XDG_CACHE_HOME=tmpdir), patch.object(ngitscout, "BASELINE_SHA256", pins), patch.object(ngitscout, "http_get") as get:
    cache = Path(tmpdir) / "ngitscout"
    cache.mkdir()
    fresh = cache / "fresh.jsonl"
    fresh.write_bytes(fixture("live"))
    get.side_effect = lambda url: files[url.rsplit("/", 1)[1]]
    rows, loaded = ngitscout.search_nostr(["nostr"])
    assert loaded == 3 and get.call_count == 2
    assert {row["name"] for row in rows} == {"nostr-live", "nostr-repo", "nostr-base"}
    assert fresh.read_bytes() == fixture("live")

    # A warm cache needs no network. Truncation must point to --limit.
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        ngitscout.main(["nostr", "nostr", "-n", "2"])
    assert "--limit" in err.getvalue() and "--max-rows" not in err.getvalue()
    assert get.call_count == 2

    target = cache / "baseline" / "repos.jsonl"
    target.unlink()
    get.side_effect = None
    get.return_value = fixture("bad")
    with contextlib.redirect_stderr(io.StringIO()) as err:
        assert ngitscout.search_nostr(["nostr"])[1] == 2
    assert "SHA-256 mismatch" in err.getvalue() and not target.exists()

    get.side_effect = OSError("offline")
    with contextlib.redirect_stderr(io.StringIO()) as err:
        assert ngitscout.search_nostr(["nostr"])[1] == 2
        fresh.unlink()
        (cache / "baseline" / "fresh.jsonl").write_bytes(fixture("corrupt"))
        assert ngitscout.search_nostr(["nostr"]) == ([], 0)
    assert "offline" in err.getvalue()

# _nak_bootstrap checksum loading and non-Linux guard
sums = _nak_bootstrap._load_checksums(os.path.join(ngitscout.SKILL_DIR, "scripts", "nak-checksums.txt"))
assert len(sums) >= 2 and all(len(v) == 64 for v in sums.values())

out = io.StringIO()
try:
    with contextlib.redirect_stdout(out):
        ngitscout.main(["--version"])
    raise AssertionError("expected SystemExit for --version")
except SystemExit as exc:
    assert exc.code == 0
    assert out.getvalue().strip() == f"ngitscout {ngitscout.VERSION}"

for help_argv in (["--help"], ["search", "--help"], ["nostr", "--help"], ["fresh", "--help"], ["peek", "--help"], ["tree", "--help"]):
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out):
            ngitscout.main(help_argv)
        raise AssertionError(f"expected SystemExit for {help_argv}")
    except SystemExit as exc:
        assert exc.code == 0
        assert "Examples:" in out.getvalue()
        if help_argv == ["--help"]:
            assert "Environment:" in out.getvalue()

for bad_argv in (["search", "   "], ["nostr", ""], ["search", "relay", "-n", "0"], ["peek", "octocat/hello-world", "README.md", "--max", "0"]):
    err = io.StringIO()
    try:
        with contextlib.redirect_stderr(err):
            ngitscout.main(bad_argv)
        raise AssertionError(f"expected SystemExit for {bad_argv}")
    except SystemExit as exc:
        assert exc.code == 2

# --- nostrctl checks ---
assert nostrctl.hex_to_npub(fiatjaf_hex) == fiatjaf_npub
assert nostrctl.npub_to_hex(fiatjaf_npub) == fiatjaf_hex

for help_argv in (
    ["--help"],
    ["identity", "--help"],
    ["identity", "show", "--help"],
    ["identity", "init", "--help"],
    ["hex", "--help"],
    ["fetch", "--help"],
    ["republish", "--help"],
    ["patch", "--help"],
    ["readback", "--help"],
    ["relay-list", "--help"],
    ["probe", "--help"],
    ["probe", "nip11", "--help"],
    ["probe", "health", "--help"],
    ["crawl", "--help"],
    ["verify-ids", "--help"],
    ["blossom-upload", "--help"],
    ["git", "--help"],
    ["git", "list", "--help"],
    ["git", "show", "--help"],
    ["git", "pr", "--help"],
    ["git", "pr-update", "--help"],
    ["git", "issue", "--help"],
    ["git", "status", "--help"],
    ["git", "verify", "--help"],
):
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out):
            nostrctl.main(help_argv)
        raise AssertionError(f"expected SystemExit for nostrctl {help_argv}")
    except SystemExit as exc:
        assert exc.code == 0
        assert "Examples:" in out.getvalue(), f"missing Examples: in nostrctl {help_argv}"
        if help_argv == ["--help"]:
            assert "Environment:" in out.getvalue()

out = io.StringIO()
with contextlib.redirect_stdout(out):
    nostrctl.main(["hex", fiatjaf_npub, "--json", "--debug"])
parsed_hex = json.loads(out.getvalue())
assert parsed_hex == {"hex": fiatjaf_hex, "npub": fiatjaf_npub}

# NIP-01 canonical event ID verification + patch/republish dry-run + --nsec-file after subcommand
sample_ev = {
    "pubkey": fiatjaf_hex,
    "created_at": 1700000000,
    "kind": 30617,
    "tags": [["d", "demo"], ["t", "nostr"]],
    "content": "hello nostr",
}
sample_ev["id"] = nostrctl.compute_event_id(sample_ev)
with tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False, encoding="utf-8") as tf:
    tf.write(json.dumps(sample_ev) + "\\n")
    tmp_path = tf.name
try:
    checked, bad = nostrctl.verify_jsonl_file(tmp_path)
    assert checked == 1 and bad == 0

    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        nostrctl.main([
            "patch", tmp_path, "--kind", "30617", "--d", "demo",
            "--set-tag", f"maintainers={fiatjaf_hex}",
            "--nsec-file", "/tmp/unused", "--dry-run", "--json", "--debug",
        ])
    patched = json.loads(out.getvalue())
    assert patched["dry_run"] is True
    assert ["maintainers", fiatjaf_hex] in patched["event"]["tags"]

    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        nostrctl.main(["republish", tmp_path, "--to", "wss://relay.ngit.dev", "--dry-run", "--json"])
    repub = json.loads(out.getvalue())
    assert repub["dry_run"] is True and repub["republish_count"] == 1

    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        nostrctl.main(["blossom-upload", tmp_path, "https://blossom.example.com", "--dry-run", "--json"])
    blossom_plan = json.loads(out.getvalue())
    assert blossom_plan["dry_run"] is True and blossom_plan["url"] == "https://blossom.example.com/upload"
finally:
    os.unlink(tmp_path)

# relay-list tag merge preserves non-r tags and normalizes r URLs
merged = nostrctl._merge_relay_list_tags(
    [["client", "my-app"], ["r", "WSS://Relay.Primal.Net/"], ["r", "wss://old.example/"]],
    add_specs=["wss://relay.primal.net;write", "wss://nos.lol;read"],
    remove_urls=["wss://old.example"],
)
assert ["client", "my-app"] in merged
assert ["r", "wss://relay.primal.net", "write"] in merged
assert ["r", "wss://nos.lol", "read"] in merged
assert all("old.example" not in t[1] for t in merged if t[0] == "r")

out = io.StringIO()
with contextlib.redirect_stdout(out):
    nostrctl.main(["relay-list", "--pubkey", fiatjaf_npub, "--add", "wss://nos.lol;write", "--dry-run", "--json"])
rl_plan = json.loads(out.getvalue())
assert rl_plan["dry_run"] is True and ["r", "wss://nos.lol", "write"] in rl_plan["event"]["tags"]

# blossom verify_url SSRF / scheme / cross-host validation
assert nostrctl._validate_blossom_verify_url("https://blossom.example.com/abc", "https://blossom.example.com")
for unsafe_url in ("file:///etc/passwd", "http://blossom.example.com/abc", "https://evil.example.com/abc"):
    try:
        nostrctl._validate_blossom_verify_url(unsafe_url, "https://blossom.example.com")
        raise AssertionError(f"expected ValueError for {unsafe_url}")
    except ValueError:
        pass

# 0600 permission check rejects world-readable secret files
if os.name == "posix":
    with tempfile.NamedTemporaryFile("w", delete=False, encoding="utf-8") as kf:
        kf.write("nsec1dummy\\n")
        kpath = kf.name
    try:
        os.chmod(kpath, 0o644)
        err = io.StringIO()
        try:
            with contextlib.redirect_stderr(err):
                nostrctl._read_first_line(kpath, "--nsec-file", require_0600=True)
            raise AssertionError("expected SystemExit on 0644 secret file")
        except SystemExit as exc:
            assert exc.code == 2 and "chmod 600" in err.getvalue()
        os.chmod(kpath, 0o600)
        assert nostrctl._read_first_line(kpath, "--nsec-file", require_0600=True) == "nsec1dummy"
    finally:
        os.unlink(kpath)

err = io.StringIO()
try:
    with contextlib.redirect_stderr(err):
        nostrctl.main(["hex", "not-a-valid-key"])
    raise AssertionError("expected SystemExit on invalid key")
except SystemExit as exc:
    assert exc.code == 2

# identity show + init --dry-run in an isolated XDG_CONFIG_HOME
with tempfile.TemporaryDirectory() as tmpdir:
    old_xdg = os.environ.get("XDG_CONFIG_HOME")
    os.environ["XDG_CONFIG_HOME"] = tmpdir
    try:
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out):
                nostrctl.main(["identity", "show", "--json"])
            raise AssertionError("expected SystemExit when unconfigured")
        except SystemExit as exc:
            assert exc.code == 1
            assert json.loads(out.getvalue())["configured"] is False

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            nostrctl.main([
                "identity", "init", "--generate",
                "--operator", fiatjaf_npub,
                "--allow", "0" * 64,
                "--dry-run", "--json",
            ])
        id_plan = json.loads(out.getvalue())
        assert id_plan["dry_run"] is True and id_plan["mode"] == "generated"
        assert id_plan["operator"] == fiatjaf_hex
        assert id_plan["allowlist"] == ["0" * 64]

        # Seed a mock identity.json to test set-operator, allow add/remove/list, and cap
        agent_hex = "a" * 64
        peer_hex = "b" * 64
        meta_path = nostrctl._identity_meta_path()
        nostrctl._write_secret_file(meta_path, json.dumps({
            "mode": "generated",
            "npub": nostrctl.hex_to_npub(agent_hex),
            "pubkey": agent_hex,
            "secret_file": nostrctl._default_key_path(),
        }))

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            nostrctl.main(["identity", "set-operator", fiatjaf_npub, "--json"])
        assert json.loads(out.getvalue())["operator"] == fiatjaf_hex

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            nostrctl.main(["identity", "allow", "add", peer_hex, "--json"])
        assert json.loads(out.getvalue())["count"] == 1

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            nostrctl.main(["identity", "allow", "list", "--json"])
        assert len(json.loads(out.getvalue())["allowlist"]) == 1

        # watch --dry-run defaults to mentions_only=True and stream mode
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            nostrctl.main(["watch", "--dry-run"])
        w_plan = json.loads(out.getvalue())
        assert w_plan["dry_run"] is True
        assert w_plan["mode"] == "stream"
        assert w_plan["mentions_only"] is True
        assert w_plan["operator"] == fiatjaf_hex
        assert w_plan["allowlist"] == [peer_hex]

        # watch --once --all-notes dry-run
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            nostrctl.main(["watch", "--once", "--all-notes", "--dry-run"])
        w_once = json.loads(out.getvalue())
        assert w_once["mode"] == "once" and w_once["mentions_only"] is False

        # allow remove
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            nostrctl.main(["identity", "allow", "remove", peer_hex, "--json"])
        assert json.loads(out.getvalue())["count"] == 0

        # allowlist cap enforcement (> MAX_ALLOWLIST)
        too_many = [f"{i:064x}" for i in range(1, nostrctl.MAX_ALLOWLIST + 2)]
        err = io.StringIO()
        try:
            with contextlib.redirect_stderr(err):
                nostrctl._normalize_allowlist(too_many)
            raise AssertionError("expected SystemExit when allowlist exceeds MAX_ALLOWLIST")
        except SystemExit as exc:
            assert exc.code == 2 and "maximum" in err.getvalue()
    finally:
        if old_xdg is None:
            os.environ.pop("XDG_CONFIG_HOME", None)
        else:
            os.environ["XDG_CONFIG_HOME"] = old_xdg

# watch helpers: classify_sender, normalize_watch_event, seen pruning
assert nostrctl.classify_sender(fiatjaf_hex, fiatjaf_hex, ["b" * 64], agent_hex="a" * 64) == "operator"
assert nostrctl.classify_sender("b" * 64, fiatjaf_hex, ["b" * 64], agent_hex="a" * 64) == "allowlist"
assert nostrctl.classify_sender("a" * 64, fiatjaf_hex, ["a" * 64], agent_hex="a" * 64) is None
assert nostrctl.classify_sender("c" * 64, fiatjaf_hex, ["b" * 64], agent_hex="a" * 64) is None

norm_dm = nostrctl.normalize_watch_event(
    {"id": "1" * 64, "pubkey": fiatjaf_hex, "created_at": 1700000000, "kind": 14, "content": "hi", "tags": []},
    "dm",
    "operator",
    outer_id="2" * 64,
    reply_relays=["wss://relay.primal.net"],
)
assert norm_dm["id"] == "2" * 64 and norm_dm["rumor_id"] == "1" * 64
assert norm_dm["reply_hint"]["mode"] == "nip17" and norm_dm["trust"] == "operator"

with tempfile.TemporaryDirectory() as sdir:
    spath = os.path.join(sdir, "watch-seen.json")
    seen_map = {"old": 1000, "fresh": 2000000}
    nostrctl.save_seen_ids(spath, seen_map, now=2000100)
    assert "fresh" in seen_map and "old" not in seen_map
    loaded = nostrctl.load_seen_ids(spath, now=2000100)
    assert "fresh" in loaded and "old" not in loaded

    # hard cap evicts oldest entries first
    cap_map = {"a": 2000001, "b": 2000002, "c": 2000003, "d": 2000004}
    nostrctl.save_seen_ids(spath, cap_map, now=2000100, max_entries=2)
    assert set(cap_map.keys()) == {"c", "d"}

# per-sender sliding-window rate limit
rl_buckets = {}
assert nostrctl._check_rate_limit(rl_buckets, fiatjaf_hex, 2, 1000) is True
assert nostrctl._check_rate_limit(rl_buckets, fiatjaf_hex, 2, 1010) is True
assert nostrctl._check_rate_limit(rl_buckets, fiatjaf_hex, 2, 1020) is False
assert nostrctl._check_rate_limit(rl_buckets, fiatjaf_hex, 2, 1065) is True
assert nostrctl._check_rate_limit(rl_buckets, fiatjaf_hex, 0, 1066) is True

# reply --dry-run (nip17 and note)
out = io.StringIO()
with contextlib.redirect_stdout(out):
    nostrctl.main([
        "reply", "--mode", "nip17", "--to", fiatjaf_npub,
        "--relay", "wss://relay.primal.net", "--message", "hi", "--dry-run", "--json",
    ])
rep_plan = json.loads(out.getvalue())
assert rep_plan["dry_run"] is True and rep_plan["mode"] == "nip17" and rep_plan["to"] == fiatjaf_hex

out = io.StringIO()
with contextlib.redirect_stdout(out):
    nostrctl.main([
        "reply", "--mode", "note", "--to", fiatjaf_npub, "--reply-to", "1" * 64,
        "--root", "2" * 64, "--relay", "wss://relay.primal.net", "--message", "hi", "--dry-run", "--json",
    ])
rep_note = json.loads(out.getvalue())
assert rep_note["mode"] == "note" and rep_note["reply_to"] == "1" * 64 and rep_note["root"] == "2" * 64

# NIP-10 e-tag thread extraction (marked root + positional fallback)
r_marked, anc_marked = nostrctl.extract_thread_e_tags([
    ["e", "1" * 64, "", "reply"],
    ["e", "2" * 64, "", "root"],
    ["p", fiatjaf_hex],
])
assert r_marked == "2" * 64 and anc_marked == ["1" * 64, "2" * 64]

r_pos, anc_pos = nostrctl.extract_thread_e_tags([["e", "3" * 64], ["e", "4" * 64]])
assert r_pos == "3" * 64 and anc_pos == ["3" * 64, "4" * 64]

norm_threaded = nostrctl.normalize_watch_event(
    {"id": "5" * 64, "pubkey": fiatjaf_hex, "created_at": 1700000010, "kind": 1, "content": "follow-up", "tags": []},
    "note",
    "operator",
    reply_relays=["wss://relay.primal.net"],
    thread_context=[{"id": "3" * 64, "pubkey": fiatjaf_hex, "npub": fiatjaf_npub, "created_at": 1700000000, "content": "earlier"}],
    root_id="3" * 64,
)
assert norm_threaded["reply_hint"]["root_id"] == "3" * 64
assert len(norm_threaded["thread_context"]) == 1
import on_event_conversation as oec
prompt_with_ctx = oec.build_prompt(norm_threaded)
assert "Thread context (oldest -> newest):" in prompt_with_ctx
assert "earlier" in prompt_with_ctx
assert f"--root {'3' * 64}" in prompt_with_ctx

# on_event_conversation adapter dry-run (antigravity, webhook, cmd, --operator-only)
import on_event_conversation as oec
sample_payload = json.dumps(norm_dm)
old_ls = os.environ.get("ANTIGRAVITY_LS_ADDRESS")
old_csrf = os.environ.get("ANTIGRAVITY_CSRF_TOKEN")
os.environ["ANTIGRAVITY_LS_ADDRESS"] = "127.0.0.1:4242"
os.environ["ANTIGRAVITY_CSRF_TOKEN"] = "secret-csrf"
try:
    out = io.StringIO()
    old_stdin = sys.stdin
    sys.stdin = io.StringIO(sample_payload)
    try:
        with contextlib.redirect_stdout(out):
            oec.main(["--dry-run"])
    finally:
        sys.stdin = old_stdin
    ag_req = json.loads(out.getvalue())
    assert ag_req["mode"] == "antigravity"
    assert ag_req["url"] == "http://127.0.0.1:4242/product.v1.ConversationService/CreateConversation"
    assert ag_req["headers"]["x-antigravity-csrf-token"] == "<redacted>"
    assert "nostr-inbox" in ag_req["body"]["tags"]

    out = io.StringIO()
    sys.stdin = io.StringIO(sample_payload)
    try:
        with contextlib.redirect_stdout(out):
            oec.main(["--webhook", "http://127.0.0.1:9999/hook", "--dry-run"])
    finally:
        sys.stdin = old_stdin
    assert json.loads(out.getvalue())["mode"] == "webhook"

    out = io.StringIO()
    sys.stdin = io.StringIO(sample_payload)
    try:
        with contextlib.redirect_stdout(out):
            oec.main(["--harness", "cmd", "--dry-run", "--", "echo", "ok"])
    finally:
        sys.stdin = old_stdin
    cmd_plan = json.loads(out.getvalue())
    assert cmd_plan["mode"] == "cmd" and cmd_plan["argv"] == ["echo", "ok"]

    # --operator-only skips allowlist events cleanly
    allow_dm = dict(norm_dm, trust="allowlist")
    out = io.StringIO()
    err = io.StringIO()
    sys.stdin = io.StringIO(json.dumps(allow_dm))
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            oec.main(["--operator-only", "--dry-run"])
    finally:
        sys.stdin = old_stdin
    assert out.getvalue() == "" and "skipped allowlist" in err.getvalue()
finally:
    if old_ls is None:
        os.environ.pop("ANTIGRAVITY_LS_ADDRESS", None)
    else:
        os.environ["ANTIGRAVITY_LS_ADDRESS"] = old_ls
    if old_csrf is None:
        os.environ.pop("ANTIGRAVITY_CSRF_TOKEN", None)
    else:
        os.environ["ANTIGRAVITY_CSRF_TOKEN"] = old_csrf

# NIP-34 git helpers: parse_repo_atag, extract_repo_meta, reconcile, status --dry-run, verify
owner_h, repo_n, atag = nostrctl.parse_repo_atag(f"30617:{fiatjaf_npub}:nostrlib")
assert owner_h == fiatjaf_hex and repo_n == "nostrlib" and atag == f"30617:{fiatjaf_hex}:nostrlib"

viewers = nostrctl.repo_viewer_urls(fiatjaf_hex, "nostrlib")
assert viewers["gitano"].endswith(f"/{fiatjaf_npub}/nostrlib")
assert viewers["gitworkshop"] == f"https://gitworkshop.dev/{fiatjaf_npub}/nostrlib"
assert viewers["viewsource"] == f"https://viewsource.win/{fiatjaf_npub}/nostrlib"

maint_hex = "a" * 64
contrib_hex = "b" * 64
rando_hex = "c" * 64
repo_ev = {
    "id": "9" * 64,
    "kind": 30617,
    "pubkey": fiatjaf_hex,
    "created_at": 1700000000,
    "tags": [
        ["d", "nostrlib"],
        ["name", "nostrlib"],
        ["r", "32c21eb6523d5381e35bc69838baff8d98c4553c", "euc"],
        ["relays", "wss://relay.ngit.dev", "wss://gitnostr.com"],
        ["clone", f"https://relay.ngit.dev/{fiatjaf_npub}/nostrlib.git", f"https://gitnostr.com/{fiatjaf_npub}/nostrlib.git"],
        ["maintainers", maint_hex],
    ],
    "content": "",
}
meta = nostrctl.extract_repo_meta(repo_ev)
assert meta["euc"] == "32c21eb6523d5381e35bc69838baff8d98c4553c"
assert meta["relays"] == ["wss://relay.ngit.dev", "wss://gitnostr.com"]
assert set(meta["maintainers"]) == {fiatjaf_hex, maint_hex}

pr_id = "1" * 64
patch_id = "2" * 64
patch_reply_id = "3" * 64
issue_id = "4" * 64
sample_nip34 = [
    {"id": pr_id, "kind": 1618, "pubkey": contrib_hex, "created_at": 100, "tags": [["subject", "Add thing"], ["c", "aaa111"]], "content": ""},
    {"id": "5" * 64, "kind": 1619, "pubkey": contrib_hex, "created_at": 110, "tags": [["E", pr_id], ["c", "bbb222"]], "content": ""},
    {"id": "6" * 64, "kind": 1632, "pubkey": rando_hex, "created_at": 120, "tags": [["e", pr_id, "", "root"]], "content": "spam close"},
    {"id": "7" * 64, "kind": 1631, "pubkey": maint_hex, "created_at": 130, "tags": [["e", pr_id, "", "root"]], "content": "merged"},
    {"id": patch_id, "kind": 1617, "pubkey": contrib_hex, "created_at": 90, "tags": [], "content": "From abc Mon Sep 17 00:00:00 2001\\nSubject: [PATCH 1/2] Fix parser\\n"},
    {"id": patch_reply_id, "kind": 1617, "pubkey": contrib_hex, "created_at": 91, "tags": [["e", patch_id]], "content": ""},
    {"id": issue_id, "kind": 1621, "pubkey": contrib_hex, "created_at": 80, "tags": [["subject", "Bug"], ["t", "bug"]], "content": ""},
    {"id": "8" * 64, "kind": 1632, "pubkey": fiatjaf_hex, "created_at": 85, "tags": [["e", issue_id, "", "root"]], "content": ""},
    {"id": "9" * 64, "kind": 1630, "pubkey": contrib_hex, "created_at": 95, "tags": [["e", issue_id, "", "root"]], "content": "reopen"},
]
reconciled = {i["id"]: i for i in nostrctl.reconcile_nip34_items(sample_nip34, fiatjaf_hex, meta["maintainers"])}
assert len(reconciled) == 3, f"reply patch should not double-count: {reconciled}"
assert reconciled[pr_id]["status"] == "applied" and reconciled[pr_id]["latest_tip"] == "bbb222"
assert reconciled[patch_id]["status"] == "open" and reconciled[patch_id]["subject"] == "[PATCH 1/2] Fix parser"
assert reconciled[issue_id]["status"] == "open"

out = io.StringIO()
with contextlib.redirect_stdout(out):
    nostrctl.main([
        "git", "status", pr_id,
        "--repo", f"30617:{fiatjaf_npub}:nostrlib",
        "--status", "applied",
        "--merge-commit", "deadbeef",
        "--applied-commit", "cafebabe",
        "-q", patch_id,
        "-c", "Merged",
        "--relay", "wss://relay.ngit.dev",
        "--dry-run", "--json",
    ])
st_plan = json.loads(out.getvalue())
assert st_plan["dry_run"] is True and st_plan["kind"] == 1631
assert ["e", pr_id, "", "root"] in st_plan["tags"]
assert ["merge-commit", "deadbeef"] in st_plan["tags"]
assert ["applied-as-commits", "cafebabe"] in st_plan["tags"]
assert ["q", patch_id] in st_plan["tags"]

state_ev = {"kind": 30618, "tags": [["d", "nostrlib"], ["refs/heads/master", "111"], ["refs/tags/v1", "222"], ["refs/tags/v1^{}", "333"], ["HEAD", "ref: refs/heads/master"]]}
parsed_refs = nostrctl.parse_git_ls_remote("111\\trefs/heads/master\\n222\\trefs/tags/v1\\n333\\trefs/tags/v1^{}\\n")
assert nostrctl.compare_repo_state(state_ev, parsed_refs)["in_sync"] is True
drift = nostrctl.compare_repo_state(state_ev, {"refs/heads/master": "999"})
assert drift["in_sync"] is False and len(drift["mismatched"]) == 1 and len(drift["missing"]) == 1

# readback --relays accepts space-separated, comma-separated, and repeated flags
import subprocess as _sp
seen_rb_relays = []
orig_run_nak = nostrctl.run_nak
def _fake_readback_nak(args, **_kw):
    seen_rb_relays.append(args[-1])
    return _sp.CompletedProcess(["nak"] + args, 0, json.dumps({"id": pr_id, "kind": 1}) + "\\n", "")
nostrctl.run_nak = _fake_readback_nak
try:
    for rb_argv, expected in (
        (["readback", pr_id, "--relays", "wss://r1.example", "wss://r2.example", "--json"], ["wss://r1.example", "wss://r2.example"]),
        (["readback", pr_id, "--relays", "wss://r1.example,wss://r2.example", "--json"], ["wss://r1.example", "wss://r2.example"]),
        (["readback", pr_id, "--relays", "wss://r1.example", "--relays", "wss://r2.example", "--json"], ["wss://r1.example", "wss://r2.example"]),
    ):
        seen_rb_relays.clear()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            nostrctl.main(rb_argv)
        rb_res = json.loads(out.getvalue())
        assert rb_res["all_found"] is True and seen_rb_relays == expected
finally:
    nostrctl.run_nak = orig_run_nak

# parse_repo_remote_url handles nostr:// and GRASP smart-HTTP URLs
assert nostrctl.parse_repo_remote_url(f"nostr://{fiatjaf_npub}/relay.ngit.dev/nostrlib") == (fiatjaf_hex, "nostrlib", atag)
assert nostrctl.parse_repo_remote_url(f"https://relay.ngit.dev/{fiatjaf_npub}/nostrlib.git") == (fiatjaf_hex, "nostrlib", atag)
assert nostrctl.parse_repo_remote_url(f"https://laantungir.net/grasp/{fiatjaf_npub}/nostrlib.git") == (fiatjaf_hex, "nostrlib", atag)

# git pr --dry-run --json tag assembly + local git repo auto-detection
with tempfile.TemporaryDirectory() as gdir:
    _sp.run(["git", "init", "-b", "feat/demo", gdir], check=True, stdout=_sp.DEVNULL, stderr=_sp.DEVNULL)
    _sp.run(["git", "-C", gdir, "config", "user.email", "test@example.com"], check=True)
    _sp.run(["git", "-C", gdir, "config", "user.name", "Test"], check=True)
    _sp.run(["git", "-C", gdir, "remote", "add", "origin", f"https://relay.ngit.dev/{fiatjaf_npub}/nostrlib.git"], check=True)
    with open(os.path.join(gdir, "README.md"), "w", encoding="utf-8") as fh:
        fh.write("hello\\n")
    _sp.run(["git", "-C", gdir, "add", "README.md"], check=True)
    _sp.run(["git", "-C", gdir, "commit", "-m", "init"], check=True, stdout=_sp.DEVNULL)
    head_sha = _sp.check_output(["git", "-C", gdir, "rev-parse", "HEAD"], text=True).strip()

    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        nostrctl.main([
            "git", "pr", "--cwd", gdir,
            "--subject", "feat: demo pr",
            "--body", "body text",
            "--merge-base", head_sha,
            "--clone", f"https://relay.ngit.dev/{fiatjaf_npub}/nostrlib.git",
            "--relay", "wss://relay.ngit.dev",
            "--dry-run", "--json",
        ])
    pr_plan = json.loads(out.getvalue())
    assert pr_plan["dry_run"] is True and pr_plan["kind"] == 1618 and pr_plan["repo"] == atag
    assert ["a", atag] in pr_plan["tags"]
    assert ["p", fiatjaf_hex] in pr_plan["tags"]
    assert ["subject", "feat: demo pr"] in pr_plan["tags"]
    assert ["c", head_sha] in pr_plan["tags"]
    assert ["branch-name", "feat/demo"] in pr_plan["tags"]
    assert ["merge-base", head_sha] in pr_plan["tags"]
    assert ["clone", f"https://relay.ngit.dev/{fiatjaf_npub}/nostrlib.git"] in pr_plan["tags"]

    # git pr-update --dry-run --json tag assembly
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        nostrctl.main([
            "git", "pr-update", pr_id, "--cwd", gdir,
            "--pr-author", contrib_hex,
            "--merge-base", head_sha,
            "--clone", f"https://relay.ngit.dev/{fiatjaf_npub}/nostrlib.git",
            "--relay", "wss://relay.ngit.dev",
            "--dry-run", "--json",
        ])
    up_plan = json.loads(out.getvalue())
    assert up_plan["dry_run"] is True and up_plan["kind"] == 1619 and up_plan["root_pr_id"] == pr_id
    assert ["E", pr_id] in up_plan["tags"] and ["e", pr_id] in up_plan["tags"]
    assert ["P", contrib_hex] in up_plan["tags"] and ["p", fiatjaf_hex] in up_plan["tags"] and ["p", contrib_hex] in up_plan["tags"]
    assert ["c", head_sha] in up_plan["tags"]

# git issue --dry-run --json tag assembly
out = io.StringIO()
with contextlib.redirect_stdout(out):
    nostrctl.main([
        "git", "issue",
        "--repo", f"30617:{fiatjaf_npub}:nostrlib",
        "--subject", "Crash on empty input",
        "--body", "Steps to reproduce",
        "-t", "bug,urgent",
        "-t", "cli",
        "--relay", "wss://relay.ngit.dev",
        "--dry-run", "--json",
    ])
iss_plan = json.loads(out.getvalue())
assert iss_plan["dry_run"] is True and iss_plan["kind"] == 1621
assert ["a", atag] in iss_plan["tags"] and ["p", fiatjaf_hex] in iss_plan["tags"]
assert ["subject", "Crash on empty input"] in iss_plan["tags"]
assert ["t", "bug"] in iss_plan["tags"] and ["t", "urgent"] in iss_plan["tags"] and ["t", "cli"] in iss_plan["tags"]
assert iss_plan["content"] == "Steps to reproduce"

# git show prefix matching (exact, 8-char prefix, ambiguous, missing) + timeline summary
ev_a = {"id": "6bef1ad7" + "0" * 56, "kind": 1621, "pubkey": contrib_hex, "created_at": 100, "tags": [["subject", "First"], ["t", "bug"]], "content": "Issue body"}
ev_b = {"id": "6bef1ad7" + "f" * 56, "kind": 1618, "pubkey": contrib_hex, "created_at": 105, "tags": [["subject", "Second"], ["c", "aaa1111"]], "content": "PR body"}
assert nostrctl.resolve_nip34_prefix("6bef1ad7", [ev_a])["id"] == ev_a["id"]
assert nostrctl.resolve_nip34_prefix("6bef1ad70", [ev_a, ev_b])["id"] == ev_a["id"]
for bad_pref, pool in (("6bef1ad7", [ev_a, ev_b]), ("deadbeef", [ev_a]), ("abc", [ev_a])):
    try:
        nostrctl.resolve_nip34_prefix(bad_pref, pool)
        raise AssertionError(f"expected ValueError for prefix {bad_pref}")
    except ValueError:
        pass

related_show = [
    {"id": "d" * 64, "kind": 1111, "pubkey": fiatjaf_hex, "created_at": 110, "tags": [["E", ev_a["id"]]], "content": "Looks good"},
    {"id": "e" * 64, "kind": 1631, "pubkey": maint_hex, "created_at": 120, "tags": [["e", ev_a["id"], "", "root"], ["merge-commit", "deadbeef"]], "content": "Fixed"},
]
shown = nostrctl.summarize_nip34_item(ev_a, related_show, fiatjaf_hex, meta["maintainers"])
assert shown["item"]["status"] == "applied" and shown["body"] == "Issue body"
assert [e["type"] for e in shown["timeline"]] == ["comment", "status"]
assert shown["timeline"][1]["authorized"] is True and shown["timeline"][1]["merge_commit"] == "deadbeef"

# _push_and_verify_grasp + short-SHA tip normalization against a local bare repo
with tempfile.TemporaryDirectory() as src_dir, tempfile.TemporaryDirectory() as bare_dir:
    _sp.run(["git", "init", "--bare", bare_dir], check=True, stdout=_sp.DEVNULL, stderr=_sp.DEVNULL)
    _sp.run(["git", "init", "-b", "main", src_dir], check=True, stdout=_sp.DEVNULL, stderr=_sp.DEVNULL)
    _sp.run(["git", "-C", src_dir, "config", "user.email", "test@example.com"], check=True)
    _sp.run(["git", "-C", src_dir, "config", "user.name", "Test"], check=True)
    with open(os.path.join(src_dir, "file.txt"), "w", encoding="utf-8") as fh:
        fh.write("v1\\n")
    _sp.run(["git", "-C", src_dir, "add", "file.txt"], check=True)
    _sp.run(["git", "-C", src_dir, "commit", "-m", "init"], check=True, stdout=_sp.DEVNULL)
    full_sha = _sp.check_output(["git", "-C", src_dir, "rev-parse", "HEAD"], text=True).strip()
    assert nostrctl._is_hex("0x" + "a" * 62, 64, 64) is False
    assert nostrctl._is_hex("1234_5678", 8, 64) is False
    assert nostrctl._is_hex(" aaaaaaa", 8, 64) is False
    _, norm_tip, _ = nostrctl._resolve_local_git_pr_refs(cwd=src_dir, tip=full_sha[:8], merge_base=full_sha)
    assert norm_tip == full_sha
    _, norm_upper, _ = nostrctl._resolve_local_git_pr_refs(cwd=src_dir, tip="  " + full_sha.upper() + " ", merge_base=full_sha)
    assert norm_upper == full_sha
    push_res, push_ok = nostrctl._push_and_verify_grasp(norm_tip, f"refs/nostr/{pr_id}", [bare_dir], cwd=src_dir)
    assert push_ok is True and len(push_res) == 1 and push_res[0]["verified"] is True

# git show CLI wiring (--json and text) with mocked run_nak
orig_run_nak = nostrctl.run_nak
def _fake_show_nak(args, **_kw):
    if "-d" in args:
        return _sp.CompletedProcess(["nak"] + args, 0, json.dumps(repo_ev) + "\\n", "")
    if "1617" in args and "1621" in args:
        return _sp.CompletedProcess(["nak"] + args, 0, json.dumps(ev_a) + "\\n", "")
    return _sp.CompletedProcess(["nak"] + args, 0, "".join(json.dumps(e) + "\\n" for e in related_show), "")
nostrctl.run_nak = _fake_show_nak
try:
    out_json = io.StringIO()
    with contextlib.redirect_stdout(out_json):
        nostrctl.main(["git", "show", "6bef1ad7", "--repo", atag, "--relay", "wss://relay.ngit.dev", "--json"])
    show_res = json.loads(out_json.getvalue())
    assert show_res["item"]["id"] == ev_a["id"] and show_res["item"]["status"] == "applied"
    out_txt = io.StringIO()
    with contextlib.redirect_stdout(out_txt):
        nostrctl.main(["git", "show", "6bef1ad7", "--repo", atag, "--relay", "wss://relay.ngit.dev"])
    assert "[applied] issue " + ev_a["id"] in out_txt.getvalue()
    assert "Subject: First" in out_txt.getvalue()
finally:
    nostrctl.run_nak = orig_run_nak
`;

  const pyUnit = spawnSync(
    "python3",
    [
      "-B",
      "-c",
      pyUnitScript,
      path.join(rootDir, "skills/ngitscout/scripts"),
      path.join(rootDir, "skills/nostr/scripts"),
    ],
    { encoding: "utf8" },
  );
  assert.equal(pyUnit.status, 0, pyUnit.stderr || pyUnit.stdout);
});
