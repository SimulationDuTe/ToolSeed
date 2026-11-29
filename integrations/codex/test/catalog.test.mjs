import {test} from 'node:test';
import assert from 'node:assert/strict';
import {mkdtempSync, rmSync, writeFileSync} from 'node:fs';
import {join} from 'node:path';
import {tmpdir} from 'node:os';
import {
  MAX_DESCRIPTION, readCatalog, readCatalogState, skillEntries, toolEntries, writeCatalog,
} from '../src/catalog.mjs';
import {compactCards} from '../src/recall.mjs';
import {handleWorkflow} from '../src/workflow.mjs';

const root = () => mkdtempSync(join(tmpdir(), 'toolseed-catalog-'));

test('only enabled user-scope skills are exported, with names and summaries', () => {
  const entries = skillEntries([
    {name: 'alpha', description: 'Alpha helper', scope: 'user', enabled: true},
    {name: 'disabled', description: 'nope', scope: 'user', enabled: false},
    {name: 'project', description: 'nope', scope: 'project', enabled: true},
    {name: 'alpha', description: 'duplicate', scope: 'user', enabled: true},
  ]);
  assert.deepEqual(entries, [{kind: 'skill', id: 'alpha', name: 'alpha', description: 'Alpha helper'}]);
  const tools = toolEntries(['mcp__x__y', 'mcp__x__y', '', 'z']);
  assert.deepEqual(tools.map(item => item.name), ['mcp__x__y', 'z']);
  assert.equal(tools[0].kind, 'tool');
});

test('catalog files stay bounded and malformed input is treated as data-free', () => {
  const dir = root();
  try {
    const path = join(dir, 'catalog.json');
    writeCatalog(path, [
      {kind: 'skill', id: 'long', name: 'long', description: 'D'.repeat(1000)},
      {kind: 'tool', id: 'tool', name: 'tool', description: 'ok'},
    ]);
    const entries = readCatalog(path);
    assert.equal(entries.length, 2);
    assert.equal(entries[0].description.length, MAX_DESCRIPTION);

    writeFileSync(path, '{not json');
    assert.deepEqual(readCatalog(path), []);
    assert.equal(readCatalogState(path).unavailable, true);
    assert.deepEqual(readCatalog(join(dir, 'missing.json')), []);
    assert.equal(readCatalogState(join(dir, 'missing.json')).unavailable, false);
    writeFileSync(path, JSON.stringify({entries: [{kind: 'skill', id: 's', name: 's',
      description: 'ok', path: 'C:/private'}]}));
    assert.deepEqual(readCatalog(path), []);
  } finally {
    rmSync(dir, {recursive: true, force: true});
  }
});

test('hook passes host skill summaries and observed tools as untrusted discovery data', async () => {
  const dir = root();
  try {
    const catalogPath = join(dir, 'catalog.json');
    writeCatalog(catalogPath, [{kind: 'skill', id: 'image-alpha-inspector',
      name: 'image-alpha-inspector', description: '检查 PNG 导出黑底与 alpha 透明通道'}]);
    const calls = [];
    const options = {stateDir: join(dir, 'state'), logDir: join(dir, 'logs'), mcpServer: 'toolseed',
      catalogPath,
      search: async (...args) => {
        calls.push(args);
        return {results: [
          {source_kind: 'skill', source_id: 'image-alpha-inspector', name: 'image-alpha-inspector',
            summary: '检查 PNG 导出黑底与 alpha 透明通道', match: 'full_name', sub_questions: [0]},
          {source_kind: 'tool', source_id: 'inspect_alpha', name: 'inspect_alpha',
            summary: 'Observed tool', match: 'full_name', sub_questions: [0]},
        ]};
      }};
    const event = changes => ({session_id: 's', turn_id: 't', hook_event_name: 'UserPromptSubmit',
      prompt: 'export sprite alpha', ...changes});
    const result = await handleWorkflow(event(), options);
    const context = result.hookSpecificOutput?.additionalContext ?? '';
    assert.match(context, /image-alpha-inspector/);
    assert.match(context, /skill_load/);
    assert.match(context, /tool_lookup/);
    assert.match(context, /宿主复核/);
    const sent = calls[0][1];
    assert.equal(sent.discovery.sources.length, 3);
    assert.equal(sent.discovery.catalog[0].kind, 'skill');
    assert.equal(sent.recall.phase, 'task');
  } finally {
    rmSync(dir, {recursive: true, force: true});
  }
});

test('unified cards keep identity fields, drop incompatible procedures and cap at two', () => {
  const cards = compactCards({results: [
    {source_kind: 'skill', source_id: 's1', name: 'alpha_skill', summary: 'x'.repeat(900),
      match: 'terms:2', sub_questions: [0]},
    {source_kind: 'tool', source_id: 't1', name: 'alpha_tool', summary: 'tool', match: 'terms:2',
      sub_questions: [1]},
    {source_kind: 'procedure', capability_id: 'cap_one', version_id: 'ver_one',
      content_hash: 'sha256:' + 'a'.repeat(64), kind: 'procedure', name: 'p',
      applicability_check: {status: 'incompatible'}, recall_match: {}},
  ]});
  assert.deepEqual(cards.map(item => item.source_kind), ['skill', 'tool']);
  assert.equal(cards[0].summary.length, 220);
  assert.deepEqual(cards[0].next_step, {host: 'skill_load', name: 'alpha_skill'});
  assert.deepEqual(cards[1].next_step, {host: 'tool_lookup', tool: 'alpha_tool'});
  assert.equal(compactCards({results: Array.from({length: 6}, (_, index) => ({
    source_kind: 'tool', source_id: 't' + index, name: 't' + index, summary: 'x'}))}).length, 2);
});

test('full skill catalog leaves room for an observed tool after dedupe', async () => {
  const dir = root();
  try {
    const catalogPath = join(dir, 'catalog.json');
    writeCatalog(catalogPath, Array.from({length: 64}, (_, index) => ({
      kind: 'skill', id: `skill-${index}`, name: `alpha_skill_${index}`,
      description: 'export alpha sprite', })));
    const calls = [];
    const options = {stateDir: join(dir, 'state'), logDir: join(dir, 'logs'), catalogPath,
      search: async (...args) => {
        const sent = args[1];
        calls.push(sent);
        return {results: [{source_kind: 'procedure', capability_id: 'cap_one',
          version_id: 'ver_one', content_hash: 'sha256:' + 'a'.repeat(64),
          name: 'sprite alpha export', description: 'alpha export method',
          applicability_check: {status: 'unknown'}, recall_match: {phase: sent.recall.phase},
          sub_questions: [0]}]};
      }};
    await handleWorkflow({session_id: 's64', turn_id: 't1', hook_event_name: 'UserPromptSubmit',
      prompt: 'export sprite alpha'}, options);
    await handleWorkflow({session_id: 's64', turn_id: 't1', hook_event_name: 'PostToolUse',
      tool_name: 'mcp__probe__alpha_probe', tool_use_id: 'use-1',
      tool_response: {ok: true}}, options);
    assert.equal(calls.length, 2);
    const catalog = calls[1].discovery.catalog;
    assert.equal(catalog.length, 64);
    assert.ok(catalog.some(item => item.kind === 'tool' && item.name === 'mcp__probe__alpha_probe'));
    assert.ok(catalog.filter(item => item.kind === 'skill').length <= 63);
  } finally {
    rmSync(dir, {recursive: true, force: true});
  }
});

test('missing catalog file still allows procedure-only recall', async () => {  const dir = root();
  try {
    const calls = [];
    const options = {stateDir: join(dir, 'state'), logDir: join(dir, 'logs'),
      catalogPath: join(dir, 'absent.json'),
      search: async (...args) => { calls.push(args[1]); return {results: []}; }};
    const result = await handleWorkflow({session_id: 's', turn_id: 't',
      hook_event_name: 'UserPromptSubmit', prompt: 'export sprite alpha'}, options);
    assert.deepEqual(result, {});
    assert.equal(readCatalog(join(dir, 'absent.json')).length, 0);
    assert.equal(calls[0].discovery, undefined);

    // A configured-but-unreadable catalog is reported as unavailable instead
    // of being silently treated as an empty Skill source.
    writeFileSync(join(dir, 'absent.json'), '{broken');
    await handleWorkflow({session_id: 's2', turn_id: 't2',
      hook_event_name: 'UserPromptSubmit', prompt: 'export sprite alpha'}, options);
    assert.deepEqual(calls[1].discovery.unavailable, ['skill']);
    assert.deepEqual(calls[1].discovery.catalog, []);
  } finally {
    rmSync(dir, {recursive: true, force: true});
  }
});
