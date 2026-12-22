// OpenCode V1 + V2 plugin entrypoint for nostr-agent (zero external dependencies).
// Registers root skills/ and a command per skill.

import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const pluginDir = path.dirname(fileURLToPath(import.meta.url));
const sharedSkillsDir = path.resolve(pluginDir, "../../skills");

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

async function setup(ctx) {
  const skills = loadSkills();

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
}

async function server() {
  const skillCommands = {};
  for (const skill of loadSkills()) {
    skillCommands[skill.name] = {
      template: `Load and execute the \`${skill.name}\` skill.\n\n$ARGUMENTS`,
      ...(skill.description ? { description: skill.description } : {}),
    };
  }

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
  };
}

export const nostrAgentPlugin = {
  id: "nostr-agent",
  setup,
  server,
};

export default nostrAgentPlugin;
