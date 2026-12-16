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

rows, loaded = ngitscout.search_nostr(["nostr"], limit=5)
assert loaded >= 5000, f"expected >=5000 corpus rows, got {loaded}"
assert len(rows) == 5

# ngitscout nostr truncation hint must reference --limit, not --max-rows
out, err = io.StringIO(), io.StringIO()
with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
    ngitscout.main(["nostr", "nostr", "-n", "2"])
assert "--limit" in err.getvalue() and "--max-rows" not in err.getvalue()

# ngitscout fresh cache must live under XDG_CACHE_HOME, never inside SKILL_DIR
with tempfile.TemporaryDirectory() as tmpdir:
    old_cache = os.environ.get("XDG_CACHE_HOME")
    os.environ["XDG_CACHE_HOME"] = tmpdir
    try:
        fc = ngitscout._fresh_cache_path()
        assert fc.startswith(tmpdir), f"expected fresh cache under XDG_CACHE_HOME, got {fc}"
        assert not fc.startswith(ngitscout.SKILL_DIR)
    finally:
        if old_cache is None:
            os.environ.pop("XDG_CACHE_HOME", None)
        else:
            os.environ["XDG_CACHE_HOME"] = old_cache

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
            nostrctl.main(["identity", "init", "--generate", "--dry-run", "--json"])
        id_plan = json.loads(out.getvalue())
        assert id_plan["dry_run"] is True and id_plan["mode"] == "generated"
    finally:
        if old_xdg is None:
            os.environ.pop("XDG_CONFIG_HOME", None)
        else:
            os.environ["XDG_CONFIG_HOME"] = old_xdg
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
