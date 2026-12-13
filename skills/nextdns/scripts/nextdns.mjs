#!/usr/bin/env node
import { parseArgs } from 'node:util';
import { domainToASCII, pathToFileURL } from 'node:url';
import { isIP } from 'node:net';
import { homedir } from 'node:os';
import path from 'node:path';
import fs from 'node:fs/promises';
import { randomUUID } from 'node:crypto';

const API_ORIGIN = 'https://api.nextdns.io';
const STATE_DIRECTORY = path.join(homedir(), '.local/state/nextdns');
const DEFAULT_KEY_FILE = '/opt/projects/secrets/nextdns_api_key';
const LOG_SIZE_LIMIT = 1024 * 1024;

export class OperationError extends Error {
  constructor(message, context = {}) {
    super(message);
    this.name = 'OperationError';
    this.context = context;
  }
}

export function normalizeDomain(value) {
  const input = String(value ?? '').trim().toLowerCase().replace(/\.$/, '');
  if (/[\/\\:@?#*\s]/u.test(input)) {
    throw new OperationError('Supply a domain such as example.com, without a URL, path, port, or wildcard.');
  }
  const domain = domainToASCII(input);
  if (!domain || domain.length > 253 || !domain.includes('.') || isIP(domain) ||
      domain.split('.').some(label => !/^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/.test(label))) {
    throw new OperationError('Supply a domain such as example.com, without a URL, path, port, or wildcard.');
  }
  return domain;
}

function entries(response) {
  if (!Array.isArray(response?.data)) throw new OperationError('NextDNS returned an unexpected list response.');
  return response.data;
}

function overlaps(left, right) {
  return left === right || left.endsWith(`.${right}`) || right.endsWith(`.${left}`);
}

export class NextDNS {
  constructor(apiKey, { fetchImpl = fetch } = {}) {
    this.apiKey = apiKey;
    this.fetchImpl = fetchImpl;
  }

  async request(method, resource, { query = {}, body } = {}) {
    const url = new URL(resource, API_ORIGIN);
    for (const [key, value] of Object.entries(query)) {
      if (value !== undefined) url.searchParams.set(key, String(value));
    }
    const context = { surface: url.hostname, operation: `${method} ${url.pathname}` };
    let response;
    try {
      response = await this.fetchImpl(url, {
        method, redirect: 'error', signal: AbortSignal.timeout(15000),
        headers: { 'X-Api-Key': this.apiKey, Accept: 'application/json',
          'User-Agent': 'NextDNS-Agent-Client/1.0', ...(body ? { 'Content-Type': 'application/json' } : {}) },
        ...(body ? { body: JSON.stringify(body) } : {}),
      });
    } catch {
      throw new OperationError('NextDNS request failed or timed out. Inspect server state before retrying a write.', context);
    }
    context.status = response.status;
    const text = await response.text();
    let result = null;
    if (text) {
      try { result = JSON.parse(text); }
      catch { throw new OperationError(`NextDNS returned a non-JSON response (HTTP ${response.status}).`, context); }
    }
    if (!response.ok || result?.errors?.length) {
      const codes = Array.isArray(result?.errors) ? result.errors.map(error => error.code).filter(Boolean) : [];
      throw new OperationError(`NextDNS rejected the request (HTTP ${response.status}${codes.length ? `; ${codes.join(', ')}` : ''}).`, context);
    }
    return result;
  }

  async setBlocked(profile, input, active, record = async () => {}) {
    const domain = normalizeDomain(input);
    const resource = `/profiles/${encodeURIComponent(profile)}/denylist`;
    const list = entries(await this.request('GET', resource));
    const current = list.find(entry => entry.id === domain);
    if (active) {
      const allowed = entries(await this.request('GET', `/profiles/${encodeURIComponent(profile)}/allowlist`));
      const conflicts = allowed.filter(entry => entry.active && overlaps(entry.id, domain));
      if (conflicts.length) throw new OperationError(`Allowlist entries overlap this domain: ${conflicts.map(entry => entry.id).join(', ')}. No change was made.`);
    }
    if ((!current && !active) || current?.active === active) {
      return { profile, domain, denylistEntryActive: active, changed: false };
    }
    const change = { profile, domain, before: current?.active ?? null, after: active, requestId: randomUUID() };
    await record({ ...change, outcome: 'pending' });
    if (current) await this.request('PATCH', `${resource}/${encodeURIComponent(domain)}`, { body: { active } });
    else await this.request('POST', resource, { body: { id: domain, active } });
    const verified = entries(await this.request('GET', resource)).find(entry => entry.id === domain);
    if (!verified || verified.active !== active) {
      throw new OperationError('The Denylist entry did not match the requested state after the write.', {
        surface: 'api.nextdns.io', operation: 'verify Denylist', profile, domain,
      });
    }
    await record({ ...change, outcome: 'verified' });
    return { profile, domain, denylistEntryActive: active, changed: true };
  }
}

async function readConfiguration(directory) {
  try { return JSON.parse(await fs.readFile(path.join(directory, 'configuration.json'), 'utf8')); }
  catch (error) { if (error.code === 'ENOENT') return {}; throw error; }
}

async function writeConfiguration(directory, configuration) {
  await fs.mkdir(directory, { recursive: true, mode: 0o700 });
  const temporary = path.join(directory, `configuration.${randomUUID()}.tmp`);
  try {
    await fs.writeFile(temporary, `${JSON.stringify(configuration, null, 2)}\n`, { mode: 0o600, flag: 'wx' });
    await fs.rename(temporary, path.join(directory, 'configuration.json'));
  } finally { await fs.unlink(temporary).catch(error => { if (error.code !== 'ENOENT') throw error; }); }
}

export async function appendRecord(directory, filename, record) {
  await fs.mkdir(directory, { recursive: true, mode: 0o700 });
  const file = path.join(directory, filename);
  try {
    if ((await fs.stat(file)).size >= LOG_SIZE_LIMIT) await fs.rename(file, `${file}.1`);
  } catch (error) { if (error.code !== 'ENOENT') throw error; }
  await fs.appendFile(file, `${JSON.stringify({ timestamp: new Date().toISOString(), ...record })}\n`, { mode: 0o600 });
}

async function readKey(file) {
  let metadata;
  try { metadata = await fs.stat(file); }
  catch (error) {
    if (error.code === 'ENOENT') throw new OperationError(`NextDNS API access is not configured: missing key file ${file}.`);
    throw error;
  }
  if (!metadata.isFile() || (metadata.mode & 0o077) || metadata.uid !== process.getuid()) {
    throw new OperationError('The API key must be in a regular file owned by this user, with mode 0600.');
  }
  const key = (await fs.readFile(file, 'utf8')).trim();
  if (!/^[!-~]+$/.test(key)) throw new OperationError('The API key file is empty or has an invalid format.');
  return key;
}

export async function run(argv, { stateDirectory = STATE_DIRECTORY, fetchImpl = fetch } = {}) {
  const { values, positionals } = parseArgs({ args: argv, allowPositionals: true, options: {
    help: { type: 'boolean' }, profile: { type: 'string' }, 'key-file': { type: 'string' },
    from: { type: 'string' }, to: { type: 'string' }, limit: { type: 'string' },
    cursor: { type: 'string' }, device: { type: 'string' }, search: { type: 'string' },
    status: { type: 'string' }, raw: { type: 'boolean' },
  } });
  if (values.help || !positionals.length) return { usage: 'nextdns.mjs profiles | configure --profile ID | profile | logs [--from=-1h --limit 100 --search DOMAIN --device ID --status blocked --cursor VALUE --raw] | denylist | block DOMAIN | unblock DOMAIN; optional --profile ID --key-file PATH' };
  const [command, domain, ...extra] = positionals;
  if (!['profiles', 'configure', 'profile', 'logs', 'denylist', 'block', 'unblock'].includes(command) || extra.length ||
      (['block', 'unblock'].includes(command) ? !domain : domain !== undefined)) {
    throw new OperationError('Invalid command or arguments; use --help.');
  }
  const configuration = await readConfiguration(stateDirectory);
  const keyFile = path.resolve(values['key-file'] ?? configuration.keyFile ?? DEFAULT_KEY_FILE);
  const client = new NextDNS(await readKey(keyFile), { fetchImpl });
  if (command === 'profiles') return client.request('GET', '/profiles');
  const profile = values.profile ?? (command === 'configure' ? undefined : configuration.profile);
  if (!profile || !/^[a-zA-Z0-9_-]{1,64}$/.test(profile)) {
    throw new OperationError('Select the intended profile with --profile ID, or configure a default.');
  }
  const resource = `/profiles/${encodeURIComponent(profile)}`;
  if (command === 'configure') {
    const selected = entries(await client.request('GET', '/profiles')).find(entry => entry.id === profile);
    if (!selected) throw new OperationError('The selected profile is not accessible with this API key.');
    await writeConfiguration(stateDirectory, { ...configuration, profile, keyFile });
    return { profile, name: selected.name, role: selected.role, configured: true };
  }
  if (command === 'profile') return client.request('GET', resource);
  if (command === 'denylist') return client.request('GET', `${resource}/denylist`);
  if (command === 'logs') {
    const limit = Number(values.limit ?? 100);
    if (!Number.isInteger(limit) || limit < 10 || limit > 1000) throw new OperationError('Log limit must be an integer from 10 to 1000.');
    if (values.status && !['default', 'error', 'blocked', 'allowed', 'rewritten', 'relayed'].includes(values.status)) {
      throw new OperationError('Unsupported DNS query status.');
    }
    return client.request('GET', `${resource}/logs`, { query: {
      from: values.from ?? '-1h', to: values.to, limit, cursor: values.cursor, device: values.device,
      search: values.search, status: values.status, raw: values.raw ? 1 : undefined,
    } });
  }
  return client.setBlocked(profile, domain, command === 'block', record => appendRecord(stateDirectory, 'changes.jsonl', record));
}

if (process.argv[1] && import.meta.url === pathToFileURL(await fs.realpath(process.argv[1])).href) {
  try { console.log(JSON.stringify(await run(process.argv.slice(2)), null, 2)); }
  catch (error) {
    const record = { surface: 'nextdns-cli', operation: process.argv[2] ?? 'startup', message: error.message, ...error.context };
    try { await appendRecord(STATE_DIRECTORY, 'failures.jsonl', record); }
    catch { console.error('Could not persist the NextDNS failure record.'); }
    console.error(JSON.stringify({ error: record.message, ...error.context }));
    process.exitCode = 1;
  }
}
