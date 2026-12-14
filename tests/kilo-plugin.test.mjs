import assert from 'node:assert/strict';
import test from 'node:test';
import { LaiCompaction } from '../kilo-compaction.mjs';

const hooks = await LaiCompaction({});
const transform = hooks['experimental.chat.system.transform'];

test('LAI keeps existing instructions and adds native tool guidance once', async () => {
  const input = {model:{providerID:'lai'}};
  const output = {system:['Original instructions']};
  await transform(input, output);
  await transform(input, output);
  assert.equal(output.system.length, 2);
  assert.equal(output.system[0], 'Original instructions');
  assert.match(output.system[1], /Reply in English unless the user explicitly requests another language/);
  for (const tool of ['glob', 'grep', 'read']) assert.ok(output.system[1].includes(tool));
  assert.match(output.system[1], /Never switch tools to bypass a denial/);
});

test('LAI compaction always requests English while preserving supplied context', async () => {
  for (const providerID of ['lai', 'other']) {
    const client = {session:{get:async () => ({data:{model:{providerID}}})}};
    const plugin = await LaiCompaction({client});
    const output = {context:['Prior note'], prompt:'Original'};
    await plugin['experimental.session.compacting']({sessionID:'test'}, output);
    if (providerID === 'lai') {
      assert.match(output.prompt, /English only/);
      assert.match(output.prompt, /Maximum 180 words/);
      assert.ok(output.prompt.endsWith('Prior note'));
    } else assert.equal(output.prompt, 'Original');
  }
});

test('other providers and unknown models keep their own instructions', async () => {
  const output = {system:['Original instructions']};
  await transform({model:{providerID:'other'}}, output);
  await transform({}, output);
  assert.deepEqual(output.system, ['Original instructions']);
});
