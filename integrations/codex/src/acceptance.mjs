import {readFileSync} from 'node:fs';
import {isPlainObject, toolseedBody} from './opportunities.mjs';

const TOOL = /^[A-Za-z0-9_.:/-]{1,128}$/;
const PATH = /^[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)*$/;
const MAX_BYTES = 16_384;
const MAX_CONDITIONS = 24;

function strings(value, pattern, maximum) {
  return Array.isArray(value) && value.length <= maximum
    && value.every(item => typeof item === 'string' && pattern.test(item));
}

/**
 * Validate a host-provided acceptance signal. The host decides the tool name
 * and the structured success conditions; this adapter never infers success
 * from an exit code, arbitrary output or model prose.
 */
export function normalizeAcceptance(value) {
  if (!isPlainObject(value) || !TOOL.test(value.tool ?? '')
      || !isPlainObject(value.success)) return undefined;
  const equals = value.success.equals ?? {};
  const required = value.success.required ?? [];
  if (!isPlainObject(equals) || Object.keys(equals).length > MAX_CONDITIONS
      || !Object.entries(equals).every(([path, expected]) => PATH.test(path)
        && ['string', 'number', 'boolean'].includes(typeof expected))
      || !strings(required, PATH, MAX_CONDITIONS)) return undefined;
  // A config with neither an equality check nor a required field would accept
  // any response from the named tool. Treat that as unconfigured.
  if (Object.keys(equals).length === 0 && required.length === 0) return undefined;
  return {tool: value.tool, equals, required: [...new Set(required)]};
}

/** Missing or malformed host configuration is deliberately unconfigured. */
export function loadAcceptanceConfig(path) {
  if (!path) return undefined;
  try {
    const text = readFileSync(path, 'utf8');
    if (Buffer.byteLength(text) > MAX_BYTES) return undefined;
    return normalizeAcceptance(JSON.parse(text.replace(/^\uFEFF/, '')));
  } catch {
    return undefined;
  }
}

function readPath(value, path) {
  let current = value;
  for (const part of path.split('.')) {
    if (!isPlainObject(current) || !Object.hasOwn(current, part)) return undefined;
    current = current[part];
  }
  return current;
}

function explicitFailure(value) {
  if (!isPlainObject(value)) return false;
  if (value.ok === false || value.success === false
      || value.isError === true || value.is_error === true) return true;
  if (value.error !== undefined && value.error !== null && value.error !== ''
      && value.error !== false) return true;
  if (['failed', 'error', 'rejected'].includes(value.status)) return true;
  const exit = value.exitCode ?? value.exit_code;
  if (typeof exit === 'number' && Number.isSafeInteger(exit) && exit !== 0) return true;
  if (typeof exit === 'string' && /^-?\d{1,6}$/.test(exit.trim()) && Number(exit) !== 0) return true;
  return false;
}

/** True when the response itself says it failed, even if success fields coexist. */
export function hasExplicitFailure(toolResponse) {
  const direct = isPlainObject(toolResponse) ? toolResponse : undefined;
  const body = toolseedBody(toolResponse);
  const nested = isPlainObject(direct?.result) ? direct.result : undefined;
  return explicitFailure(body) || explicitFailure(direct) || explicitFailure(nested);
}

export function isAcceptanceSuccess(acceptance, toolName, toolResponse) {
  if (!acceptance || toolName !== acceptance.tool) return false;
  if (hasExplicitFailure(toolResponse)) return false;
  const body = toolseedBody(toolResponse);
  if (!isPlainObject(body)) return false;
  for (const [path, expected] of Object.entries(acceptance.equals)) {
    if (readPath(body, path) !== expected) return false;
  }
  for (const path of acceptance.required) {
    const value = readPath(body, path);
    if (value === undefined || value === null || value === '') return false;
  }
  return true;
}
