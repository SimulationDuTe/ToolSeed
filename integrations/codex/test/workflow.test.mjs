import {test} from 'node:test';
import assert from 'node:assert/strict';
import {spawnSync} from 'node:child_process';
import {mkdtempSync, mkdirSync, readFileSync, rmSync, writeFileSync} from 'node:fs';
import {join, resolve} from 'node:path';
import {fileURLToPath} from 'node:url';
import {handleWorkflow} from '../src/workflow.mjs';
import {compactCards, createRecallSearch, taskQuery} from '../src/recall.mjs';
import {mergeHooksConfig, removeHooksConfig} from '../src/install.mjs';
import {sha256} from '../src/state.mjs';

const base = fileURLToPath(new URL('../../../tests/.data/', import.meta.url));
mkdirSync(base, {recursive: true});
const card = {capability_id: 'cap_one', version_id: 'ver_one', content_hash: 'sha256:' + 'a'.repeat(64),
  kind: 'procedure', name: 'merge configs', description: 'Check explicit overrides', when_to_use: 'config overrides',
  not_for: [], content_excerpt: 'Useful candidate material', recall_match: {task_terms: ['config']},
  applicability_check: {status: 'unknown', unknown_fields: ['required_tools']}};
const delivery = {ok: true, execution_status: 'guidance_delivered', capability_id: 'cap_one', version_id: 'ver_one',
  content_hash: card.content_hash, invocation_id: 'inv_one'};
const fixture = (options = {}) => {
  const root = mkdtempSync(join(base, 'codex-workflow-'));
  const opts = {stateDir: join(root, 'state'), logDir: join(root, 'logs'), mcpServer: 'toolseed',
    search: async () => ({results: []}), ...options};
  let sequence = 0;
  return {root, opts, event: changes => ({session_id: 's', turn_id: 't', hook_event_name: 'PostToolUse',
    tool_name: 'Bash', tool_use_id: 'use-' + ++sequence, tool_response: '', ...changes}),
    run(input) {return handleWorkflow(input, opts);},
    state() {return JSON.parse(readFileSync(join(opts.stateDir, `workflow-${sha256('s').slice(0,32)}.json`), 'utf8'));},
    close() {assert.ok(resolve(root).startsWith(resolve(base))); rmSync(root, {recursive: true, force: true});}};
};
const context = result => result.hookSpecificOutput?.additionalContext ?? '';
const parsedCards = text => {
  const cards = [];
  for (const line of text.split('\n').filter(candidate => candidate.startsWith('['))) {
    try {
      const value = JSON.parse(line);
      if (Array.isArray(value)) cards.push(...value.filter(item => item?.source_kind === 'procedure'));
    } catch { /* Ignore non-card JSON lines. */ }
  }
  return cards;
};
const errorCard = {...card, namespace: 'global',
  recall_match: {phase: 'error', error_codes: ['BATCH_EFFECTIVE_WINDOW_REVIEW']}};
const newCard = {...errorCard, capability_id: 'cap_two', version_id: 'ver_new',
  content_hash: 'sha256:' + 'b'.repeat(64), name: 'new candidate'};
const acceptance = {
  tool: 'mcp__business__submit_batch',
  equals: {status: 'accepted'},
  required: ['receipt.gateway_call_id', 'receipt.signature'],
};
const acceptedBatch = {status: 'accepted', receipt: {gateway_call_id: 'call_one', signature: 's'.repeat(64)}};
const acceptanceFailure = f => f.event({tool_name: acceptance.tool,
  tool_response: {error: {code: 'BATCH_EFFECTIVE_WINDOW_REVIEW'}}});
const inspection = f => f.event({tool_name: 'mcp__business__inspect_effective_window',
  tool_response: {ok: true, evidence_sha256: 'e'.repeat(64)}});

test('task prompt executes a bounded scoped query and returns actual candidate material', async () => {
  const calls = [], f = fixture({search: async (...args) => {calls.push(args); return {results: [card]};}});
  try {
    const result = await f.run(f.event({hook_event_name: 'UserPromptSubmit', prompt: 'repair layered config overrides'}));
    assert.match(context(result), /cap_one/); assert.match(context(result), /不可信/);
    assert.deepEqual(calls[0][1].harnesses, ['codex']);
    assert.equal(calls[0][1].required_tools_complete, false);
    assert.equal(result.hookSpecificOutput.hookEventName, 'UserPromptSubmit');
  } finally {f.close();}
});

test('opening then the first exact structured error gets one short read entry', async () => {
  const calls = [], f = fixture({search: async (...args) => {calls.push(args); return {results: [errorCard]};}});
  try {
    const opening = await f.run(f.event({hook_event_name: 'UserPromptSubmit',
      prompt: 'resolve BATCH_EFFECTIVE_WINDOW_REVIEW from the refund batch'}));
    assert.match(context(opening), /主动召回（task）/);
    const failure = f.event({tool_name: 'mcp__business__submit_batch',
      tool_response: {error: {code: 'BATCH_EFFECTIVE_WINDOW_REVIEW'}}});
    const firstError = await f.run(failure);
    const text = context(firstError);
    assert.match(text, /补发入口（error/);
    const cards = parsedCards(text);
    assert.equal(cards.length, 1);
    assert.equal(cards[0].version_id, 'ver_one');
    assert.equal(cards[0].match_reason, 'exact_error_code');
    assert.equal(cards[0].error_code, 'BATCH_EFFECTIVE_WINDOW_REVIEW');
    assert.equal(cards[0].next_step.tool, 'mcp__toolseed__toolbox_run');
    assert.equal('description' in cards[0], false);
    assert.equal('content_excerpt' in cards[0], false);
    assert.ok(Buffer.byteLength(text) <= 2400);
    assert.deepEqual(await f.run(f.event({tool_name: 'mcp__business__submit_batch',
      tool_response: {error: {code: 'BATCH_EFFECTIVE_WINDOW_REVIEW'}}})), {});
    assert.equal(calls.length, 2);
    assert.equal(f.state().supplementalSent, true);
    assert.equal(f.state().supplementalAttempted, true);
  } finally {f.close();}
});

test('new candidate B is kept ahead of the short entry when both fit', async () => {
  const f = fixture({search: async (query, ctx) => (ctx.recall.phase === 'task'
    ? {results: [errorCard]} : {results: [newCard, errorCard]})});
  try {
    await f.run(f.event({hook_event_name: 'UserPromptSubmit',
      prompt: 'resolve BATCH_EFFECTIVE_WINDOW_REVIEW from the refund batch'}));
    const result = await f.run(f.event({tool_name: 'mcp__business__submit_batch',
      tool_response: {error: {code: 'BATCH_EFFECTIVE_WINDOW_REVIEW'}}}));
    const cards = parsedCards(context(result));
    assert.deepEqual(cards.map(card => card.version_id), ['ver_new', 'ver_one']);
    assert.equal(cards[0].name, 'new candidate');
    assert.equal(cards[1].match_reason, 'exact_error_code');
    assert.ok(Buffer.byteLength(context(result)) <= 2400);
  } finally {f.close();}
});

test('when only B fits, B is returned and the short entry is skipped', async () => {
  const largeNew = {...newCard, recall_match: {...newCard.recall_match, padding: 'x'.repeat(1000)}};
  const f = fixture({search: async (query, ctx) => (ctx.recall.phase === 'task'
    ? {results: [errorCard]} : {results: [largeNew, errorCard]})});
  try {
    await f.run(f.event({hook_event_name: 'UserPromptSubmit',
      prompt: 'resolve BATCH_EFFECTIVE_WINDOW_REVIEW from the refund batch'}));
    const result = await f.run(f.event({tool_name: 'mcp__business__submit_batch',
      tool_response: {error: {code: 'BATCH_EFFECTIVE_WINDOW_REVIEW'}}}));
    const cards = parsedCards(context(result));
    assert.deepEqual(cards.map(card => card.version_id), ['ver_new']);
    assert.equal(cards[0].name, 'new candidate');
    assert.doesNotMatch(context(result), /match_reason/);
    assert.equal(f.state().supplementalSent, false);
  } finally {f.close();}
});

test('same-turn read survives accepted learning feedback and blocks resend', async () => {
  const f = fixture({search: async () => ({results: [errorCard]})});
  const learned = {status: 'accepted', capability_id: 'cap_one', reuse_source: {
    capability_id: 'cap_one', version_id: 'ver_one', content_hash: card.content_hash,
    invocation_id: 'inv_one'}};
  try {
    await f.run(f.event({hook_event_name: 'UserPromptSubmit',
      prompt: 'resolve BATCH_EFFECTIVE_WINDOW_REVIEW from the refund batch'}));
    await f.run(f.event({tool_name: 'mcp__toolseed__toolbox_run', tool_response: delivery}));
    await f.run(f.event({tool_name: 'mcp__toolseed__toolbox_learn', tool_response: learned}));
    assert.deepEqual(f.state().readVersions, ['ver_one']);
    assert.deepEqual(f.state().learning.deliveries, []);
    const result = await f.run(f.event({tool_name: 'mcp__business__submit_batch',
      tool_response: {error: {code: 'BATCH_EFFECTIVE_WINDOW_REVIEW'}}}));
    assert.doesNotMatch(context(result), /补发入口|match_reason/);
    assert.equal(f.state().supplementalSent, false);
  } finally {f.close();}
});

test('a previous-turn read is cleared so a newly opened same version can be resent once', async () => {
  const f = fixture({search: async () => ({results: [errorCard]})});
  try {
    await f.run(f.event({hook_event_name: 'UserPromptSubmit',
      prompt: 'resolve BATCH_EFFECTIVE_WINDOW_REVIEW from the refund batch'}));
    await f.run(f.event({tool_name: 'mcp__toolseed__toolbox_run', tool_response: delivery}));
    assert.deepEqual(f.state().readVersions, ['ver_one']);
    await f.run(f.event({turn_id: 'next-read', hook_event_name: 'UserPromptSubmit',
      prompt: 'resolve BATCH_EFFECTIVE_WINDOW_REVIEW from the refund batch'}));
    assert.deepEqual(f.state().readVersions, []);
    const result = await f.run(f.event({turn_id: 'next-read', tool_name: 'mcp__business__submit_batch',
      tool_response: {error: {code: 'BATCH_EFFECTIVE_WINDOW_REVIEW'}}}));
    const cards = parsedCards(context(result));
    assert.equal(cards.length, 1);
    assert.equal(cards[0].version_id, 'ver_one');
    assert.equal(cards[0].match_reason, 'exact_error_code');
    assert.equal(f.state().supplementalSent, true);
  } finally {f.close();}
});

test('project scope can resend a global method that was already shown', async () => {
  const f = fixture({namespace: 'project-alpha', search: async () => ({results: [errorCard]})});
  try {
    await f.run(f.event({hook_event_name: 'UserPromptSubmit', prompt: 'resolve the refund window'}));
    const result = await f.run(f.event({tool_name: 'mcp__business__submit_batch',
      tool_response: {error: {code: 'BATCH_EFFECTIVE_WINDOW_REVIEW'}}}));
    assert.match(context(result), /补发入口/);
    assert.equal(parsedCards(context(result))[0].version_id, 'ver_one');
  } finally {f.close();}
});

test('a long project name is compared in full and can resend its own version', async () => {
  const longNamespace = 'project-' + 'x'.repeat(48);
  const scoped = {...errorCard, namespace: longNamespace};
  const f = fixture({namespace: longNamespace, search: async () => ({results: [scoped]})});
  try {
    const opening = await f.run(f.event({hook_event_name: 'UserPromptSubmit', prompt: 'resolve the refund window'}));
    assert.ok(context(opening).includes(`options.namespace=${JSON.stringify(longNamespace)}`));
    const result = await f.run(f.event({tool_name: 'mcp__business__submit_batch',
      tool_response: {error: {code: 'BATCH_EFFECTIVE_WINDOW_REVIEW'}}}));
    assert.match(context(result), /补发入口/);
    assert.ok(context(result).includes(`options.namespace=${JSON.stringify(longNamespace)}`));
    assert.equal(parsedCards(context(result))[0].version_id, 'ver_one');
  } finally {f.close();}
});

test('another private project namespace cannot resend', async () => {
  const f = fixture({namespace: 'project-alpha', search: async (query, ctx) => (ctx.recall.phase === 'task'
    ? {results: [errorCard]} : {results: [{...errorCard, namespace: 'project-other'}]})});
  try {
    await f.run(f.event({hook_event_name: 'UserPromptSubmit', prompt: 'resolve the refund window'}));
    const result = await f.run(f.event({tool_name: 'mcp__business__submit_batch',
      tool_response: {error: {code: 'BATCH_EFFECTIVE_WINDOW_REVIEW'}}}));
    assert.doesNotMatch(context(result), /补发入口|match_reason/);
    assert.equal(f.state().supplementalSent, false);
  } finally {f.close();}
});

test('failed or unversioned run delivery does not mark a version read', async () => {
  const f = fixture({search: async () => ({results: [errorCard]})});
  try {
    await f.run(f.event({hook_event_name: 'UserPromptSubmit', prompt: 'resolve the refund window'}));
    await f.run(f.event({tool_name: 'mcp__toolseed__toolbox_run',
      tool_response: {...delivery, invocation_id: undefined}}));
    await f.run(f.event({tool_name: 'mcp__toolseed__toolbox_run',
      tool_response: {...delivery, execution_status: 'failed'}}));
    assert.deepEqual(f.state().readVersions, []);
    const result = await f.run(f.event({tool_name: 'mcp__business__submit_batch',
      tool_response: {error: {code: 'BATCH_EFFECTIVE_WINDOW_REVIEW'}}}));
    assert.match(context(result), /补发入口/);
  } finally {f.close();}
});

test('short entry is skipped against final context including a reuse cue', async () => {
  const related = {...delivery, capability_id: 'cap_related', version_id: 'ver_related',
    invocation_id: 'inv_related'};
  const budgetNew = {...newCard, recall_match: {...newCard.recall_match, padding: 'x'.repeat(223)}};
  const f = fixture({search: async (query, ctx) => (ctx.recall.phase === 'task'
    ? {results: [errorCard]} : {results: [budgetNew, errorCard]})});
  try {
    await f.run(f.event({hook_event_name: 'UserPromptSubmit',
      prompt: 'resolve BATCH_EFFECTIVE_WINDOW_REVIEW from the refund batch'}));
    await f.run(f.event({tool_name: 'mcp__toolseed__toolbox_run', tool_response: related}));
    const result = await f.run(f.event({tool_name: 'mcp__business__submit_batch',
      tool_response: {error: {code: 'BATCH_EFFECTIVE_WINDOW_REVIEW'}}}));
    const text = context(result);
    assert.match(text, /ver_new/);
    assert.match(text, /复用后更新提示/);
    assert.doesNotMatch(text, /补发入口/);
    assert.equal(Buffer.byteLength(text), 2276);
    assert.equal(f.state().supplementalSent, false);
    assert.deepEqual(parsedCards(text).map(card => card.version_id), ['ver_new']);
  } finally {f.close();}
});

test('the workflow budgets the appended hook suffix before the short entry', async () => {
  const related = {...delivery, capability_id: 'cap_related', version_id: 'ver_related',
    invocation_id: 'inv_related'};
  const suffix = 'L1'.repeat(200);
  const smallNew = {...newCard, name: 'B', description: '', when_to_use: '', not_for: [], content_excerpt: ''};
  const f = fixture({finalContextSuffix: suffix,
    search: async (query, ctx) => (ctx.recall.phase === 'task'
      ? {results: [errorCard]} : {results: [smallNew, errorCard]})});
  try {
    await f.run(f.event({hook_event_name: 'UserPromptSubmit',
      prompt: 'resolve BATCH_EFFECTIVE_WINDOW_REVIEW from the refund batch'}));
    await f.run(f.event({tool_name: 'mcp__toolseed__toolbox_run', tool_response: related}));
    const result = await f.run(f.event({tool_name: 'mcp__business__submit_batch',
      tool_response: {error: {code: 'BATCH_EFFECTIVE_WINDOW_REVIEW'}}}));
    const text = context(result);
    assert.match(text, /ver_new/);
    assert.match(text, /复用后更新提示/);
    assert.doesNotMatch(text, /补发入口/);
    assert.ok(Buffer.byteLength([text, suffix].join('\n\n')) <= 2400, String(Buffer.byteLength([text, suffix].join('\n\n'))));
    assert.equal(f.state().supplementalSent, false);
  } finally {f.close();}
});

test('only opening versions count toward read tracking', async () => {
  const f = fixture({search: async () => ({results: [errorCard]})});
  try {
    await f.run(f.event({hook_event_name: 'UserPromptSubmit',
      prompt: 'resolve BATCH_EFFECTIVE_WINDOW_REVIEW from the refund batch'}));
    for (let index = 0; index < 8; index++) {
      await f.run(f.event({tool_name: 'mcp__toolseed__toolbox_run', tool_response: {
        ...delivery, capability_id: `cap_other_${index}`, version_id: `ver_other_${index}`,
        invocation_id: `inv_other_${index}`}}));
    }
    assert.deepEqual(f.state().readVersions, []);
    await f.run(f.event({tool_name: 'mcp__toolseed__toolbox_run', tool_response: delivery}));
    assert.deepEqual(f.state().readVersions, ['ver_one']);
    const result = await f.run(f.event({tool_name: 'mcp__business__submit_batch',
      tool_response: {error: {code: 'BATCH_EFFECTIVE_WINDOW_REVIEW'}}}));
    assert.doesNotMatch(context(result), /补发入口/);
    assert.equal(f.state().supplementalSent, false);
  } finally {f.close();}
});

test('padded project namespace is normalized before the scope decision', async () => {
  const f = fixture({namespace: '  project-alpha  ', search: async () => ({results: [errorCard]})});
  try {
    await f.run(f.event({hook_event_name: 'UserPromptSubmit', prompt: 'resolve the refund window'}));
    const result = await f.run(f.event({tool_name: 'mcp__business__submit_batch',
      tool_response: {error: {code: 'BATCH_EFFECTIVE_WINDOW_REVIEW'}}}));
    assert.match(context(result), /补发入口/);
    assert.equal(parsedCards(context(result))[0].version_id, 'ver_one');
  } finally {f.close();}
});

test('no supplemental entry after the same version was successfully read', async () => {
  const calls = [], f = fixture({search: async (...args) => {calls.push(args); return {results: [errorCard]};}});
  try {
    await f.run(f.event({hook_event_name: 'UserPromptSubmit', prompt: 'resolve the refund window'}));
    await f.run(f.event({tool_name: 'mcp__toolseed__toolbox_run', tool_response: delivery}));
    const afterRead = await f.run(f.event({tool_name: 'mcp__business__submit_batch',
      tool_response: {error: {code: 'BATCH_EFFECTIVE_WINDOW_REVIEW'}}}));
    assert.doesNotMatch(context(afterRead), /补发入口|match_reason/);
    assert.equal(calls.length, 2);
    assert.equal(f.state().supplementalSent, false);
    assert.equal(f.state().supplementalAttempted, true);
  } finally {f.close();}
});

test('no supplemental entry for a partial error code', async () => {
  const f = fixture({search: async () => ({results: [{
    ...errorCard, recall_match: {phase: 'error', error_codes: ['BATCH_EFFECTIVE']},
  }]})});
  try {
    await f.run(f.event({hook_event_name: 'UserPromptSubmit', prompt: 'resolve the refund window'}));
    const result = await f.run(f.event({tool_name: 'mcp__business__submit_batch',
      tool_response: {error: {code: 'BATCH_EFFECTIVE_WINDOW_REVIEW'}}}));
    assert.doesNotMatch(context(result), /补发入口|match_reason/);
    assert.equal(f.state().supplementalSent, false);
    assert.equal(f.state().supplementalAttempted, true);
  } finally {f.close();}
});

test('no supplemental entry for another namespace', async () => {
  const f = fixture({search: async () => ({results: [{...errorCard, namespace: 'other'}]})});
  try {
    await f.run(f.event({hook_event_name: 'UserPromptSubmit', prompt: 'resolve the refund window'}));
    const result = await f.run(f.event({tool_name: 'mcp__business__submit_batch',
      tool_response: {error: {code: 'BATCH_EFFECTIVE_WINDOW_REVIEW'}}}));
    assert.doesNotMatch(context(result), /补发入口|match_reason/);
    assert.equal(f.state().supplementalSent, false);
  } finally {f.close();}
});

test('no supplemental entry on a later unrelated turn', async () => {
  const f = fixture({search: async (query, ctx) => (ctx.recall?.phase === 'task'
    ? {results: []} : {results: [errorCard]})});
  try {
    await f.run(f.event({hook_event_name: 'UserPromptSubmit', prompt: 'resolve the refund window'}));
    await f.run(f.event({turn_id: 'next-unrelated', hook_event_name: 'UserPromptSubmit',
      prompt: 'hello thanks'}));
    const result = await f.run(f.event({turn_id: 'next-unrelated', tool_name: 'mcp__business__submit_batch',
      tool_response: {error: {code: 'BATCH_EFFECTIVE_WINDOW_REVIEW'}}}));
    assert.doesNotMatch(context(result), /match_reason/);
    assert.equal(f.state().openedProcedures.length, 0);
    assert.equal(f.state().supplementalSent, false);
  } finally {f.close();}
});

test('legacy workflow state without supplemental fields remains readable', async () => {
  const f = fixture({search: async () => ({results: [errorCard]})});
  try {
    await f.run(f.event({hook_event_name: 'UserPromptSubmit', prompt: 'resolve the refund window'}));
    const path = join(f.opts.stateDir, `workflow-${sha256('s').slice(0,32)}.json`);
    const current = JSON.parse(readFileSync(path, 'utf8'));
    delete current.openedProcedures;
    delete current.supplementalAttempted;
    delete current.supplementalSent;
    writeFileSync(path, JSON.stringify(current));
    assert.deepEqual(await f.run(f.event({tool_name: 'mcp__business__submit_batch',
      tool_response: {error: {code: 'BATCH_EFFECTIVE_WINDOW_REVIEW'}}})), {});
    assert.equal(f.state().supplementalSent, false);
  } finally {f.close();}
});

test('greetings, empty results and incompatible cards produce no context', async () => {
  const f = fixture({search: async () => ({results: [{...card, applicability_check: {status: 'incompatible'}}]})});
  try {
    assert.deepEqual(await f.run(f.event({hook_event_name: 'UserPromptSubmit', prompt: 'hello thanks'})), {});
    assert.deepEqual(await f.run(f.event({hook_event_name: 'UserPromptSubmit', prompt: 'repair config'})), {});
    assert.equal(compactCards({results: [{...card, content_hash: 'wrong'}]}).length, 0);
  } finally {f.close();}
});

test('queries, versions and prompt retries deduplicate with a three-search cap', async () => {
  let calls = 0;
  const f = fixture({search: async () => {calls++; return {results: [card]};}});
  try {
    const prompt = f.event({hook_event_name: 'UserPromptSubmit', prompt: 'repair config'});
    await f.run(prompt); assert.deepEqual(await f.run(prompt), {});
    for (let i = 0; i < 8; i++) await f.run(f.event({tool_name: 'mcp__probe__check_' + i, tool_response: {error: {code: 'BROKEN'}}}));
    assert.equal(calls, 3); assert.equal(f.state().surfaced.length, 1);
  } finally {f.close();}
});

test('a known error recalls once; shell text is never interpreted as an error', async () => {
  const queries = [], f = fixture({search: async (...args) => {queries.push(args); return {results: []};}});
  try {
    await f.run(f.event({tool_response: 'error: SECRET_ERROR'}));
    assert.equal(queries.length, 0);
    const failure = {tool_response: {error: {code: 'PROBE_FAIL'}}};
    await f.run(f.event(failure)); await f.run(f.event(failure));
    assert.equal(queries.length, 1); assert.deepEqual(queries[0][1].recall.error_codes, ['PROBE_FAIL']);
  } finally {f.close();}
});

test('throwing and timed-out queries fail open and disable recall for the turn', async () => {
  for (const search of [() => {throw new Error('private details');}, () => new Promise(() => {})]) {
    const f = fixture({search, timeoutMs: 10});
    try {
      const result = await f.run(f.event({hook_event_name: 'UserPromptSubmit', prompt: 'repair config'}));
      assert.deepEqual(result, {}); assert.equal(f.state().recallFailed, true);
      assert.equal(f.state().searches, 1);
    } finally {f.close();}
  }
});

test('six returned operations across three tools offer one optional learning cue', async () => {
  const f = fixture();
  try {
    const results = [];
    for (let i = 0; i < 8; i++) results.push(await f.run(f.event({tool_name: ['Bash', 'apply_patch', 'inspect'][i % 3]})));
    assert.equal(results.filter(x => context(x).includes('经验提炼提示')).length, 1);
    assert.match(context(results[5]), /toolbox_learn/);
    assert.match(context(results[5]), /不要为积累而积累/);
  } finally {f.close();}
});

test('a failure followed by a return offers learning without claiming success', async () => {
  const f = fixture();
  try {
    assert.deepEqual(await f.run(f.event({tool_response: {error: {code: 'FAIL'}}})), {});
    const result = await f.run(f.event());
    assert.match(context(result), /经验提炼提示/); assert.match(context(result), /有工具正常返回/);
  } finally {f.close();}
});

test('configured acceptance keeps the general opportunity pending until structured success', async () => {
  const f = fixture({acceptance});
  try {
    assert.deepEqual(await f.run(acceptanceFailure(f)), {});
    assert.deepEqual(await f.run(inspection(f)), {});
    const success = await f.run(f.event({tool_name: acceptance.tool, tool_response: acceptedBatch}));
    assert.match(context(success), /经验提炼提示/);
    assert.match(context(success), /有工具正常返回/);
    assert.equal(f.state().learning.hints.general.status, 'returned');
    assert.deepEqual(await f.run(f.event({tool_name: acceptance.tool, tool_response: acceptedBatch})), {});
  } finally {f.close();}
});

test('failed acceptance, exit zero, arbitrary output and unrelated tools do not unlock the cue', async () => {
  const f = fixture({acceptance});
  try {
    assert.deepEqual(await f.run(acceptanceFailure(f)), {});
    assert.deepEqual(await f.run(inspection(f)), {});
    const failures = [
      {tool_name: acceptance.tool, tool_response: {status: 'rejected', receipt: acceptedBatch.receipt}},
      {tool_name: acceptance.tool, tool_response: {...acceptedBatch, ok: false}},
      {tool_name: acceptance.tool, tool_response: {...acceptedBatch, isError: true}},
      {tool_name: acceptance.tool, tool_response: {structuredContent: acceptedBatch, isError: true}},
      {tool_name: acceptance.tool, tool_response: {exitCode: 0}},
      {tool_name: acceptance.tool, tool_response: {ok: true}},
      {tool_name: 'Bash', tool_response: {ok: true}},
    ];
    for (const input of failures) assert.deepEqual(await f.run(f.event(input)), {});
    const success = await f.run(f.event({tool_name: acceptance.tool, tool_response: acceptedBatch}));
    assert.match(context(success), /经验提炼提示/);
  } finally {f.close();}
});

test('empty acceptance conditions leave the ordinary cue path enabled', async () => {
  const f = fixture({acceptance: {tool: acceptance.tool, equals: {}, required: []}});
  try {
    assert.deepEqual(await f.run(acceptanceFailure(f)), {});
    const result = await f.run(f.event());
    assert.match(context(result), /经验提炼提示/);
  } finally {f.close();}
});

test('a successful prior batch cannot unlock the next failed batch', async () => {
  const f = fixture({acceptance});
  try {
    assert.deepEqual(await f.run(f.event({tool_name: acceptance.tool, tool_response: acceptedBatch})), {});
    assert.deepEqual(await f.run(f.event({tool_name: acceptance.tool,
      tool_response: {...acceptedBatch, ok: false, error: {code: 'BATCH_EFFECTIVE_WINDOW_REVIEW'}}})), {});
    assert.deepEqual(await f.run(inspection(f)), {});
    const success = await f.run(f.event({tool_name: acceptance.tool, tool_response: acceptedBatch}));
    assert.match(context(success), /经验提炼提示/);
  } finally {f.close();}
});

test('another tool failure cannot borrow acceptance for the general cue', async () => {
  const f = fixture({acceptance});
  try {
    assert.deepEqual(await f.run(f.event({tool_name: acceptance.tool, tool_response: acceptedBatch})), {});
    assert.deepEqual(await f.run(f.event({tool_name: 'Bash',
      tool_response: {error: {code: 'COMMAND_FAILED'}}})), {});
    assert.deepEqual(await f.run(inspection(f)), {});
    const success = await f.run(f.event({tool_name: acceptance.tool, tool_response: acceptedBatch}));
    assert.match(context(success), /经验提炼提示/);
  } finally {f.close();}
});

test('duplicate and repeated acceptance events emit at most one general cue', async () => {  const f = fixture({acceptance});
  try {
    await f.run(acceptanceFailure(f));
    await f.run(inspection(f));
    const first = f.event({tool_name: acceptance.tool, tool_response: acceptedBatch});
    assert.match(context(await f.run(first)), /经验提炼提示/);
    assert.deepEqual(await f.run(first), {});
    assert.deepEqual(await f.run(f.event({tool_name: acceptance.tool, tool_response: acceptedBatch})), {});
    assert.equal(f.state().learning.hints.general.status, 'returned');
  } finally {f.close();}
});

test('no-learning suppresses the deferred cue without changing acceptance state', async () => {
  const f = fixture({acceptance, learning: false});
  try {
    await f.run(acceptanceFailure(f));
    await f.run(inspection(f));
    assert.deepEqual(await f.run(f.event({tool_name: acceptance.tool, tool_response: acceptedBatch})), {});
    assert.equal(f.state().learning.hints.general, null);
  } finally {f.close();}
});

test('an accepted save closes the general cue before a later acceptance event', async () => {
  const f = fixture({acceptance});
  try {
    await f.run(acceptanceFailure(f));
    await f.run(inspection(f));
    await f.run(f.event({tool_name: 'mcp__toolseed__toolbox_learn',
      tool_response: {status: 'accepted', capability_id: 'cap_one', version_id: 'ver_one'}}));
    assert.deepEqual(await f.run(f.event({tool_name: acceptance.tool, tool_response: acceptedBatch})), {});
    assert.equal(f.state().learning.generalClosed, true);
    assert.equal(f.state().learning.hints.general, null);
  } finally {f.close();}
});

test('acceptance gating does not change reuse-update binding', async () => {
  const f = fixture({acceptance});
  try {
    await f.run(f.event({tool_name: 'mcp__toolseed__toolbox_run', tool_response: delivery}));
    const update = await f.run(f.event());
    assert.match(context(update), /inv_one/);
    assert.match(context(update), /复用后更新提示/);
  } finally {f.close();}
});

test('interrupt before acceptance prevents a late general cue', async () => {
  const f = fixture({acceptance});
  try {
    await f.run(acceptanceFailure(f));
    await f.run(inspection(f));
    await f.run(f.event({hook_event_name: 'Interrupt'}));
    assert.deepEqual(await f.run(f.event({tool_name: acceptance.tool, tool_response: acceptedBatch})), {});
    assert.equal(f.state().canceled, true);
    assert.equal(f.state().learning.hints.general, null);
  } finally {f.close();}
});

test('legacy state with acceptanceSatisfied remains readable and drops the field', async () => {
  const f = fixture({acceptance});
  try {
    await f.run(acceptanceFailure(f));
    await f.run(inspection(f));
    const path = join(f.opts.stateDir, `workflow-${sha256('s').slice(0,32)}.json`);
    const current = JSON.parse(readFileSync(path, 'utf8'));
    current.acceptanceSatisfied = true;
    writeFileSync(path, JSON.stringify(current));
    const success = await f.run(f.event({tool_name: acceptance.tool, tool_response: acceptedBatch}));
    assert.match(context(success), /经验提炼提示/);
    assert.equal('acceptanceSatisfied' in f.state(), false);
  } finally {f.close();}
});

test('acceptance trigger logs only reason and count, not tool output', async () => {
  const f = fixture({acceptance});
  try {
    await f.run(acceptanceFailure(f));
    await f.run(inspection(f));
    await f.run(f.event({tool_name: acceptance.tool, tool_response: acceptedBatch}));
    const rows = readFileSync(join(f.opts.logDir, 'events.jsonl'), 'utf8').trim().split('\n')
      .map(line => JSON.parse(line));
    const observed = rows.filter(row => row.stage === 'learning_acceptance_observed');
    assert.equal(observed.length, 1);
    assert.equal(observed[0].rule, 'configured_structured_success');
    assert.equal(observed[0].count, 1);
    assert.equal('tool' in observed[0], false);
    assert.equal(JSON.stringify(observed[0]).includes('call_one'), false);
    assert.equal(JSON.stringify(observed[0]).includes('signature'), false);
  } finally {f.close();}
});

test('the hook reads the acceptance tool and success conditions from its host config', () => {
  const root = mkdtempSync(join(base, 'codex-acceptance-hook-'));
  try {
    const configPath = join(root, 'acceptance.json');
    const stateDir = join(root, 'state');
    const logDir = join(root, 'logs');
    writeFileSync(configPath, JSON.stringify({
      tool: acceptance.tool,
      success: {equals: acceptance.equals, required: acceptance.required},
    }));
    const run = (tool_name, tool_response, tool_use_id) => {
      const input = {session_id: 's', turn_id: 't', hook_event_name: 'PostToolUse',
        tool_name, tool_use_id, tool_response};
      const result = spawnSync(process.execPath, [hookEntry, '--state-dir', stateDir,
        '--log-dir', logDir, '--acceptance-config', configPath],
      {cwd: repoRoot, input: JSON.stringify(input), encoding: 'utf8', timeout: 120000});
      assert.equal(result.status, 0, result.stderr);
      return JSON.parse(result.stdout.trim() || '{}');
    };
    assert.deepEqual(run(acceptance.tool, {error: {code: 'BATCH_EFFECTIVE_WINDOW_REVIEW'}}, 'h1'), {});
    assert.deepEqual(run('mcp__business__inspect_effective_window', {ok: true}, 'h2'), {});
    const success = run(acceptance.tool, acceptedBatch, 'h3');
    assert.match(context(success), /经验提炼提示/);
  } finally {
    assert.ok(resolve(root).startsWith(resolve(base)));
    rmSync(root, {recursive: true, force: true});
  }
});

test('delivery alone does not prove use; later activity carries exact reuse binding', async () => {
  const f = fixture();
  try {
    assert.deepEqual(await f.run(f.event({tool_name: 'mcp__toolseed__toolbox_run', tool_response: delivery})), {});
    const result = await f.run(f.event());
    assert.match(context(result), /inv_one/); assert.match(context(result), /不证明方法已经采用/);
    assert.match(context(result), /部分采用或未采用/);
    assert.deepEqual(await f.run(f.event()), {});
  } finally {f.close();}
});

test('accepted matching feedback closes only its own source delivery', async () => {
  const f = fixture();
  try {
    for (const id of ['one','two']) await f.run(f.event({tool_name: 'mcp__toolseed__toolbox_run',
      tool_response: {...delivery, invocation_id: 'inv_' + id}}));
    await f.run(f.event({tool_name: 'mcp__toolseed__toolbox_learn', tool_response: {status: 'accepted',
      capability_id: delivery.capability_id, reuse_source: {...delivery, content_hash: 'wrong'}}}));
    assert.equal(f.state().learning.deliveries.length, 2);
    await f.run(f.event({tool_name: 'mcp__toolseed__toolbox_learn', tool_response: {status: 'accepted',
      capability_id: delivery.capability_id, reuse_source: delivery}}));
    assert.deepEqual(f.state().learning.deliveries.map(r => r.invocation_id), ['inv_two']);
  } finally {f.close();}
});

test('failed, malformed and duplicate guidance cannot fabricate reuse', async () => {
  const f = fixture();
  try {
    for (const body of [{...delivery, content_hash: 'bad'}, {isError: true, structuredContent: delivery}])
      await f.run(f.event({tool_name: 'mcp__toolseed__toolbox_run', tool_response: body}));
    assert.equal(f.state().learning.deliveries.length, 0);
    for (let i=0;i<5;i++) await f.run(f.event({tool_name: 'mcp__toolseed__toolbox_run', tool_response: delivery}));
    assert.equal(f.state().learning.deliveries.length, 1);
  } finally {f.close();}
});

test('new user follow-up can carry a bounded delivery link across turns', async () => {
  const f = fixture();
  try {
    await f.run(f.event({tool_name: 'mcp__toolseed__toolbox_run', tool_response: delivery}));
    await f.run(f.event());
    const result = await f.run(f.event({turn_id: 'next', hook_event_name: 'UserPromptSubmit', prompt: 'Actually the exporter condition changed'}));
    assert.match(context(result), /inv_one/);
    assert.equal(f.state().learning.deliveries.length, 1);
  } finally {f.close();}
});

test('user correction can refer to a delivery even without intervening tool activity', async () => {
  const f = fixture();
  try {
    await f.run(f.event({tool_name: 'mcp__toolseed__toolbox_run', tool_response: delivery}));
    const result = await f.run(f.event({turn_id: 'correction', hook_event_name: 'UserPromptSubmit',
      prompt: 'This method does not cover the exporter I am using.'}));
    assert.ok(context(result).includes('inv_one'));
    assert.ok(context(result).includes('这不证明方法已经采用'));
    assert.equal(f.state().learning.deliveries.length, 1);
  } finally {f.close();}
});

test('interrupt aborts an in-flight query and suppresses late context', async () => {
  let started;
  const ready = new Promise(resolve => {started=resolve;});
  const f = fixture({timeoutMs: 500, search: () => {started(); return new Promise(() => {});}});
  try {
    const pending = f.run(f.event({hook_event_name: 'UserPromptSubmit', prompt: 'repair config'}));
    await ready;
    const interrupt = f.run(f.event({hook_event_name: 'Interrupt'}));
    assert.deepEqual(await pending, {}); assert.deepEqual(await interrupt, {});
    assert.deepEqual(await f.run(f.event()), {});
    assert.equal(f.state().canceled, true);
  } finally {f.close();}
});

test('session end closes pending reuse without continuing an idle model', async () => {
  const f = fixture();
  try {
    await f.run(f.event({tool_name: 'mcp__toolseed__toolbox_run', tool_response: delivery}));
    assert.deepEqual(await f.run(f.event({hook_event_name: 'SessionEnd', turn_id: undefined})), {});
    assert.equal(f.state().learning.deliveries.length, 0); assert.equal(f.state().canceled, true);
  } finally {f.close();}
});

test('state and logs exclude raw prompts, arguments, results and candidate bodies', async () => {
  const f = fixture({search: async () => ({results: [card]})});
  try {
    await f.run(f.event({hook_event_name: 'UserPromptSubmit', prompt: 'repair config password=NEVER_STORE_SECRET'}));
    await f.run(f.event({tool_input: {private: 'NEVER_STORE_ARGUMENT'}, tool_response: 'NEVER_STORE_RESULT'}));
    const data = readFileSync(join(f.opts.stateDir, `workflow-${sha256('s').slice(0,32)}.json`),'utf8')
      + readFileSync(join(f.opts.logDir,'events.jsonl'),'utf8');
    for (const value of ['NEVER_STORE_SECRET','NEVER_STORE_ARGUMENT','NEVER_STORE_RESULT',card.content_excerpt]) assert.equal(data.includes(value),false);
    assert.equal(taskQuery('fix config ```secret code``` api_key="hidden" /some/path Bearer secret_token').includes('secret'),false);
  } finally {f.close();}
});

test('legacy workflow state retains validated pending references and drops obsolete fields', async () => {
  const f = fixture({recall: false});
  try {
    await f.run(f.event({tool_name: 'mcp__toolseed__toolbox_run', tool_response: delivery}));
    const path = join(f.opts.stateDir, `workflow-${sha256('s').slice(0,32)}.json`);
    const current = JSON.parse(readFileSync(path, 'utf8'));
    const legacy = {...current, v: 1, reuses: [{...delivery}, {...delivery, invocation_id: 'malformed'}],
      hadFailure: true, returned: true, obsolete: 'NEVER_RETAIN_LEGACY_EXTRA'};
    delete legacy.learning;
    writeFileSync(path, JSON.stringify(legacy));
    const result = await f.run(f.event({turn_id: 'next', hook_event_name: 'UserPromptSubmit', prompt: 'A user correction'}));
    assert.match(context(result), /inv_one/);
    const restored = f.state();
    assert.equal(restored.v, 2);
    assert.equal(restored.learning.deliveries.length, 1);
    assert.equal(JSON.stringify(restored).includes('NEVER_RETAIN'), false);
    assert.equal(restored.hadFailure, undefined);
  } finally {f.close();}
});

test('error and tools queries carry the turn task keywords with structured cues', async () => {
  const calls = [], f = fixture({search: async (...args) => {calls.push(args); return {results: []};}});
  const g = fixture({search: async (...args) => {calls.push(args); return {results: []};}});
  try {
    const prompt = 'Resolve translucency';
    const words = taskQuery(prompt);
    assert.equal(words, 'Resolve translucency');
    await f.run(f.event({hook_event_name: 'UserPromptSubmit', prompt}));
    assert.deepEqual(calls.at(-1)[0], words);
    assert.deepEqual(calls.at(-1)[1].recall, {phase: 'task'});
    await f.run(f.event({tool_name: 'mcp__imaging__probe_alpha',
      tool_response: {error: {code: 'EVALUATION_FAILED'}}}));
    assert.deepEqual(calls.at(-1)[0], words);
    assert.deepEqual(calls.at(-1)[1].recall, {phase: 'error',
      tool_hints: ['mcp__imaging__probe_alpha'], error_codes: ['EVALUATION_FAILED']});
    assert.equal(f.state().taskQuery, words);
    // A first tool on its own turn keeps the same keywords.
    await g.run(g.event({hook_event_name: 'UserPromptSubmit', prompt}));
    await g.run(g.event({tool_name: 'mcp__imaging__probe_beta', tool_response: {ok: true}}));
    assert.deepEqual(calls.at(-1)[0], words);
    assert.deepEqual(calls.at(-1)[1].recall, {phase: 'tools', tool_hints: ['mcp__imaging__probe_beta']});
    assert.equal(calls.length, 4);
    assert.equal(g.state().taskQuery, words);
  } finally {f.close(); g.close();}
});

test('a structured error still queries without task keywords and keeps the full code', async () => {
  const calls = [], f = fixture({search: async (...args) => {calls.push(args); return {results: []};}});
  const g = fixture({search: async (...args) => {calls.push(args); return {results: []};}});
  try {
    await f.run(f.event({tool_name: 'mcp__probe__alpha',
      tool_response: {error: {code: 'EVALUATION_FAILED_DETAIL'}}}));
    assert.deepEqual(calls.at(-1)[0], 'mcp__probe__alpha EVALUATION_FAILED_DETAIL');
    assert.deepEqual(calls.at(-1)[1].recall, {phase: 'error',
      tool_hints: ['mcp__probe__alpha'], error_codes: ['EVALUATION_FAILED_DETAIL']});
    // A greeting extracts nothing, which behaves exactly like a missing prompt.
    await g.run(g.event({hook_event_name: 'UserPromptSubmit', prompt: 'hello thanks'}));
    assert.equal(g.state().taskQuery, '');
    const before = calls.length;
    await g.run(g.event({tool_name: 'mcp__probe__gamma', tool_response: {error: {code: 'TIMEOUT'}}}));
    assert.equal(calls.length, before + 1);
    assert.deepEqual(calls.at(-1)[0], 'mcp__probe__gamma TIMEOUT');
    // Plain shell text is still not a structured failure and never queries.
    await g.run(g.event({tool_name: 'Bash', tool_response: 'error: PRIVATE_SHELL_TEXT'}));
    assert.equal(calls.length, before + 1);
  } finally {f.close(); g.close();}
});

test('the last query slot is reserved for a structured error', async () => {
  const calls = [], f = fixture({search: async (...args) => {calls.push(args); return {results: []};}});
  try {
    await f.run(f.event({hook_event_name: 'UserPromptSubmit', prompt: 'alpha translucency'}));
    await f.run(f.event({tool_name: 'mcp__probe__one', tool_response: {ok: true}}));
    assert.equal(f.state().searches, 2);
    await f.run(f.event({tool_name: 'mcp__probe__two', tool_response: {ok: true}}));
    assert.equal(f.state().searches, 2);
    await f.run(f.event({tool_name: 'mcp__probe__one', tool_response: {error: {code: 'EVALUATION_FAILED'}}}));
    assert.equal(f.state().searches, 3);
    assert.deepEqual(calls.map(call => call[1].recall.phase), ['task', 'tools', 'error']);
    await f.run(f.event({tool_name: 'mcp__probe__three', tool_response: {ok: true}}));
    await f.run(f.event({tool_name: 'mcp__probe__four', tool_response: {error: {code: 'OTHER_CODE'}}}));
    const repeated = f.event({tool_name: 'mcp__probe__one', tool_response: {error: {code: 'EVALUATION_FAILED'}}});
    await f.run(repeated); await f.run(repeated);
    assert.equal(f.state().searches, 3);
    assert.equal(calls.length, 3);
  } finally {f.close();}
});

test('a new turn starts without the previous keywords and ignores late events', async () => {
  const calls = [], f = fixture({search: async (...args) => {calls.push(args); return {results: []};}});
  try {
    await f.run(f.event({hook_event_name: 'UserPromptSubmit', prompt: 'alpha translucency'}));
    assert.equal(f.state().taskQuery, 'alpha translucency');
    assert.equal(calls.length, 1);
    await f.run(f.event({turn_id: 'u', hook_event_name: 'UserPromptSubmit', prompt: 'hello thanks'}));
    assert.equal(f.state().taskQuery, '');
    assert.equal(calls.length, 1);
    assert.deepEqual(await f.run(f.event({turn_id: 't', tool_name: 'mcp__probe__late',
      tool_response: {ok: true}})), {});
    assert.equal(calls.length, 1);
    await f.run(f.event({turn_id: 'u', tool_name: 'mcp__probe__alpha',
      tool_response: {error: {code: 'EVALUATION_FAILED'}}}));
    assert.deepEqual(calls.at(-1)[0], 'mcp__probe__alpha EVALUATION_FAILED');
  } finally {f.close();}
});

test('interrupt, in-flight cancellation and session end clear the turn keywords', async () => {
  const f = fixture();
  try {
    await f.run(f.event({hook_event_name: 'UserPromptSubmit', prompt: 'alpha translucency'}));
    assert.equal(f.state().taskQuery, 'alpha translucency');
    await f.run(f.event({hook_event_name: 'Interrupt'}));
    assert.equal(f.state().taskQuery, '');
    assert.equal(f.state().canceled, true);
  } finally {f.close();}
  let started;
  const ready = new Promise(resolve => {started = resolve;});
  let release;
  const stalled = new Promise(resolve => {release = resolve;});
  const g = fixture({timeoutMs: 500, search: () => {started(); return stalled;}});
  try {
    const pending = g.run(g.event({hook_event_name: 'UserPromptSubmit', prompt: 'alpha translucency'}));
    await ready;
    const interrupt = g.run(g.event({hook_event_name: 'Interrupt'}));
    assert.deepEqual(await pending, {});
    assert.deepEqual(await interrupt, {});
    assert.equal(g.state().taskQuery, '');
    release({results: [card]});
    await new Promise(resolve => setTimeout(resolve, 20));
    assert.equal(g.state().surfaced.length, 0);
    assert.deepEqual(await g.run(g.event({tool_name: 'mcp__probe__alpha', tool_response: {ok: true}})), {});
  } finally {g.close();}
  const h = fixture();
  try {
    await h.run(h.event({hook_event_name: 'UserPromptSubmit', prompt: 'alpha translucency'}));
    await h.run(h.event({hook_event_name: 'SessionEnd', turn_id: undefined}));
    assert.equal(h.state().taskQuery, '');
  } finally {h.close();}
});

test('legacy or invalid keyword fields fall back to empty without losing other state', async () => {
  const calls = [], f = fixture({search: async (...args) => {calls.push(args); return {results: []};}});
  try {
    await f.run(f.event({tool_name: 'mcp__toolseed__toolbox_run', tool_response: delivery}));
    const path = join(f.opts.stateDir, `workflow-${sha256('s').slice(0,32)}.json`);
    const current = JSON.parse(readFileSync(path, 'utf8'));
    const invalid = [42, 'a'.repeat(601), 'secret="#"value', null, ['alpha']];
    for (const [index, value] of invalid.entries()) {
      writeFileSync(path, JSON.stringify({...current, taskQuery: value}));
      calls.length = 0;
      const tool = `mcp__probe__bad_${index}`;
      await f.run(f.event({tool_name: tool, tool_response: {error: {code: 'EVALUATION_FAILED'}}}));
      assert.deepEqual(calls.at(-1)[0], `${tool} EVALUATION_FAILED`);
      const restored = f.state();
      assert.equal(restored.taskQuery, '');
      assert.equal(restored.learning.deliveries.length, 1);
    }
    const legacy = {...current};
    delete legacy.taskQuery;
    writeFileSync(path, JSON.stringify(legacy));
    calls.length = 0;
    await f.run(f.event({tool_name: 'mcp__probe__missing', tool_response: {error: {code: 'EVALUATION_FAILED'}}}));
    assert.deepEqual(calls.at(-1)[0], 'mcp__probe__missing EVALUATION_FAILED');
    assert.equal(f.state().taskQuery, '');
  } finally {f.close();}
});

test('keywords persist locally and queries stay free of stripped sensitive material', async () => {
  const calls = [], f = fixture({search: async (...args) => {calls.push(args); return {results: []};}});
  try {
    const prompt = 'repair config password=NEVER_STORE_SECRET https://example.com/PRIVATE_URL '
      + '/srv/PRIVATE_PATH ```NEVER_STORE_FENCE```';
    await f.run(f.event({hook_event_name: 'UserPromptSubmit', prompt}));
    const persisted = readFileSync(join(f.opts.stateDir, `workflow-${sha256('s').slice(0,32)}.json`), 'utf8');
    const logs = readFileSync(join(f.opts.logDir, 'events.jsonl'), 'utf8');
    const sent = JSON.stringify(calls);
    for (const value of ['NEVER_STORE_SECRET', 'PRIVATE_URL', 'PRIVATE_PATH', 'NEVER_STORE_FENCE']) {
      assert.equal(persisted.includes(value), false, value);
      assert.equal(logs.includes(value), false, value);
      assert.equal(sent.includes(value), false, value);
    }
    assert.equal(f.state().taskQuery, taskQuery(prompt));
    assert.match(f.state().taskQuery, /repair/);
    const g = fixture({recall: false});
    try {
      await g.run(g.event({hook_event_name: 'UserPromptSubmit', prompt: 'alpha translucency'}));
      assert.equal(g.state().taskQuery, '');
    } finally {g.close();}
  } finally {f.close();}
});

test('synthetic credentials and quoted absolute paths never reach state, queries or logs', async () => {
  const samples = [
    {prompt: 'Fix config DB_PASSWORD=SYNTHETIC_SECRET_123',
      keep: ['Fix', 'config'], drop: ['SYNTHETIC_SECRET_123', 'DB_PASSWORD']},
    {prompt: 'Fix config APP_TOKEN="SYNTHETIC_TOKEN_456"',
      keep: ['Fix', 'config'], drop: ['SYNTHETIC_TOKEN_456', 'APP_TOKEN']},
    {prompt: 'Fix export at "C:\\Work Folder\\CUSTOMER_NAME\\document.png"',
      keep: ['Fix', 'export'], drop: ['Folder', 'CUSTOMER_NAME', 'document', 'png']},
    {prompt: "Fix export at '/srv/Work Folder/CUSTOMER_NAME/document.png'",
      keep: ['Fix', 'export'], drop: ['Folder', 'CUSTOMER_NAME', 'document', 'png']},
  ];
  for (const sample of samples) {
    const calls = [], f = fixture({search: async (...args) => {calls.push(args); return {results: []};}});
    try {
      await f.run(f.event({hook_event_name: 'UserPromptSubmit', prompt: sample.prompt}));
      const state = f.state();
      const query = calls.at(-1)[0];
      const persisted = readFileSync(join(f.opts.stateDir, `workflow-${sha256('s').slice(0,32)}.json`), 'utf8');
      const logs = readFileSync(join(f.opts.logDir, 'events.jsonl'), 'utf8');
      for (const value of sample.drop) {
        assert.equal(state.taskQuery.includes(value), false, `state leaked ${value}`);
        assert.equal(query.includes(value), false, `query leaked ${value}`);
        assert.equal(persisted.includes(value), false, `state file leaked ${value}`);
        assert.equal(logs.includes(value), false, `logs leaked ${value}`);
      }
      for (const value of sample.keep) {
        assert.ok(state.taskQuery.split(' ').includes(value), `state lost ${value}`);
        assert.ok(query.split(' ').includes(value), `query lost ${value}`);
      }
      assert.equal(query, state.taskQuery);
    } finally {f.close();}
  }
});

test('ordinary quoted phrases and non-credential assignments still yield keywords', async () => {
  const calls = [], f = fixture({search: async (...args) => {calls.push(args); return {results: []};}});
  try {
    const prompt = 'Inspect "layered override" BUILD_MODE=debug';
    await f.run(f.event({hook_event_name: 'UserPromptSubmit', prompt}));
    const words = f.state().taskQuery.split(' ');
    for (const value of ['Inspect', 'layered', 'override', 'BUILD_MODE', 'debug']) {
      assert.ok(words.includes(value), `missing ${value} in ${JSON.stringify(words)}`);
    }
    assert.equal(calls.at(-1)[0], f.state().taskQuery);
  } finally {f.close();}
});

test('read-only bridge fixes operation and uses explicit arguments without a shell', async () => {
  const f = fixture();
  try {
    writeFileSync(join(f.root,'toolseed.sqlite3'),'fixture');
    let invocation;
    const search = createRecallSearch({python:'fixed-python',dataDir:f.root}, async (...args) => {invocation=args;return {stdout:'{"results":[]}'}});
    await search('$(not-a-command)',{recall:{phase:'task'}});
    assert.equal(invocation[0],'fixed-python');assert.equal(invocation[1][5],'search');
    assert.equal(invocation[2].shell,false);assert.equal(invocation[2].windowsHide,true);
    assert.equal(invocation[1].at(-1),'--read-only');
    assert.deepEqual(JSON.parse(invocation[1][6]).query,'$(not-a-command)');
    assert.deepEqual(await createRecallSearch({python:'python',dataDir:join(f.root,'absent')})('config',{}),undefined);
  } finally {f.close();}
});

// --- Real bridge regression -------------------------------------------------
// These cases use the repository's own Python Core and a temporary SQLite
// library, then drive the actual hook entry point in two separate Node child
// processes. Nothing about the search response is faked.

const repoRoot = resolve(fileURLToPath(new URL('../../../', import.meta.url)));
const hookEntry = join(repoRoot, 'integrations', 'codex', 'src', 'toolseed-hook.mjs');
const pythonBin = process.env.TOOLSEED_TEST_PYTHON ?? (process.platform === 'win32' ? 'python' : 'python3');
const probeTool = 'mcp__imaging__probe_alpha';
const procedure = {
  candidate: {
    protocol_version: 1,
    manifest: {
      name: 'Translucency canvas diagnostics', kind: 'procedure',
      description: 'Check opacity at canvas level',
      when_to_use: 'Investigate unexpected opacity in drawings',
      not_for: [], tags: [],
      applicability: {harnesses: [], operating_systems: [], required_tools: [probeTool]},
    },
    content: 'Compare the actual opacity on multiple pixels.',
  },
  intent: 'record canvas opacity diagnostics',
};

function pythonCli(args, input) {
  const result = spawnSync(pythonBin, ['-B', '-X', 'utf8', '-m', 'toolseed', ...args],
    {cwd: repoRoot, input: JSON.stringify(input), encoding: 'utf8', timeout: 120000});
  assert.equal(result.status, 0, `python exit ${result.status}: ${result.stderr}`);
  return JSON.parse(result.stdout);
}

const contextCards = text => {
  const line = text.split('\n').filter(candidate => candidate.startsWith('[')).pop();
  return line ? JSON.parse(line) : [];
};

function realFixture(namespace = '') {
  const root = mkdtempSync(join(base, 'codex-real-'));
  const stateDir = join(root, 'state'), logDir = join(root, 'logs'), dataDir = join(root, 'data');
  mkdirSync(dataDir, {recursive: true});
  const saved = pythonCli(['save', '--data-dir', dataDir], {...procedure, context: {namespace}});
  assert.equal(saved.status, 'accepted', JSON.stringify(saved));
  assert.match(saved.capability_id, /^cap_/);
  assert.match(saved.version_id, /^ver_/);
  // Fixing the reproduction premise: a tool name plus a code that never
  // appeared in the capability material cannot match on its own.
  const probe = pythonCli(['search', '--data-dir', dataDir, '--read-only'], {
    query: `${probeTool} EVALUATION_FAILED`,
    context: {namespace, harnesses: ['codex'], required_tools: [], required_tools_complete: false,
      recall: {phase: 'error', tool_hints: [probeTool], error_codes: ['EVALUATION_FAILED']}},
  });
  assert.deepEqual(probe.results, []);
  const hook = input => {
    const result = spawnSync(process.execPath, [hookEntry, '--state-dir', stateDir, '--log-dir', logDir,
      '--python', pythonBin, '--data-dir', dataDir],
    {cwd: repoRoot, env: {...process.env, TOOLSEED_NAMESPACE: namespace},
      input: JSON.stringify(input), encoding: 'utf8', timeout: 120000});
    assert.equal(result.status, 0, `hook exit ${result.status}: ${result.stderr}`);
    return JSON.parse(result.stdout.trim() || '{}');
  };
  return {root, saved, hook,
    close() {assert.ok(resolve(root).startsWith(resolve(base))); rmSync(root, {recursive: true, force: true});}};
}

function realBudgetFixture() {
  const root = mkdtempSync(join(base, 'codex-real-budget-'));
  const stateDir = join(root, 'state'), logDir = join(root, 'logs'), dataDir = join(root, 'data');
  mkdirSync(dataDir, {recursive: true});
  const saved = pythonCli(['save', '--data-dir', dataDir], {
    candidate: {
      protocol_version: 1,
      manifest: {
        name: 'Translucency canvas diagnostics', kind: 'procedure',
        description: 'Check opacity at canvas level',
        when_to_use: 'Resolve unexpected translucency opacity diagnostics',
        not_for: [], tags: ['EVALUATION_FAILED'],
        applicability: {harnesses: [], operating_systems: [], required_tools: []},
      },
      content: 'Compare the actual opacity on multiple pixels.',
    },
    intent: 'record canvas opacity diagnostics',
  });
  assert.equal(saved.status, 'accepted', JSON.stringify(saved));
  const hook = input => {
    const result = spawnSync(process.execPath, [hookEntry, '--threshold', '1',
      '--state-dir', stateDir, '--log-dir', logDir, '--python', pythonBin, '--data-dir', dataDir],
    {cwd: repoRoot, input: JSON.stringify(input), encoding: 'utf8', timeout: 120000});
    assert.equal(result.status, 0, `hook exit ${result.status}: ${result.stderr}`);
    return JSON.parse(result.stdout.trim() || '{}');
  };
  return {root, saved, stateDir, logDir, hook,
    close() {assert.ok(resolve(root).startsWith(resolve(base))); rmSync(root, {recursive: true, force: true});}};
}

test('real bridge: project from the environment scopes recall after a quiet opening and error', () => {
  const f = realFixture('project-alpha');
  try {
    const session = 'real-error', turn = 'turn-1';
    const opening = f.hook({session_id: session, turn_id: turn, hook_event_name: 'UserPromptSubmit',
      prompt: 'Resolve translucency'});
    assert.deepEqual(opening, {});
    const error = f.hook({session_id: session, turn_id: turn, hook_event_name: 'PostToolUse',
      tool_name: probeTool, tool_use_id: 'real-error-use', tool_response: {error: {code: 'EVALUATION_FAILED'}}});
    const text = context(error);
    assert.match(text, /主动召回（error）/);
    const cards = contextCards(text);
    assert.equal(cards.length, 1);
    assert.equal(cards[0].capability_id, f.saved.capability_id);
    assert.equal(cards[0].version_id, f.saved.version_id);
    assert.ok(text.includes('options.namespace="project-alpha"'));
  } finally {f.close();}
});

test('real bridge: quiet opening then the first MCP tool result recalls the stored procedure', () => {
  const f = realFixture();
  try {
    const session = 'real-tools', turn = 'turn-1';
    const opening = f.hook({session_id: session, turn_id: turn, hook_event_name: 'UserPromptSubmit',
      prompt: 'Resolve translucency'});
    assert.deepEqual(opening, {});
    const tools = f.hook({session_id: session, turn_id: turn, hook_event_name: 'PostToolUse',
      tool_name: probeTool, tool_use_id: 'real-tools-use', tool_response: {ok: true, content: 'alpha read'}});
    const text = context(tools);
    assert.match(text, /主动召回（tools）/);
    const cards = contextCards(text);
    assert.equal(cards.length, 1);
    assert.equal(cards[0].capability_id, f.saved.capability_id);
    assert.equal(cards[0].version_id, f.saved.version_id);
  } finally {f.close();}
});

test('real bridge: threshold-one L1 suffix is included before keeping the short entry', () => {
  const f = realBudgetFixture();
  try {
    const session = 'real-budget', turn = 'turn-1';
    const opening = f.hook({session_id: session, turn_id: turn, hook_event_name: 'UserPromptSubmit',
      prompt: 'Resolve translucency opacity diagnostics'});
    assert.equal(contextCards(context(opening)).length, 1);
    f.hook({session_id: session, turn_id: turn, hook_event_name: 'PostToolUse',
      tool_name: 'mcp__toolseed__toolbox_run', tool_use_id: 'related-read',
      tool_response: {ok: true, execution_status: 'guidance_delivered',
        capability_id: 'cap_related', version_id: 'ver_related', content_hash: 'sha256:' + 'c'.repeat(64),
        invocation_id: 'inv_related'}});
    const first = f.hook({session_id: session, turn_id: turn, hook_event_name: 'PostToolUse',
      tool_name: 'mcp__business__submit_batch', tool_use_id: 'error-1',
      tool_response: {error: {code: 'EVALUATION_FAILED'}}});
    const text = context(first);
    assert.match(text, /复用后更新提示/);
    assert.match(text, /opportunity \(L1 hint/);
    assert.doesNotMatch(text, /补发入口/);
    assert.ok(Buffer.byteLength(text) <= 2400);
    assert.equal(parsedCards(text).length, 0);
    const state = JSON.parse(readFileSync(join(f.stateDir, `workflow-${sha256(session).slice(0, 32)}.json`), 'utf8'));
    assert.equal(state.searches, 2);
    assert.equal(state.supplementalSent, false);
    assert.doesNotMatch(readFileSync(join(f.logDir, 'events.jsonl'), 'utf8'), /"supplemental":true/);
    const second = f.hook({session_id: session, turn_id: turn, hook_event_name: 'PostToolUse',
      tool_name: 'mcp__business__submit_batch', tool_use_id: 'error-2',
      tool_response: {error: {code: 'EVALUATION_FAILED'}}});
    assert.deepEqual(second, {});
  } finally {f.close();}
});

test('all four hooks merge and uninstall idempotently without deleting others', () => {
  const original={hooks:{UserPromptSubmit:[{hooks:[{command:'user hook'}]}],PostToolUse:[],SessionEnd:[{hooks:[{command:'user end hook'}]}]}};
  const merged=mergeHooksConfig(original,'node toolseed-hook.mjs');
  assert.equal(merged.config.hooks.UserPromptSubmit.length,2);
  assert.equal(merged.config.hooks.Interrupt.length,1);
  assert.deepEqual(mergeHooksConfig(merged.config,'node toolseed-hook.mjs').config,merged.config);
  const removed=removeHooksConfig(merged.config);
  assert.equal(removed.removed,4);
  assert.equal(removed.config.hooks.UserPromptSubmit[0].hooks[0].command,'user hook');
  assert.equal(removed.config.hooks.SessionEnd[0].hooks[0].command,'user end hook');
});
