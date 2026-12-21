#!/usr/bin/env node
import {appendFileSync, readFileSync} from 'node:fs';
import {join} from 'node:path';
import {parseArgs} from 'node:util';
import {handlePostToolUse} from './opportunities.mjs';
import {handleWorkflow, workflowCanceled} from './workflow.mjs';
import {loadAcceptanceConfig} from './acceptance.mjs';
import {defaultLogDir, defaultStateDir, resolveCodexHome} from './paths.mjs';

function trace(line) {
  const path = process.env.TOOLSEED_CODEX_TRACE;
  if (!path) return;
  try {
    appendFileSync(path, `${new Date().toISOString()} ${line}\n`);
  } catch {
    // Trace output is diagnostic only.
  }
}

function parseOptions(argv) {
  const {values} = parseArgs({
    args: argv,
    strict: false,
    options: {
      'mcp-server': {type: 'string', default: 'toolseed'},
      threshold: {type: 'string', default: '3'},
      'state-dir': {type: 'string'},
      'log-dir': {type: 'string'},
      'codex-home': {type: 'string'},
      'no-log': {type: 'boolean', default: false},
      python: {type: 'string'},
      'data-dir': {type: 'string'},
      namespace: {type: 'string'},
      catalog: {type: 'string'},
      'no-recall': {type: 'boolean', default: false},
      'no-learning': {type: 'boolean', default: false},
      'acceptance-config': {type: 'string'},
    },
  });
  const threshold = Number(values.threshold);
  const codexHome = resolveCodexHome(values['codex-home']);
  const acceptancePath = values['acceptance-config'] ? String(values['acceptance-config'])
    : process.env.TOOLSEED_CODEX_ACCEPTANCE || join(codexHome, 'toolseed-acceptance.json');
  return {
    mcpServer: String(values['mcp-server'] || 'toolseed'),
    threshold: Number.isSafeInteger(threshold) && threshold >= 1 && threshold <= 20 ? threshold : 3,
    python: values.python,
    dataDir: values['data-dir'],
    namespace: values.namespace ?? process.env.TOOLSEED_NAMESPACE,
    recall: !values['no-recall'],
    learning: !values['no-learning'],
    acceptance: loadAcceptanceConfig(acceptancePath),
    codexHome,
    // The catalog location is fixed by process configuration, never by a model
    // search argument. A missing file simply means no host summaries.
    catalogPath: values.catalog ? String(values.catalog)
      : process.env.TOOLSEED_CODEX_CATALOG || join(codexHome, 'toolseed-catalog.json'),
    stateDir: values['state-dir'] ? String(values['state-dir']) : defaultStateDir(resolveCodexHome(values['codex-home'])),
    logDir: values['no-log'] ? undefined
      : values['log-dir'] ? String(values['log-dir']) : defaultLogDir(resolveCodexHome(values['codex-home'])),
  };
}

function readInput() {
  try {
    const text = readFileSync(0, 'utf8').replace(/^\uFEFF/, '');
    trace(`stdin_bytes=${Buffer.byteLength(text)}`);
    if (!text.trim()) return {};
    const parsed = JSON.parse(text);
    if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
      trace(`event=${parsed.hook_event_name} tool=${parsed.tool_name} `
        + `response_type=${typeof parsed.tool_response} `
        + `response_keys=${parsed.tool_response && typeof parsed.tool_response === 'object'
          ? JSON.stringify(Object.keys(parsed.tool_response).slice(0, 12)) : 'none'}`);
      return parsed;
    }
    return {};
  } catch (error) {
    trace(`stdin_error=${error?.name ?? 'Error'}`);
    return {};
  }
}

async function main() {
  let output = {};
  let options;
  trace(`invoked ${JSON.stringify(process.argv.slice(2))}`);
  try {
    options = parseOptions(process.argv.slice(2));
  } catch {
    process.stdout.write('{}');
    return;
  }
  try {
    const input = readInput();
    // Compute the independent opportunity hint first so the workflow can
    // budget the exact final additionalContext, including a threshold-1 L1
    // hint that is appended after the workflow's own recall parts.
    const canceled = workflowCanceled(input, options);
    const opportunity = canceled ? {} : await handlePostToolUse(input, options);
    const opportunityContext = opportunity.hookSpecificOutput?.additionalContext;
    const workflow = await handleWorkflow(input, {...options, finalContextSuffix: opportunityContext});
    const parts = [workflow, opportunity].map(value => value.hookSpecificOutput?.additionalContext).filter(Boolean);
    output = parts.length ? {hookSpecificOutput: {hookEventName: input.hook_event_name,
      additionalContext: parts.join('\n\n')}} : {};
    if (workflowCanceled(input, options)) output = {};
    trace(`context_bytes=${Buffer.byteLength(output.hookSpecificOutput?.additionalContext ?? '')}`);
  } catch (error) {
    trace(`handler_error=${error?.name ?? 'Error'}`);
    output = {};
  }
  process.stdout.write(JSON.stringify(output));
}

await main();
