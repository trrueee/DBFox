import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, readFileSync, readdirSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { prepareSkill, redactSkillPaths, reviewedSkills } from '../../engine/pi_host/curated_skills.mjs';

test('only an explicitly requested, bundled Skill is provisioned', () => {
  const dir = mkdtempSync(join(tmpdir(), 'dbfox-pi-skill-test-'));
  try {
    for (const request of ['/skill:../../.config', '/skill:not-present', 'Analyze commerce', '/skill:commerce-analysis\nextra']) {
      assert.equal(prepareSkill(request, true, dir), null);
    }
    assert.equal(prepareSkill('/skill:commerce-analysis request', false, dir), null);
    assert.deepEqual(readdirSync(dir), []);
    assert.deepEqual([...reviewedSkills].sort(), [
      "commerce-analysis", "commerce-diagnostics", "commerce-modeling", "commerce-quality", "commerce-review",
    ]);
    for (const name of reviewedSkills) {
      const skill = prepareSkill('/skill:' + name + ' 明确目标', true, dir);
      assert.match(readFileSync(skill.file, 'utf8'), new RegExp('^---[\\s\\S]*name: ' + name));
      const native = '<skill name="' + name + '" location="' + skill.file + '">\nReferences are relative to ' +
        skill.directory + '.\n</skill>';
      const sanitized = redactSkillPaths(native, skill);
      assert.match(sanitized, /location="skills\//);
      assert(!sanitized.includes(dir));
      assert.equal(redactSkillPaths('normal user message ' + dir, skill), 'normal user message ' + dir);
    }
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});
