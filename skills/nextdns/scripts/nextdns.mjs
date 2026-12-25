#!/usr/bin/env node
import { parseArgs } from 'node:util';
import { domainToASCII, pathToFileURL } from 'node:url';
import { isIP, setDefaultAutoSelectFamilyAttemptTimeout } from 'node:net';
import { homedir } from 'node:os';
import path from 'node:path';
import fs from 'node:fs/promises';
import { randomUUID } from 'node:crypto';
import { setTimeout } from 'node:timers/promises';

const API_ORIGIN = 'https://api.nextdns.io';
const STATE_DIRECTORY = path.join(homedir(), '.local/state/nextdns');
const DEFAULT_KEY_FILE = '/opt/projects/secrets/nextdns_api_key';
const LOG_SIZE_LIMIT = 1024 * 1024;
const SUMMARY_TIME_LIMIT = 7000;
const READ_RETRY_DELAY = 500;
// Node allows each address 250 ms. The next address here is IPv6, which Walle cannot reach, so one
// lost packet (repeated after about 1 s) failed the request. Two attempts fit in SUMMARY_TIME_LIMIT.
const CONNECTION_ATTEMPT_LIMIT = 3000;
const SUMMARY_DEVICE_LIMIT = 24;
const SUMMARY_DOMAIN_LIMIT = 25;
const MINUTE = 60_000;
const CHICAGO_CLOCK = new Intl.DateTimeFormat('en-US', {
  timeZone: 'America/Chicago', year: 'numeric', month: '2-digit', day: '2-digit',
  hourCycle: 'h23', hour: '2-digit', minute: '2-digit', second: '2-digit',
});
const UNCONFIGURED_NOTE = 'NextDNS API key or default profile is not configured on Walle yet; absence of rows does not establish zero phone or tablet activity.';
const INTERPRETATION_NOTE = 'Isolated one-minute lookups can reflect background app refresh. Multi-minute query and content-delivery bursts across distinct clock minutes are evidence of active device use. DNS alone cannot establish what the user viewed or how long they viewed it.';
const INFRASTRUCTURE_DOMAINS = new Set([
  'icloud.com', 'icloud-content.com', 'apple.com', 'cdn-apple.com', 'mzstatic.com', 'aaplimg.com',
  'apple-dns.net', 'akadns.net', 'akamaiedge.net', 'akamai.net', 'akamaitechnologies.com', 'edgekey.net',
  'fastly-masque.net', 'app-analytics-services.com', 'app-measurement.com', 'sentry.io', 'singular.net',
  'doubleclick.net', 'doubleverify.com', 'cloudflareinsights.com', 'nextdns.io',
]);
const MULTIPART_SUFFIXES = new Set([
  'co.uk', 'org.uk', 'ac.uk', 'gov.uk', 'com.au', 'net.au', 'org.au', 'co.nz', 'org.nz',
  'co.jp', 'co.in', 'co.za', 'com.br', 'com.cn', 'com.mx', 'com.sg', 'com.tr', 'com.tw',
]);
const SERVICES = [
  ['video_or_social_feed', [
    ['youtube.com', 'youtu.be', 'googlevideo.com', 'ytimg.com', 'youtube-nocookie.com'],
    ['x.com', 'twitter.com', 'twimg.com', 't.co'],
    ['reddit.com', 'redd.it', 'redditstatic.com'],
    ['instagram.com', 'cdninstagram.com'],
    ['tiktok.com', 'tiktokcdn.com', 'tiktokcdn-us.com', 'tiktokv.com'],
  ]],
  ['food_delivery', [
    ['doordash.com', 'door.dash'], ['ubereats.com'], ['grubhub.com'], ['postmates.com'],
  ]],
];
const SERVICE_BY_DOMAIN = new Map(SERVICES.flatMap(([category, groups]) =>
  groups.flatMap(([domain, ...aliases]) => [domain, ...aliases].map(alias => [alias, { domain, category }]))
));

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

// The error code or class only: messages can carry addresses or request details.
function failureCause(error) {
  if (error?.name === 'TimeoutError' || error?.cause?.name === 'TimeoutError') return 'TimeoutError';
  const label = error?.cause?.code ?? error?.code ?? error?.cause?.name ?? error?.name;
  return typeof label === 'string' && /^[A-Za-z0-9_]{1,64}$/.test(label) ? label : 'unknown';
}

function overlaps(left, right) {
  return left === right || left.endsWith(`.${right}`) || right.endsWith(`.${left}`);
}

export class NextDNS {
  constructor(apiKey, { fetchImpl = fetch } = {}) {
    this.apiKey = apiKey;
    this.fetchImpl = fetchImpl;
  }

  async request(method, resource, { query = {}, body, signal = AbortSignal.timeout(15000) } = {}) {
    const url = new URL(resource, API_ORIGIN);
    for (const [key, value] of Object.entries(query)) {
      if (value !== undefined) url.searchParams.set(key, String(value));
    }
    const context = { surface: url.hostname, operation: `${method} ${url.pathname}` };
    const send = async () => {
      const response = await this.fetchImpl(url, {
        method, redirect: 'error', signal,
        headers: { 'X-Api-Key': this.apiKey, Accept: 'application/json',
          'User-Agent': 'NextDNS-Agent-Client/1.0', ...(body ? { 'Content-Type': 'application/json' } : {}) },
        ...(body ? { body: JSON.stringify(body) } : {}),
      });
      context.status = response.status;
      return { response, text: await response.text() };
    };
    let response, text;
    try {
      ({ response, text } = await send().catch(async error => {
        // Repeat a read once after a connection failure. A write may have taken effect.
        if (method !== 'GET' || signal.aborted) throw error;
        context.first_cause = failureCause(error);
        await setTimeout(READ_RETRY_DELAY, null, { signal });
        return send();
      }));
    } catch (error) {
      context.cause = failureCause(error);
      const note = method === 'GET' ? '' : ' Inspect server state before retrying a write.';
      throw new OperationError(`NextDNS request failed or timed out.${note}`, context);
    }
    let result = null;
    if (text) {
      try { result = JSON.parse(text); }
      catch { throw new OperationError(`NextDNS returned a non-JSON response (HTTP ${response.status}).`, context); }
    }
    if (!response.ok || result?.errors?.length) {
      const codes = Array.isArray(result?.errors) ? result.errors.map(error => error?.code).filter(code =>
        typeof code === 'string' && /^[a-z0-9_/-]{1,64}$/i.test(code) && !code.includes(this.apiKey)
      ) : [];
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

async function readKey(file, { ifMissing } = {}) {
  let metadata;
  try { metadata = await fs.stat(file); }
  catch (error) {
    if (error.code === 'ENOENT') {
      if (ifMissing) return null;
      throw new OperationError(`NextDNS API access is not configured: missing key file ${file}.`);
    }
    throw error;
  }
  if (!metadata.isFile() || (metadata.mode & 0o077) || metadata.uid !== process.getuid()) {
    throw new OperationError('The API key must be in a regular file owned by this user, with mode 0600.');
  }
  const key = (await fs.readFile(file, 'utf8')).trim();
  if (!/^[!-~]+$/.test(key)) throw new OperationError('The API key file is empty or has an invalid format.');
  return key;
}

function chicagoTime(timestamp) {
  const parts = Object.fromEntries(CHICAGO_CLOCK.formatToParts(timestamp).map(({ type, value }) => [type, value]));
  const { year, month, day, hour, minute, second } = parts;
  return `${year}-${month}-${day} ${hour}:${minute}:${second} CT`;
}

function windowBoundary(value) {
  if (/^(?:now|-[0-9]+[smhdwMy]|\d{4}-\d{2}-\d{2})$/.test(value)) return value;
  const timestamp = /^\d{1,13}$/.test(value)
    ? Number(value) * (Number(value) <= 2_147_483_647 ? 1000 : 1)
    : /^\d{4}-\d{2}-\d{2}T/.test(value) ? Date.parse(value) : NaN;
  return Number.isFinite(timestamp) ? chicagoTime(timestamp) : null;
}

function recordedDomain(value) {
  if (typeof value !== 'string') return null;
  try { return normalizeDomain(value); }
  catch { return null; }
}

function summarizeDomain(row) {
  const host = recordedDomain(row.domain);
  if (!host) return null;
  const root = recordedDomain(row.root);
  const labels = host.split('.');
  const suffix = labels.slice(-2).join('.');
  const domain = root && (host === root || host.endsWith(`.${root}`)) ? root
    : labels.slice(MULTIPART_SUFFIXES.has(suffix) ? -3 : -2).join('.');
  const subdomain = host.slice(0, -domain.length);
  if (INFRASTRUCTURE_DOMAINS.has(domain) || INFRASTRUCTURE_DOMAINS.has(suffix) ||
      /(?:^|\.)cdn\.cloudflare\.net$/.test(host) ||
      /(?:^|\.)tail[0-9a-f]+\.ts\.net$/.test(host) ||
      /\.(?:in-addr|ip6)\.arpa$/.test(host) ||
      /(?:^|\.)apple\.map\.fastly\.net$/.test(host) ||
      /(?:^|\.)(?:[a-z0-9-]+-pa|firebaseremoteconfigrealtime|oauthaccountmanager|play)\.googleapis\.com$/.test(host) ||
      /(?:^|\.)(?:ocsp|crl|time|ntp|push|apns|imap|pop3?|smtp)(?:\d+|-[^.]+)?\./.test(subdomain)) {
    return { background: true };
  }
  return SERVICE_BY_DOMAIN.get(domain) ?? { domain, category: 'general' };
}

function deviceLabel(value) {
  if (typeof value !== 'string') return null;
  const label = value.replace(/[\p{Cc}\p{Cf}]/gu, '').trim();
  return label && !isIP(label) ? label.slice(0, 64) : null;
}

function countActivity(activity, timestamp, status) {
  activity.queries += 1;
  activity.blocked_queries += Number(status === 'blocked');
  activity.minutes.add(Math.floor(timestamp / MINUTE));
  activity.first = Math.min(activity.first, timestamp);
  activity.last = Math.max(activity.last, timestamp);
}

function reportActivity(activity) {
  const { domain, service_category, queries, blocked_queries, minutes, first, last } = activity;
  const recent = Math.floor(last / MINUTE);
  let streak = 1;
  while (minutes.has(recent - streak)) streak += 1;
  return {
    domain, service_category, queries, active_minutes: minutes.size,
    recent_consecutive_active_minutes: streak, first_seen_ct: chicagoTime(first),
    last_seen_ct: chicagoTime(last), blocked_queries,
  };
}

function summarizeRows(rows, context) {
  const devices = new Map();
  let rows_without_domain = 0;
  for (const row of rows) {
    const timestamp = typeof row?.timestamp === 'string' ? Date.parse(row.timestamp) : NaN;
    if (!Number.isFinite(timestamp)) throw new OperationError('NextDNS returned a log entry without a valid timestamp.', context);
    const id = deviceLabel(row.device?.id);
    const name = deviceLabel(row.device?.name);
    const model = deviceLabel(row.device?.model);
    const identity = JSON.stringify(id ? [id] : [name, model]);
    if (!devices.has(identity)) devices.set(identity, {
      device: name ?? model ?? id ?? 'unattributed_device', device_id: id ?? undefined,
      domains: new Map(), foregroundMinutes: new Set(), background: 0,
    });
    const device = devices.get(identity);
    const service = summarizeDomain(row);
    if (!service) {
      rows_without_domain += 1;
    } else if (service.background) {
      device.background += 1;
    } else {
      device.foregroundMinutes.add(Math.floor(timestamp / MINUTE));
      if (!device.domains.has(service.domain)) device.domains.set(service.domain, {
        domain: service.domain, service_category: service.category, queries: 0,
        blocked_queries: 0, minutes: new Set(), first: Infinity, last: -Infinity,
      });
      countActivity(device.domains.get(service.domain), timestamp, row.status);
    }
  }
  const ranked = [...devices.values()].sort((a, b) => b.foregroundMinutes.size - a.foregroundMinutes.size);
  return {
    rows_without_domain,
    devices_omitted: Math.max(0, devices.size - SUMMARY_DEVICE_LIMIT),
    background_infrastructure_summary: { queries: ranked.reduce((total, device) => total + device.background, 0) },
    devices: ranked.slice(0, SUMMARY_DEVICE_LIMIT).map(device => ({
      device: device.device, device_id: device.device_id,
      background_infrastructure_summary: { queries: device.background },
      domains_omitted: Math.max(0, device.domains.size - SUMMARY_DOMAIN_LIMIT),
      domains: [...device.domains.values()]
        .sort((a, b) => b.minutes.size - a.minutes.size || b.queries - a.queries || a.domain.localeCompare(b.domain))
        .slice(0, SUMMARY_DOMAIN_LIMIT).map(reportActivity),
    })),
  };
}

async function summarizeLogs(client, resource, values, from, window_from) {
  const limit = Number(values.limit ?? 500);
  if (!Number.isInteger(limit) || limit < 10 || limit > 1000) throw new OperationError('Log limit must be an integer from 10 to 1000.');
  const endpoint = `${resource}/logs`;
  const context = { surface: 'api.nextdns.io', operation: 'summarize query logs' };
  const query = { from, to: values.to, limit, device: values.device };
  const signal = AbortSignal.timeout(SUMMARY_TIME_LIMIT);
  const readPage = async cursor => {
    const response = await client.request('GET', endpoint, { query: { ...query, cursor }, signal });
    const nextCursor = response?.meta?.pagination?.cursor;
    if (nextCursor != null && typeof nextCursor !== 'string') {
      throw new OperationError('NextDNS returned an invalid pagination cursor.', context);
    }
    return { rows: entries(response), cursor: nextCursor };
  };
  const first = await readPage();
  const second = first.cursor ? await readPage(first.cursor) : null;
  const rows = second ? first.rows.concat(second.rows) : first.rows;
  return {
    status: 'ok', window_from, window_to: windowBoundary(values.to ?? 'now'),
    rows_read: rows.length, more_rows_available: Boolean((second ?? first).cursor),
    ...summarizeRows(rows, context), interpretation_note: INTERPRETATION_NOTE,
  };
}

export async function run(argv, { stateDirectory = STATE_DIRECTORY, fetchImpl = fetch } = {}) {
  const { values, positionals } = parseArgs({ args: argv, allowPositionals: true, options: {
    help: { type: 'boolean' }, profile: { type: 'string' }, 'key-file': { type: 'string' },
    from: { type: 'string' }, to: { type: 'string' }, limit: { type: 'string' },
    cursor: { type: 'string' }, device: { type: 'string' }, search: { type: 'string' },
    status: { type: 'string' }, raw: { type: 'boolean' }, 'if-configured': { type: 'boolean' },
  } });
  if (values.help || !positionals.length) return { usage: 'nextdns.mjs profiles | configure --profile ID | profile | logs [--from=-1h --limit 100 --search DOMAIN --device ID --status blocked --cursor VALUE --raw] | summary [--if-configured --from=-45m --to=TIME --limit 500 --device ID] | denylist | block DOMAIN | unblock DOMAIN; optional --profile ID --key-file PATH' };
  const [command, domain, ...extra] = positionals;
  if (!['profiles', 'configure', 'profile', 'logs', 'summary', 'denylist', 'block', 'unblock'].includes(command) || extra.length ||
      (values['if-configured'] && command !== 'summary') ||
      (['block', 'unblock'].includes(command) ? !domain : domain !== undefined)) {
    throw new OperationError('Invalid command or arguments; use --help.');
  }
  const configuration = await readConfiguration(stateDirectory);
  const keyFile = path.resolve(values['key-file'] ?? configuration.keyFile ?? DEFAULT_KEY_FILE);
  const profile = values.profile ?? (command === 'configure' ? undefined : configuration.profile);
  const from = values.from ?? '-45m';
  const ifConfigured = command === 'summary' && values['if-configured'];
  const unconfigured = () => ({ status: 'unconfigured', window_from: windowBoundary(from), note: UNCONFIGURED_NOTE });
  if (ifConfigured && !profile && values.profile === undefined) return unconfigured();
  const key = await readKey(keyFile, { ifMissing: ifConfigured });
  if (key === null) return unconfigured();
  const client = new NextDNS(key, { fetchImpl });
  if (command === 'profiles') return client.request('GET', '/profiles');
  if (!profile || !/^[a-zA-Z0-9_-]{1,64}$/.test(profile)) {
    throw new OperationError('Select the intended profile with --profile ID, or configure a default.');
  }
  const resource = `/profiles/${encodeURIComponent(profile)}`;
  if (command === 'summary') return summarizeLogs(client, resource, values, from, windowBoundary(from));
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

if (process.argv[1] && process.argv[1] !== '-' && import.meta.url === pathToFileURL(await fs.realpath(process.argv[1])).href) {
  setDefaultAutoSelectFamilyAttemptTimeout(CONNECTION_ATTEMPT_LIMIT);
  try {
    const output = await run(process.argv.slice(2));
    const isSummary = output.status === 'ok' && Array.isArray(output.devices);
    console.log(JSON.stringify(output, null, isSummary ? undefined : 2));
  }
  catch (error) {
    const record = { surface: 'nextdns-cli', operation: process.argv[2] ?? 'startup', message: error.message, ...error.context };
    try { await appendRecord(STATE_DIRECTORY, 'failures.jsonl', record); }
    catch { console.error('Could not persist the NextDNS failure record.'); }
    console.error(JSON.stringify({ error: record.message, ...error.context }));
    process.exitCode = 1;
  }
}
