import {existsSync, mkdirSync, readFileSync, writeFileSync} from 'node:fs';
import {join} from 'node:path';
import {appendEvent, shortId} from './logging.mjs';
import {extractStructuredFailure, extractToolseedKind, isPlainObject, toolseedBody} from './opportunities.mjs';
import {isAcceptanceSuccess} from './acceptance.mjs';
import {compactCards, createRecallSearch, recallHint, supplementalHint, supplementalProcedureCard, taskQuery} from './recall.mjs';
import {defaultCatalogPath, readCatalogState, toolEntries} from './catalog.mjs';
import {pruneStaleStates, saveState, sha256, withStateLock} from './state.mjs';

import {createLearningState, deliveryReference, restoreLearningState, reduceLearning, nextLearningHint, learningReason} from '../../shared/learning-state.mjs';

const NAME = /^[A-Za-z0-9_.:/-]{1,128}$/;
const VERSION = /^ver_[A-Za-z0-9_-]{1,120}$/;
const QUERY_CHARS = /^[A-Za-z0-9_\-\u3400-\u9fff ]*$/;
const MAX_OPENED_PROCEDURES = 2;
const MAX_READ_VERSIONS = 8;
const MAX_RECALL_CONTEXT_BYTES = 2400;
export const WORKFLOW_EVENTS = ['UserPromptSubmit', 'PostToolUse', 'Interrupt', 'SessionEnd'];

export function hasWorkflowHooks(hooks) {
  const events = new Set(hooks.map(item => item.eventName));
  return ['userPromptSubmit', 'postToolUse', 'interrupt', 'sessionEnd'].every(event => events.has(event));
}

export function workflowCanceled(input, {stateDir} = {}) {
  if (!stateDir || !input?.session_id || !input?.turn_id) return false;
  return existsSync(join(stateDir, `cancel-${sha256(input.session_id + '\0' + input.turn_id).slice(0, 32)}.json`));
}

function fresh(turn, learning = createLearningState(turn)) {
  return {v: 2, turn, learning, taskQuery: '', seen: [], tools: [],
    queries: [], surfaced: [], searches: 0, recallFailed: false, promptHash: null,
    errorGroups: [], canceled: false, openedProcedures: [], readVersions: [],
    supplementalAttempted: false, supplementalSent: false};
}

// Only the desensitized keyword extract is persisted, so the restore path
// checks its shape instead of trusting whatever is on disk.
function restoredQuery(value) {
  return typeof value === 'string' && value.length <= 600 && QUERY_CHARS.test(value) ? value : '';
}

function read(path) {
  try {
    const state = JSON.parse(readFileSync(path, 'utf8'));
    if (typeof state.turn !== 'string' || !Array.isArray(state.seen) || !Array.isArray(state.queries)
        || !Array.isArray(state.tools) || !Array.isArray(state.surfaced) || !Array.isArray(state.errorGroups)
        || !Number.isSafeInteger(state.searches)) return undefined;
    const restore = learning => ({...fresh(state.turn, learning),
      taskQuery: restoredQuery(state.taskQuery),
      seen: state.seen.filter(item => /^[a-f0-9]{64}$/.test(item)).slice(0, 256),
      tools: state.tools.filter(item => typeof item === 'string' && NAME.test(item)).slice(0, 64),
      queries: state.queries.filter(item => /^[a-f0-9]{64}$/.test(item)).slice(0, 3),
      surfaced: state.surfaced.filter(item => typeof item === 'string'
        && /^[A-Za-z0-9:_-]{1,160}$/.test(item)).slice(0, 8),
      errorGroups: state.errorGroups.filter(item => typeof item === 'string' && item.length <= 240).slice(0, 16),
      searches: Math.max(0, Math.min(state.searches, 3)), recallFailed: state.recallFailed === true,
      promptHash: /^[a-f0-9]{64}$/.test(state.promptHash ?? '') ? state.promptHash : null,
      openedProcedures: (Array.isArray(state.openedProcedures) ? state.openedProcedures : [])
        .filter(item => typeof item === 'string' && VERSION.test(item)).slice(0, MAX_OPENED_PROCEDURES),
      readVersions: (Array.isArray(state.readVersions) ? state.readVersions : [])
        .filter(item => typeof item === 'string' && VERSION.test(item)).slice(0, MAX_READ_VERSIONS),
      supplementalAttempted: state.supplementalAttempted === true,
      supplementalSent: state.supplementalSent === true,
      canceled: state.canceled === true});
    if (state.v === 2) return restore(restoreLearningState(state.learning, state.turn));
    if (state.v === 1) {
      const learning = createLearningState(state.turn);
      for (const [index, delivery] of (state.reuses ?? []).slice(0, 4).entries()) {
        Object.assign(learning, reduceLearning(learning, {type: 'tool_result', id: 'legacy-' + index,
          kind: 'delivery', delivery}).state);
      }
      learning.canceled = state.canceled === true;
      return restore(learning);
    }
  } catch { /* Missing or malformed state starts empty. */ }
  return undefined;
}

export function learningHint(server, reason) {
  return `ToolSeed 经验提炼提示：${reason}。结合当前任务判断是跳过、复用、修订原能力还是提炼新能力；不要为积累而积累。\n`
    + `先通过 Codex 的 Skill 机制读取已安装 toolseed/SKILL.md。已有等价检索可复用；需要时调用 mcp__${server}__toolbox_search。仅当方法、已验证的错误边界或工具用法确有复用价值时，用 mcp__${server}__toolbox_learn 留下方法、适用条件、验证检查与避坑经验。不要保存原始对话、隐藏推理、敏感数据，或把未验证的修复当成有效方案。观察和任务成功分开；无需为了跳过再增加推理轮次。`;
}

export function reuseHint(server, reuses) {
  return `ToolSeed 复用后更新提示：曾交付完整方法，之后又有工具活动或用户补充；这不证明方法已经采用。结合实际工作判断是否有值得回流的新观察。\n`
    + `读取 toolseed Skill 的复用更新契约；确有新观察时，用 mcp__${server}__toolbox_learn 向原能力报告具体采用、部分采用或未采用情况，写清 actions、validation 和 reuse_reason。只有实际应用支持的方法改进才提出 amendment，候选修订保留门禁。不要重复创建已有能力，也不要编造采用或成功。下面是实际交付标识，不是权限：\n`
    + JSON.stringify(reuses.map(r => ({target_capability_id: r.capability_id,
      reuse: {invocation_id: r.invocation_id, version_id: r.version_id, content_hash: r.content_hash}})));
}

function supplementalCandidate(cards, rawResults, errorCode, namespace, state) {
  if (typeof errorCode !== 'string' || !errorCode) return undefined;
  // Match Core's namespace normalization for the configured project value.
  const configuredNamespace = typeof namespace === 'string' ? namespace.trim() : '';
  const visible = new Set(configuredNamespace ? [configuredNamespace, 'global'] : ['global']);
  return cards.find(card => {
    if (card?.source_kind !== 'procedure'
        || !state.openedProcedures.includes(card.version_id)
        || !Array.isArray(card.recall_match?.error_codes)
        || !card.recall_match.error_codes.includes(errorCode)
        || state.readVersions.includes(card.version_id)) return false;
    // Compare the full namespace from the actual search result, not the
    // 40-character display copy in compactCards. If the raw result is missing,
    // do not borrow a truncated value for a scope decision.
    const raw = (Array.isArray(rawResults) ? rawResults : []).find(item =>
      item?.capability_id === card.capability_id && item?.version_id === card.version_id);
    const fullNamespace = typeof raw?.namespace === 'string' ? raw.namespace : undefined;
    return !fullNamespace || visible.has(fullNamespace);
  });
}

export async function handleWorkflow(input, options = {}) {
  const {stateDir, logDir, mcpServer = 'toolseed'} = options;
  const acceptance = isPlainObject(options.acceptance)
    && typeof options.acceptance.tool === 'string'
    && isPlainObject(options.acceptance.equals)
    && Array.isArray(options.acceptance.required)
    && (Object.keys(options.acceptance.equals).length > 0 || options.acceptance.required.length > 0)
    ? options.acceptance : undefined;
  if (!stateDir || !/^[A-Za-z0-9_-]{1,32}$/.test(mcpServer) || !isPlainObject(input) || !WORKFLOW_EVENTS.includes(input.hook_event_name)
      || typeof input.session_id !== 'string' || !input.session_id || input.session_id.length > 240) return {};
  const event = input.hook_event_name;
  const turnId = input.turn_id;
  if (event !== 'SessionEnd' && (typeof turnId !== 'string' || !turnId || turnId.length > 240)) return {};
  const turn = sha256(String(turnId)).slice(0, 32);
  const path = join(stateDir, `workflow-${sha256(input.session_id).slice(0, 32)}.json`);
  const cancel = join(stateDir, `cancel-${sha256(input.session_id + '\0' + turnId).slice(0, 32)}.json`);
  const log = (stage, extra = {}) => appendEvent(logDir, {stage, source: 'codex_hook',
    session: shortId(input.session_id), turn: shortId(turnId), ...extra});
  try {
    mkdirSync(stateDir, {recursive: true});
    if (event === 'Interrupt') writeFileSync(cancel, '{"canceled":true}\n', {mode: 0o600});
    pruneStaleStates(stateDir);
    const result = await withStateLock(path, async () => {
      let state = read(path);
      if (event === 'SessionEnd') {
        if (state) {state.canceled = true; state.taskQuery = '';
          state.learning = reduceLearning(state.learning, {type: 'session_closed'}).state; saveState(path, state);}
        return [];
      }
      if (event === 'Interrupt') {
        if (state?.turn === turn) {state.canceled = true; state.taskQuery = '';
          state.learning = reduceLearning(state.learning, {type: 'canceled'}).state; saveState(path, state);}
        log('workflow_interrupted');
        return [];
      }
      if (!state || (event === 'UserPromptSubmit' && state.turn !== turn)) {
        const learning = state ? reduceLearning(state.learning, {type: 'turn_started', turn, userInitiated: true}).state : createLearningState(turn);
        state = fresh(turn, learning);
      }
      if (state.turn !== turn || state.canceled || existsSync(cancel)) return [];
      const parts = [];
      let pendingSupplement;
      // The acceptance signal is evaluated for this Hook event only. It is not
      // persisted, so a previous batch cannot unlock a later failure.
      let acceptanceCurrent = false;
      const search = options.search ?? createRecallSearch(options);
      const catalogPath = options.catalogPath
        ?? (options.codexHome ? defaultCatalogPath(options.codexHome) : undefined);
      const hostCatalog = catalogPath ? readCatalogState(catalogPath, 256)
        : {entries: [], unavailable: false};
      const hostSkills = hostCatalog.entries;
      // A tool that just failed is not a useful tool candidate for that error
      // turn; host Skill summaries stay eligible.
      const catalogExclude = new Set();
      async function recall(query, phase, detail = {}, {allowSupplemental = false} = {}) {
        if (options.recall === false || !query || state.recallFailed || state.searches >= 3) return;
        // The last slot belongs to a structured error, which has the strongest
        // evidence; a deduplicated or undispatched chance consumes nothing.
        if (state.searches >= 2 && phase !== 'error') return;
        const key = sha256(JSON.stringify({query, phase, detail}));
        if (state.queries.includes(key)) return;
        state.queries.push(key); state.searches++;
        const controller = new AbortController();
        const timer = setTimeout(() => controller.abort(), options.timeoutMs ?? 1500);
        const monitor = setInterval(() => {if (existsSync(cancel)) controller.abort();}, 30);
        let body;
        const observed = state.tools.filter(name => !catalogExclude.has(name)).slice(-12);
        const observedEntries = toolEntries(observed);
        // Merge and dedupe before the shared 64-entry cap. Observed tools keep a
        // reserved slot so an exported Skill file at the cap cannot hide them.
        const room = Math.max(0, 64 - observedEntries.length);
        const seenEntries = new Set();
        const catalog = [];
        for (const entry of [...hostSkills.slice(0, room), ...observedEntries]) {
          const entryKey = `${entry.kind}:${entry.id}`;
          if (seenEntries.has(entryKey)) continue;
          seenEntries.add(entryKey);
          catalog.push(entry);
          if (catalog.length >= 64) break;
        }
        try {
          body = await Promise.race([Promise.resolve().then(() => search(query, {
            harnesses: ['codex'], operating_systems: [{win32: 'windows', darwin: 'macos', linux: 'linux'}[process.platform] ?? process.platform],
            required_tools: [], required_tools_complete: false,
            ...(options.namespace ? {namespace: options.namespace} : {}), recall: {phase, ...detail},
            ...(catalog.length || hostCatalog.unavailable ? {discovery: {
              sources: ['procedure', 'skill', 'tool'], catalog,
              ...(hostCatalog.unavailable ? {unavailable: ['skill']} : {}),
            }} : {}),
          }, controller.signal)).catch(() => undefined),
          new Promise(resolve => controller.signal.addEventListener('abort', () => resolve(undefined), {once: true}))]);
        } finally {clearTimeout(timer); clearInterval(monitor);}
        if (existsSync(cancel)) {state.taskQuery = ''; return;}
        if (!body) {state.recallFailed = true; log('recall_unavailable', {phase}); return;}
        const rawResults = Array.isArray(body?.results) ? body.results : [];
        const returned = compactCards(body);
        const cards = returned.filter(card => {
          const key = card.version_id ?? `${card.source_kind}:${card.source_id}`;
          return !state.surfaced.includes(key);
        });
        const errorCode = Array.isArray(detail.error_codes) ? detail.error_codes[0] : undefined;
        const supplemental = allowSupplemental && phase === 'error' && !state.supplementalSent
          ? supplementalProcedureCard(
            supplementalCandidate(returned, rawResults, errorCode, options.namespace, state),
            errorCode, mcpServer)
          : undefined;
        const delivered = cards;
        let hint;
        let supplementDeferred = false;
        if (supplemental && cards.length >= 2) {
          log('recall_supplemental_skipped', {phase, reason: 'candidate_limit'});
        } else if (supplemental) {
          supplementDeferred = true;
        }
        if (delivered.length) hint = recallHint(delivered, phase, mcpServer);
        if (!delivered.length && !supplementDeferred) {
          log('recall_searched', {phase, candidate_count: 0});
          return;
        }
        if (hint) parts.push(hint);
        state.surfaced.push(...delivered.map(card =>
          card.version_id ?? `${card.source_kind}:${card.source_id}`));
        if (phase === 'task') {
          for (const card of delivered) {
            if (card.source_kind === 'procedure' && VERSION.test(card.version_id)
                && !state.openedProcedures.includes(card.version_id)
                && state.openedProcedures.length < MAX_OPENED_PROCEDURES) {
              state.openedProcedures.push(card.version_id);
            }
          }
        }
        if (supplementDeferred) {
          // The final context may also contain a learning/reuse cue added after
          // this recall. Decide the short entry against that complete text.
          pendingSupplement = {supplemental, errorCode, phase, delivered: [...delivered]};
        } else {
          log('recall_searched', {phase, candidate_count: delivered.length});
          if (delivered.length) log('recall_context_returned', {
            phase, candidate_count: delivered.length, host_receipt: 'unknown',
            context_utf8_bytes: Buffer.byteLength(hint),
          });
        }
      }
      function finalizeSupplement() {
        if (!pendingSupplement) return;
        const {supplemental, errorCode, phase, delivered} = pendingSupplement;
        const short = supplementalHint(supplemental, errorCode, mcpServer);
        // The hook may append another context after workflow returns (for
        // example the L1 opportunity hint at --threshold 1). Budget the exact
        // final response, including that suffix and its separator, before
        // deciding whether the short entry can be delivered.
        const suffix = typeof options.finalContextSuffix === 'string' && options.finalContextSuffix
          ? options.finalContextSuffix : '';
        const finalParts = suffix ? parts.concat(short, suffix) : parts.concat(short);
        const finalText = finalParts.join('\n\n');
        const finalBytes = Buffer.byteLength(finalText);
        if (finalBytes <= MAX_RECALL_CONTEXT_BYTES) {
          parts.push(short);
          delivered.push(supplemental);
          state.supplementalSent = true;
          log('recall_searched', {
            phase, candidate_count: delivered.length, supplemental: true,
          });
          log('recall_context_returned', {
            phase, candidate_count: delivered.length, host_receipt: 'unknown',
            context_utf8_bytes: finalBytes, supplemental: true,
          });
          return;
        }
        // Keep the ordinary candidates and any learning cue untouched when the
        // complete response cannot fit the supplemental entry.
        log('recall_supplemental_skipped', {
          phase, reason: 'context_budget', context_utf8_bytes: finalBytes,
        });
        log('recall_searched', {phase, candidate_count: delivered.length});
        if (delivered.length) log('recall_context_returned', {
          phase, candidate_count: delivered.length, host_receipt: 'unknown',
          context_utf8_bytes: Buffer.byteLength((suffix ? parts.concat(suffix) : parts).join('\n\n')),
        });
      }
      function cues() {
        if (options.learning === false) return;
        const hint = nextLearningHint(state.learning);
        if (!hint) return;
        const general = hint.kind === 'general';
        // A configured acceptance workflow only unlocks the general cue on the
        // current PostToolUse event, and only while a learning opportunity is
        // still pending. Reuse feedback is intentionally not gated.
        if (general && acceptance && !acceptanceCurrent) return;
        parts.push(general ? learningHint(mcpServer, learningReason(hint.reason))
          : reuseHint(mcpServer, hint.deliveries));
        state.learning = reduceLearning(state.learning, {type: 'hint_receipt', id: hint.id,
          kind: hint.kind, status: 'returned'}).state;
        log(general ? 'learning_context_returned' : 'reuse_learning_context_returned',
          {host_receipt: 'unknown', rule: hint.reason, count: 1});
        if (general && acceptance && acceptanceCurrent) {
          log('learning_acceptance_observed', {rule: 'configured_structured_success', count: 1});
        }
      }
      if (event === 'UserPromptSubmit') {
        const promptHash = sha256(typeof input.prompt === 'string' ? input.prompt : '');
        if (state.promptHash === promptHash) return [];
        state.promptHash = promptHash;
        const query = options.recall === false ? '' : taskQuery(input.prompt);
        // The extract is kept for the later hook events of this turn only.
        state.taskQuery = query;
        await recall(query, 'task');
        state.learning = reduceLearning(state.learning, {type: 'user_message'}).state;
        cues();
      } else {
        if (typeof input.tool_use_id !== 'string' || !input.tool_use_id || !NAME.test(input.tool_name ?? '')) return [];
        const token = sha256(input.tool_use_id);
        if (state.seen.includes(token) || state.seen.length >= 256) return [];
        state.seen.push(token);
        if (acceptance && input.tool_name === acceptance.tool) {
          acceptanceCurrent = isAcceptanceSuccess(acceptance, input.tool_name, input.tool_response);
        }
        const kind = extractToolseedKind(input.tool_name, mcpServer);
        if (kind) {
          const body = toolseedBody(input.tool_response);
          const failed = Boolean(extractStructuredFailure(input.tool_name, input.tool_response));
          const delivery = !failed && body?.ok === true
            && body.execution_status === 'guidance_delivered' ? body : undefined;
          const deliveryRef = kind === 'run' ? deliveryReference(delivery) : undefined;
          if (deliveryRef && state.openedProcedures.includes(deliveryRef.version_id)
              && !state.readVersions.includes(deliveryRef.version_id)
              && state.readVersions.length < MAX_READ_VERSIONS) {
            state.readVersions.push(deliveryRef.version_id);
          }
          state.learning = reduceLearning(state.learning, {type: 'tool_result', id: token,
            kind: kind === 'run' ? 'delivery' : ['learn', 'save'].includes(kind) ? 'learning' : 'ignore', failed,
            delivery,
            accepted: body?.status === 'accepted' && typeof body.capability_id === 'string',
            feedback: body?.reuse_source ? {...body.reuse_source, capability_id: body.capability_id} : undefined}).state;
        } else if (!['run_code', 'functions.exec', `${mcpServer}_validate_revision`].includes(input.tool_name)) {
          const isNew = !state.tools.includes(input.tool_name);
          if (isNew && state.tools.length < 64) state.tools.push(input.tool_name);
          const code = extractStructuredFailure(input.tool_name, input.tool_response);
          if (code) {
            const group = input.tool_name + ':' + code;
            const firstStructuredError = state.errorGroups.length === 0;
            if (firstStructuredError) state.supplementalAttempted = true;
            if (!state.errorGroups.includes(group) && state.errorGroups.length < 16) {
              state.errorGroups.push(group);
              catalogExclude.add(input.tool_name);
              try {
                await recall(state.taskQuery || input.tool_name + ' ' + code, 'error',
                  {tool_hints: [input.tool_name], error_codes: [code]},
                  {allowSupplemental: firstStructuredError && !state.supplementalSent});
              } finally {
                catalogExclude.delete(input.tool_name);
              }
            }
          }
          if (isNew && input.tool_name.startsWith('mcp__') && !code) {
            await recall(state.taskQuery || input.tool_name, 'tools', {tool_hints: [input.tool_name]});
          }
          state.learning = reduceLearning(state.learning, {type: 'tool_result', id: token,
            kind: 'activity', tool: input.tool_name, failed: Boolean(code),
            canceled: ['ABORTED', 'ABORTED_BEFORE_DISPATCH'].includes(code)}).state;
        } else {
          state.learning = reduceLearning(state.learning, {type: 'tool_result', id: token, kind: 'ignore'}).state;
        }
        cues();
      }
      finalizeSupplement();
      if (existsSync(cancel)) {
        state.canceled = true;
        state.taskQuery = '';
        state.learning = reduceLearning(state.learning, {type: 'canceled'}).state;
        saveState(path, state); return [];
      }
      saveState(path, state);
      return parts;
    });
    return result.locked && result.value?.length ? {hookSpecificOutput: {
      hookEventName: event, additionalContext: result.value.join('\n\n')}} : {};
  } catch (error) {
    log('workflow_error', {error: error?.name ?? 'Error'});
    return {};
  }
}
