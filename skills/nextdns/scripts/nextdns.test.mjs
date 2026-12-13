import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import path from 'node:path';
import { tmpdir } from 'node:os';
import { fileURLToPath } from 'node:url';
import { spawnSync } from 'node:child_process';
import { NextDNS, normalizeDomain, run, appendRecord } from './nextdns.mjs';

test('the installed symbolic-link entrypoint executes the command', async () => {
  const directory = await fs.mkdtemp(path.join(tmpdir(), 'nextdns-verification-'));
  try {
    const entrypoint = path.join(directory, 'nextdns.mjs');
    await fs.symlink(fileURLToPath(new URL('./nextdns.mjs', import.meta.url)), entrypoint);
    const result = spawnSync(process.execPath, [entrypoint, '--help'], { encoding: 'utf8' });
    assert.equal(result.status, 0);
    assert.match(JSON.parse(result.stdout).usage, /block DOMAIN/);
  } finally { await fs.rm(directory, { recursive: true, force: true }); }
});

function server(initial = []) {
  let denylist = structuredClone(initial);
  const calls = [];
  return { calls, fetchImpl: async (url, options) => {
    calls.push({ url, ...options });
    const body = options.body ? JSON.parse(options.body) : undefined;
    if (options.method === 'GET' && url.pathname.endsWith('/denylist')) return Response.json({ data: denylist });
    if (options.method === 'GET' && url.pathname.endsWith('/allowlist')) return Response.json({ data: [] });
    if (options.method === 'POST') denylist.push(body);
    if (options.method === 'PATCH') denylist = denylist.map(entry => entry.id === decodeURIComponent(url.pathname.split('/').at(-1)) ? { ...entry, ...body } : entry);
    return new Response(null, { status: 204 });
  } };
}

test('domain validation prevents accidental broad rules and URL/path expansion', () => {
  assert.equal(normalizeDomain('Example.COM.'), 'example.com');
  assert.equal(normalizeDomain('bücher.de'), 'xn--bcher-kva.de');
  for (const domain of ['com', '*.com', 'https://example.com', 'example.com/path', '127.0.0.1', 'example.com:443', '.example.com', 'bad..example.com']) {
    assert.throws(() => normalizeDomain(domain), undefined, domain);
  }
});

test('blocking preserves other entries, records intent, and verifies the entry', async () => {
  const fixture = server([{ id: 'existing.example', active: true }]);
  const receipts = [];
  const client = new NextDNS('test-key', fixture);
  const result = await client.setBlocked('abc123', 'example.com', true, async record => receipts.push(record));
  assert.equal(result.changed, true);
  assert.deepEqual(fixture.calls.map(call => call.method), ['GET', 'GET', 'POST', 'GET']);
  assert.equal(fixture.calls[2].body, JSON.stringify({ id: 'example.com', active: true }));
  assert.deepEqual(receipts.map(record => record.outcome), ['pending', 'verified']);
  assert.equal(receipts[0].requestId, receipts[1].requestId);
  assert.deepEqual((await client.request('GET', '/profiles/abc123/denylist')).data[0], { id: 'existing.example', active: true });
});

test('existing entries are toggled and repeated requests cause no further writes', async () => {
  const fixture = server([{ id: 'example.com', active: false }]);
  const client = new NextDNS('test-key', fixture);
  await client.setBlocked('abc123', 'example.com', true);
  assert.equal(fixture.calls.find(call => call.method === 'PATCH').body, '{"active":true}');
  const writes = () => fixture.calls.filter(call => call.method !== 'GET').length;
  assert.equal((await client.setBlocked('abc123', 'example.com', true)).changed, false);
  assert.equal(writes(), 1);
  await client.setBlocked('abc123', 'example.com', false);
  assert.equal(writes(), 2);
  assert.equal((await client.setBlocked('abc123', 'absent.example', false)).changed, false);
  assert.equal(writes(), 2);
});

test('overlapping Allowlist entries prevent writes', async () => {
  for (const allowed of ['com', 'example.com', 'www.example.com']) {
    const calls = [];
    const client = new NextDNS('test-key', { fetchImpl: async (url, options) => {
      calls.push(options.method);
      return Response.json({ data: url.pathname.endsWith('/allowlist') ? [{ id: allowed, active: true }] : [] });
    } });
    await assert.rejects(() => client.setBlocked('abc123', 'example.com', true), /Allowlist/);
    assert.deepEqual(calls, ['GET', 'GET']);
  }
});

test('HTTP 200 API errors are failures and writes are not automatically retried', async () => {
  let count = 0;
  const client = new NextDNS('private-test-key', { fetchImpl: async () => { count++; return Response.json({ errors: [{ code: 'duplicate' }] }); } });
  await assert.rejects(() => client.request('POST', '/profiles/abc123/denylist', { body: { id: 'example.com' } }), error => {
    assert.match(error.message, /duplicate/);
    assert.ok(!JSON.stringify(error).includes('private-test-key'));
    return true;
  });
  assert.equal(count, 1);
});

test('a successful write with incorrect read-back is not reported as verified', async () => {
  const receipts = [];
  const client = new NextDNS('test-key', { fetchImpl: async (_url, options) => options.method === 'GET' ? Response.json({ data: [] }) : new Response(null, { status: 204 }) });
  await assert.rejects(() => client.setBlocked('abc123', 'example.com', true, async record => receipts.push(record)), /did not match/);
  assert.deepEqual(receipts.map(record => record.outcome), ['pending']);
});

test('configuration and log reads use the selected profile and preserve device exclusions', async () => {
  const directory = await fs.mkdtemp(path.join(tmpdir(), 'nextdns-verification-'));
  try {
    const keyFile = path.join(directory, 'api_key');
    await fs.writeFile(keyFile, 'private-test-key\n', { mode: 0o600 });
    await fs.writeFile(path.join(directory, 'configuration.json'), JSON.stringify({ excludedDomains: ['tailnet.example'] }));
    const calls = [];
    const fetchImpl = async (url, options) => {
      calls.push({ url, ...options });
      return Response.json(url.pathname === '/profiles' ? { data: [{ id: 'abc123', name: 'Phone', role: 'owner' }] } : { data: [], meta: { pagination: { cursor: 'next-page' } } });
    };
    await run(['configure', '--profile', 'abc123', '--key-file', keyFile], { stateDirectory: directory, fetchImpl });
    const configuration = JSON.parse(await fs.readFile(path.join(directory, 'configuration.json'), 'utf8'));
    assert.deepEqual(configuration.excludedDomains, ['tailnet.example']);
    assert.equal((await fs.stat(path.join(directory, 'configuration.json'))).mode & 0o777, 0o600);
    const response = await run(['logs', '--from=-6h', '--device', 'phone', '--status', 'blocked', '--search', 'example.com', '--cursor', 'cursor'], { stateDirectory: directory, fetchImpl });
    assert.equal(calls[1].url.pathname, '/profiles/abc123/logs');
    assert.equal(calls[1].url.searchParams.get('from'), '-6h');
    assert.equal(calls[1].url.searchParams.get('device'), 'phone');
    assert.equal(calls[1].url.searchParams.get('cursor'), 'cursor');
    assert.equal(calls[1].headers['X-Api-Key'], 'private-test-key');
    assert.equal(calls[1].redirect, 'error');
    assert.equal(response.meta.pagination.cursor, 'next-page');
    assert.ok(calls.every(call => call.method === 'GET'));
  } finally { await fs.rm(directory, { recursive: true, force: true }); }
});

test('failure history is bounded and written with private permissions', async () => {
  const directory = await fs.mkdtemp(path.join(tmpdir(), 'nextdns-verification-'));
  try {
    const file = path.join(directory, 'failures.jsonl');
    await fs.writeFile(file, 'x'.repeat(1024 * 1024), { mode: 0o600 });
    await appendRecord(directory, 'failures.jsonl', { operation: 'GET logs', message: 'HTTP 403' });
    const record = JSON.parse(await fs.readFile(file, 'utf8'));
    assert.equal(record.message, 'HTTP 403');
    assert.ok(record.timestamp);
    assert.equal((await fs.stat(file)).mode & 0o777, 0o600);
    assert.equal((await fs.stat(`${file}.1`)).size, 1024 * 1024);
  } finally { await fs.rm(directory, { recursive: true, force: true }); }
});
