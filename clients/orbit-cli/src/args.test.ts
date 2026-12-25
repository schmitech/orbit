import assert from 'node:assert/strict';
import { test } from 'node:test';
import { ArgsError, parseArgs } from './args.ts';
import { listEfforts } from './models.ts';

test('--effort takes a value', () => {
  const args = parseArgs(['--model', 'claude', '--effort', 'high', 'hi']);
  assert.equal(args.effort, 'high');
  assert.equal(args.model, 'claude');
  assert.deepEqual(args.positional, ['hi']);
});

test('--effort is optional', () => {
  assert.equal(parseArgs(['hi']).effort, undefined);
});

test('--effort without a value is rejected', () => {
  assert.throws(() => parseArgs(['--effort']), ArgsError);
  assert.throws(() => parseArgs(['--effort', '--model', 'claude']), ArgsError);
  assert.throws(() => parseArgs(['--model', '--effort', 'high']), ArgsError);
});

test('listEfforts resolves the levels of the current or default model', async () => {
  const efforts = (response: object, model?: string) =>
    listEfforts({ getAdapterModels: async () => response } as never, 'chat', undefined, model);
  const claude = { name: 'claude', allowed_efforts: ['low', 'high'] };

  assert.deepEqual(await efforts({ has_restrictions: true, models: [claude] }, 'claude'), ['low', 'high']);
  // The first listed model isn't necessarily the default one
  assert.deepEqual(await efforts({ has_restrictions: true, models: [claude] }), []);
  assert.deepEqual(await efforts({ has_restrictions: true, allowed_efforts: ['low'], models: [claude] }), ['low']);
  assert.deepEqual(await efforts({ has_restrictions: false, models: [claude] }), ['low', 'high']);
});
