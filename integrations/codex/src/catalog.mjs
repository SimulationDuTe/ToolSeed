/**
 * Host skill catalog export for the Codex adapter.
 *
 * `skills/list` is only called by the explicit refresh entry point, never by the
 * hook hot path. The resulting file holds names and short descriptions only:
 * no paths, no bodies, no instructions. Hook recall reads it as untrusted
 * metadata and still requires the host to confirm availability.
 */
import {mkdirSync, readFileSync, renameSync, writeFileSync} from 'node:fs';
import {dirname, join} from 'node:path';
import {parseArgs} from 'node:util';
import {queryCodexAppServer} from './app-server-client.mjs';
import {findCodexBinary} from './install.mjs';
import {resolveCodexHome} from './paths.mjs';

export const CATALOG_VERSION = 1;
export const MAX_ENTRIES = 64;
export const MAX_ID = 128;
export const MAX_NAME = 128;
export const MAX_DESCRIPTION = 220;

const clean = (value, limit) => typeof value === 'string' ? value.trim().slice(0, limit) : '';

export function defaultCatalogPath(codexHome) {
  return join(codexHome, 'toolseed-catalog.json');
}

function normalizeEntry(item) {
  if (!item || typeof item !== 'object' || Array.isArray(item)) return undefined;
  const keys = Object.keys(item);
  if (keys.some(key => !['kind', 'id', 'name', 'description'].includes(key))) return undefined;
  const kind = item.kind;
  if (kind !== 'skill' && kind !== 'tool') return undefined;
  const id = clean(item.id, MAX_ID);
  const name = clean(item.name, MAX_NAME);
  if (!id || !name) return undefined;
  return {kind, id, name, description: clean(item.description, MAX_DESCRIPTION)};
}

/** Read a catalog file and report whether a configured file could not be used. */
export function readCatalogState(path, limit = MAX_ENTRIES) {
  if (!path) return {entries: [], unavailable: false};
  let text;
  try {
    text = readFileSync(path, 'utf8').replace(/^\uFEFF/, '');
  } catch (error) {
    // A never-exported catalog is simply unconfigured; any other read error is
    // reported so the unified result can say the source is unavailable.
    return {entries: [], unavailable: error?.code !== 'ENOENT'};
  }
  let body;
  try {
    body = JSON.parse(text);
  } catch {
    return {entries: [], unavailable: true};
  }
  const entries = Array.isArray(body) ? body : Array.isArray(body?.entries) ? body.entries : [];
  const seen = new Set();
  const kept = [];
  for (const item of entries) {
    if (kept.length >= limit) break;
    const entry = normalizeEntry(item);
    if (!entry || seen.has(`${entry.kind}:${entry.id}`)) continue;
    seen.add(`${entry.kind}:${entry.id}`);
    kept.push(entry);
  }
  return {entries: kept, unavailable: false};
}

/** Read a catalog file; a missing or malformed file simply yields no entries. */
export function readCatalog(path) {
  return readCatalogState(path).entries;
}

export function skillEntries(skills) {
  const seen = new Set();
  const entries = [];
  for (const skill of Array.isArray(skills) ? skills : []) {
    if (skill?.enabled !== true || skill?.scope !== 'user') continue;
    const name = clean(skill?.name, MAX_NAME);
    if (!name || seen.has(name)) continue;
    seen.add(name);
    entries.push({kind: 'skill', id: name, name, description: clean(skill?.description, MAX_DESCRIPTION)});
  }
  return entries;
}

export function toolEntries(names) {
  const seen = new Set();
  const entries = [];
  for (const value of Array.isArray(names) ? names : []) {
    const name = clean(value, MAX_NAME);
    if (!name || seen.has(name)) continue;
    seen.add(name);
    entries.push({
      kind: 'tool',
      id: name,
      name,
      description: 'Observed tool name in this Codex session; the host must still confirm its definition.',
    });
  }
  return entries;
}

export function writeCatalog(path, entries) {
  mkdirSync(dirname(path), {recursive: true});
  const body = JSON.stringify({version: CATALOG_VERSION,
    generated_at: new Date().toISOString(), entries: entries.slice(0, MAX_ENTRIES)}, null, 2);
  const temporary = `${path}.tmp`;
  writeFileSync(temporary, `${body}\n`, {encoding: 'utf8', mode: 0o600});
  renameSync(temporary, path);
  return body.length;
}

function flatten(data, key) {
  if (!Array.isArray(data)) return [];
  return data.flatMap(entry => Array.isArray(entry?.[key]) ? entry[key] : []);
}

/** Explicit refresh: the only path that starts the Codex app-server. */
export async function refreshSkillsCatalog(options = {}) {
  const codexHome = resolveCodexHome(options.codexHome);
  const cwd = options.cwd ?? process.cwd();
  const out = options.out ?? defaultCatalogPath(codexHome);
  const codex = options.codex ?? findCodexBinary();
  if (!codex) throw new Error('Codex binary not found');
  const query = await (options.query ?? queryCodexAppServer)({
    codex,
    codexHome,
    cwd,
    calls: [{method: 'skills/list', params: {cwds: [cwd], forceReload: true}}],
  });
  const skills = flatten(query.results[0]?.response?.result?.data, 'skills');
  const entries = skillEntries(skills);
  writeCatalog(out, entries);
  return {ok: true, ok_count: entries.length, out, codex_version: query.version ?? null,
    seen: skills.length, entries};
}

async function main() {
  const {values} = parseArgs({
    strict: false,
    options: {
      'codex-home': {type: 'string'},
      codex: {type: 'string'},
      cwd: {type: 'string'},
      out: {type: 'string'},
      json: {type: 'boolean', default: false},
    },
  });
  try {
    const result = await refreshSkillsCatalog({
      codexHome: values['codex-home'], codex: values.codex, cwd: values.cwd, out: values.out,
    });
    process.stdout.write(values.json
      ? `${JSON.stringify({...result, entries: result.entries.map(item => ({name: item.name}))})}\n`
      : `catalog: ${result.out} (${result.ok_count} user skills)\n`);
    process.exitCode = 0;
  } catch (error) {
    process.stdout.write(`${JSON.stringify({ok: false, error: error?.message ?? 'refresh failed'})}\n`);
    process.exitCode = 1;
  }
}

if (process.argv[1]?.endsWith('catalog.mjs')) await main();
