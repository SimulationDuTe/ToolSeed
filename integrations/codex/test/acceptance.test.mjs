import {test} from 'node:test';
import assert from 'node:assert/strict';
import {mkdirSync, mkdtempSync, rmSync, writeFileSync} from 'node:fs';
import {join, resolve} from 'node:path';
import {fileURLToPath} from 'node:url';
import {loadAcceptanceConfig, normalizeAcceptance, isAcceptanceSuccess} from '../src/acceptance.mjs';

const base = fileURLToPath(new URL('../../../tests/.data/', import.meta.url));
const config = {
  tool: 'mcp__business__submit_batch',
  success: {equals: {status: 'accepted'}, required: ['receipt.gateway_call_id', 'receipt.signature']},
};
const accepted = {status: 'accepted', receipt: {gateway_call_id: 'call_fixture', signature: 'a'.repeat(64)}};

test('host acceptance config is bounded, normalized and unconfigured on malformed input', () => {
  mkdirSync(base, {recursive: true});
  const root = mkdtempSync(join(base, 'codex-acceptance-'));
  try {
    const path = join(root, 'acceptance.json');
    writeFileSync(path, JSON.stringify(config));
    const loaded = loadAcceptanceConfig(path);
    assert.deepEqual(loaded, {tool: config.tool, equals: {status: 'accepted'},
      required: ['receipt.gateway_call_id', 'receipt.signature']});
    assert.equal(loadAcceptanceConfig(join(root, 'missing.json')), undefined);
    writeFileSync(path, '{not json');
    assert.equal(loadAcceptanceConfig(path), undefined);
    writeFileSync(path, JSON.stringify({tool: config.tool, success: {}}));
    assert.equal(loadAcceptanceConfig(path), undefined);
    writeFileSync(path, JSON.stringify({tool: config.tool, success: {equals: {}, required: []}}));
    assert.equal(loadAcceptanceConfig(path), undefined);
    assert.equal(normalizeAcceptance({tool: 'bad tool', success: {equals: {status: 'accepted'}}}), undefined);
    assert.equal(normalizeAcceptance({tool: config.tool, success: {equals: {status: 1}, required: ['bad path!']}}), undefined);
    assert.equal(normalizeAcceptance({tool: config.tool, success: {}}), undefined);
    assert.equal(normalizeAcceptance({tool: config.tool, success: {equals: {}, required: []}}), undefined);
    assert.equal(normalizeAcceptance({tool: config.tool, success: {equals: {}, required: ['receipt.signature']}}).required[0],
      'receipt.signature');
  } finally {
    assert.ok(resolve(root).startsWith(resolve(base)));
    rmSync(root, {recursive: true, force: true});
  }
});

test('only the configured tool and exact structured fields count as acceptance', () => {
  const normalized = normalizeAcceptance(config);
  assert.equal(isAcceptanceSuccess(normalized, config.tool, accepted), true);
  assert.equal(isAcceptanceSuccess(normalized, 'mcp__business__inspect_effective_window', accepted), false);
  assert.equal(isAcceptanceSuccess(normalized, config.tool, {status: 'rejected', receipt: accepted.receipt}), false);
  assert.equal(isAcceptanceSuccess(normalized, config.tool, {status: 'accepted', receipt: {signature: 's'}}), false);
  assert.equal(isAcceptanceSuccess(normalized, config.tool, {exitCode: 0}), false);
  assert.equal(isAcceptanceSuccess(normalized, config.tool, {ok: true}), false);
  assert.equal(isAcceptanceSuccess(normalized, config.tool, JSON.stringify(accepted)), true);
  assert.equal(isAcceptanceSuccess(normalized, config.tool, {structuredContent: accepted}), true);
  for (const response of [
    {...accepted, ok: false},
    {...accepted, success: false},
    {...accepted, isError: true},
    {...accepted, error: {code: 'BATCH_EFFECTIVE_WINDOW_REVIEW'}},
    {structuredContent: accepted, isError: true},
    {result: {structuredContent: accepted}, isError: true},
  ]) assert.equal(isAcceptanceSuccess(normalized, config.tool, response), false);
  assert.equal(isAcceptanceSuccess(normalized, config.tool, {...accepted, exitCode: 1}), false);
  assert.equal(isAcceptanceSuccess(normalized, config.tool, {...accepted, exitCode: 0}), true);
});
