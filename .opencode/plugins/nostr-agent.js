// OpenCode V1 + V2 plugin entrypoint for nostr-agent (zero external dependencies).
// Loads root skills/ and injects Nostr rules into top-level sessions.

import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const pluginDir = path.dirname(fileURLToPath(import.meta.url));
const sharedSkillsDir = path.resolve(pluginDir, "../../skills");
const coreRulesPath = path.resolve(pluginDir, "../../rules/AGENTS.md");
const harnessRulesPath = path.resolve(pluginDir, "../../harnesses/opencode/AGENTS.md");
const RULES_MARKER = "# Nostr Agent Rules";
const CHILD_SESSION_CACHE_MAX = 512;

let cachedRules;

function parseFrontmatter(content) {
  const match = content.match(/^---\r?\n([\s\S]*?)\r?\n---/);
  if (!match) return null;
  const fields = {};
  const lines = match[1].split(/\r?\n/);
  for (let i = 0; i < lines.length; i++) {
    const pair = lines[i].match(/^([A-Za-z][\w-]*):\s*(.*)$/);
    if (!pair) continue;
    const key = pair[1];
    let val = pair[2].trim();
    if (val === ">" || val === ">-" || val === "|" || val === "|-") {
      const folded = [];
      while (i + 1 < lines.length && /^[ \t]+/.test(lines[i + 1])) {
        folded.push(lines[++i].trim());
      }
      val = folded.join(" ");
    } else if (
      val.length >= 2 &&
      ((val[0] === '"' && val.at(-1) === '"') || (val[0] === "'" && val.at(-1) === "'"))
    ) {
      val = val.slice(1, -1);
    }
    fields[key] = val;
  }
  return { fields, body: content.slice(match[0].length).replace(/^\r?\n/, "") };
}

export function loadSkills() {
  let entries;
  try {
    entries = fs.readdirSync(sharedSkillsDir).sort();
  } catch {
    return [];
  }
  const skills = [];
  for (const entry of entries) {
    const skillPath = path.join(sharedSkillsDir, entry, "SKILL.md");
    let content;
    try {
      content = fs.readFileSync(skillPath, "utf8");
    } catch {
      continue;
    }
    const parsed = parseFrontmatter(content);
    if (!parsed || !parsed.fields.name) continue;
    skills.push({
      id: entry,
      name: parsed.fields.name,
      description: parsed.fields.description || "",
      path: skillPath,
      content: parsed.body,
    });
  }
  return skills;
}

export function loadRules() {
  if (cachedRules !== undefined) return cachedRules;
  try {
    const core = fs.readFileSync(coreRulesPath, "utf8").trim();
    const mapping = fs.readFileSync(harnessRulesPath, "utf8").trim();
    cachedRules = [core, mapping].filter(Boolean).join("\n\n") || null;
  } catch {
    cachedRules = null;
  }
  return cachedRules;
}

function createChildSessionChecker(fetchSession) {
  const cache = new Map();

  return async function isChildSession(sessionID) {
    if (!sessionID || typeof fetchSession !== "function") return false;
    if (cache.has(sessionID)) return cache.get(sessionID);

    let isChild = false;
    try {
      const result = await fetchSession(sessionID);
      if (!result || typeof result !== "object" || Array.isArray(result) || result.error != null) {
        return false;
      }
      const record = result.data && typeof result.data === "object" ? result.data : result;
      isChild = Boolean(record.parentID);
    } catch {
      return false;
    }

    if (cache.size >= CHILD_SESSION_CACHE_MAX) {
      const oldest = cache.keys().next().value;
      if (oldest !== undefined) cache.delete(oldest);
    }
    cache.set(sessionID, isChild);
    return isChild;
  };
}

function alreadyHasRules(systemEntries) {
  return systemEntries.some((entry) => {
    const text = typeof entry === "string" ? entry : entry?.text;
    return typeof text === "string" && text.includes(RULES_MARKER);
  });
}

async function setup(ctx) {
  const skills = loadSkills();
  const rules = loadRules();

  await ctx.skill.transform((editor) => {
    for (const skill of skills) {
      const record = { id: skill.id, name: skill.name, path: skill.path, content: skill.content };
      if (skill.description) record.description = skill.description;
      editor.add(record);
    }
  });

  await ctx.command.transform((editor) => {
    for (const skill of skills) {
      editor.add({
        name: skill.name,
        description: skill.description,
        execute: async ({ sessionID, prompt, delivery }) => {
          const extra = prompt?.text ? `\n\n${prompt.text}` : "";
          await ctx.session.prompt({
            ...prompt,
            sessionID,
            text: `Load and execute the \`${skill.name}\` skill.${extra}`,
            delivery,
          });
        },
      });
    }
  });

  if (rules && typeof ctx.session?.hook === "function") {
    const isChildSession = createChildSessionChecker(
      typeof ctx.session?.get === "function" ? (id) => ctx.session.get(id) : null,
    );
    const injectRules = async (event) => {
      if (!event || !Array.isArray(event.system)) return;
      if (alreadyHasRules(event.system)) return;
      if (await isChildSession(event.sessionID)) return;
      event.system.push({ type: "text", text: rules });
    };
    await ctx.session.hook("context", injectRules);
    await ctx.session.hook("compaction", injectRules);
  }
}

async function server({ client } = {}) {
  const skillCommands = {};
  for (const skill of loadSkills()) {
    skillCommands[skill.name] = {
      template: `Load and execute the \`${skill.name}\` skill.\n\n$ARGUMENTS`,
      ...(skill.description ? { description: skill.description } : {}),
    };
  }
  const rules = loadRules();
  const isChildSession = createChildSessionChecker(
    typeof client?.session?.get === "function"
      ? (id) => client.session.get({ path: { id } })
      : null,
  );

  return {
    config: async (config) => {
      config.skills = config.skills || {};
      config.skills.paths = config.skills.paths || [];
      if (!config.skills.paths.includes(sharedSkillsDir)) {
        config.skills.paths.push(sharedSkillsDir);
      }
      config.command = config.command || {};
      for (const [name, cmd] of Object.entries(skillCommands)) {
        if (!(name in config.command)) config.command[name] = cmd;
      }
    },

    "experimental.chat.system.transform": async (input, output) => {
      if (!rules || !output || !Array.isArray(output.system)) return;
      if (alreadyHasRules(output.system)) return;
      if (await isChildSession(input?.sessionID)) return;
      if (output.system.length > 0) {
        output.system[output.system.length - 1] += "\n\n" + rules;
      } else {
        output.system.push(rules);
      }
    },
  };
}

export const nostrAgentPlugin = {
  id: "nostr-agent",
  setup,
  server,
};

export default nostrAgentPlugin;
