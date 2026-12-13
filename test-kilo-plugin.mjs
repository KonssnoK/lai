import assert from 'node:assert/strict';
import test from 'node:test';
import { LaiCompaction } from './kilo-compaction.mjs';

const hooks = await LaiCompaction({});
const transform = hooks['experimental.chat.system.transform'];

test('LAI keeps existing instructions and adds native tool guidance once', async () => {
  const input = {model:{providerID:'lai'}};
  const output = {system:['Original instructions']};
  await transform(input, output);
  await transform(input, output);
  assert.equal(output.system.length, 2);
  assert.equal(output.system[0], 'Original instructions');
  for (const tool of ['glob', 'grep', 'read']) assert.ok(output.system[1].includes(tool));
  assert.match(output.system[1], /Never switch tools to bypass a denial/);
});

test('other providers and unknown models keep their own instructions', async () => {
  const output = {system:['Original instructions']};
  await transform({model:{providerID:'other'}}, output);
  await transform({}, output);
  assert.deepEqual(output.system, ['Original instructions']);
});
