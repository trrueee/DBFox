// Exact release-owned names only. Skill selection neither grants a filesystem
// capability to the model nor loads user/workspace packages or extensions.
import { copyFileSync, mkdirSync, statSync } from "node:fs";
import { join } from "node:path";

export const reviewedSkills = Object.freeze([
  "commerce-analysis", "commerce-modeling", "commerce-review",
  "commerce-diagnostics", "commerce-quality",
]);

export function prepareSkill(prompt, enabled, cwd) {
  if (!enabled || !prompt.startsWith("/skill:")) return null;
  // Pi 1.10.0 takes the name up to the first literal space.
  const name = prompt.slice(7).split(" ", 1)[0];
  if (!reviewedSkills.includes(name)) return null;
  const source = new URL(
    `../../dlcs/dbfox_data/backend/commerce/skills/${name}/SKILL.md`, import.meta.url);
  if (statSync(source).size > 16_384) throw new Error("Skill exceeds byte budget");
  const directory = join(cwd, "skills", name);
  mkdirSync(directory, { recursive: true, mode: 0o700 });
  const file = join(directory, "SKILL.md");
  copyFileSync(source, file);
  return { name, directory, file };
}

export function redactSkillPaths(text, skill) {
  if (typeof text !== "string" || !text.startsWith(`<skill name="${skill.name}"`)) return text;
  return text.replaceAll(skill.file, `skills/${skill.name}/SKILL.md`)
    .replaceAll(skill.directory, `skills/${skill.name}`);
}
