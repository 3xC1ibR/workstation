import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import path from 'node:path';
import { tmpdir } from 'node:os';
import { fileURLToPath } from 'node:url';
import { spawnSync } from 'node:child_process';
import { NextDNS, normalizeDomain, run, appendRecord } from './nextdns.mjs';

const ENTRYPOINT = fileURLToPath(new URL('./nextdns.mjs', import.meta.url));
const FIXTURE_KEY = 'private-test-key';
const UNCONFIGURED_NOTE = 'NextDNS API key or default profile is not configured on Walle yet; absence of rows does not establish zero phone or tablet activity.';

async function summaryFixture(t, { key = true, profile = true } = {}) {
  const home = await fs.mkdtemp(path.join(tmpdir(), 'nextdns-verification-'));
  t.after(() => fs.rm(home, { recursive: true, force: true }));
  const stateDirectory = path.join(home, '.local/state/nextdns');
  const keyFile = path.join(home, 'api_key');
  const failureLog = path.join(stateDirectory, 'failures.jsonl');
  await fs.mkdir(stateDirectory, { recursive: true });
  if (key) await fs.writeFile(keyFile, FIXTURE_KEY, { mode: 0o600 });
  await fs.writeFile(path.join(stateDirectory, 'configuration.json'), JSON.stringify({
    keyFile, ...(profile ? { profile: 'abc123' } : {}),
  }));
  return { home, stateDirectory, failureLog };
}

function summaryCLI(home, fetchSource) {
  const mock = `globalThis.fetch = ${fetchSource};`;
  return spawnSync(process.execPath, ['--import', `data:text/javascript,${encodeURIComponent(mock)}`,
    ENTRYPOINT, 'summary', '--if-configured'], {
    encoding: 'utf8', env: { ...process.env, HOME: home }, timeout: 8500,
  });
}

test('the client can be imported by a standard-input script', () => {
  const source = `import {run} from ${JSON.stringify(new URL('./nextdns.mjs', import.meta.url).href)}; console.log(typeof run);`;
  const result = spawnSync(process.execPath, ['--input-type=module', '-'], {input: source, encoding:'utf8'});
  assert.equal(result.status, 0, result.stderr);
  assert.equal(result.stdout.trim(), 'function');
});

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

test('a read is repeated once after a connection failure, a write never, and the cause is recorded', async () => {
  const refused = () => Object.assign(new TypeError('fetch failed'), { cause: Object.assign(new Error('private-test-key'), { code: 'ECONNRESET' }) });
  for (const [method, failures, expectedCalls] of [['GET', 1, 2], ['GET', 2, 2], ['POST', 1, 1]]) {
    let calls = 0;
    const client = new NextDNS('private-test-key', { fetchImpl: async () => {
      calls += 1;
      if (calls <= failures) throw refused();
      return Response.json({ data: [] });
    } });
    const request = client.request(method, '/profiles/abc123/denylist');
    if (method === 'GET' && failures === 1) assert.deepEqual(await request, { data: [] });
    else await assert.rejects(request, error => {
      assert.equal(error.context.cause, 'ECONNRESET');
      assert.ok(!JSON.stringify(error).includes('private-test-key'));
      return true;
    });
    assert.equal(calls, expectedCalls);
  }
});

test('a read that reached its deadline is not repeated', async () => {
  let calls = 0;
  const client = new NextDNS('test-key', { fetchImpl: async (_url, { signal }) => {
    calls += 1;
    return new Promise((_, reject) => signal.addEventListener('abort', () => reject(signal.reason)));
  } });
  const keepAlive = setInterval(() => {}, 50);
  try {
    await assert.rejects(client.request('GET', '/profiles', { signal: AbortSignal.timeout(100) }),
      error => error.context.cause === 'TimeoutError');
  } finally { clearInterval(keepAlive); }
  assert.equal(calls, 1);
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

test('unconfigured CLI reports missing access quietly even when a failure log already exists', async t => {
  for (const [name, options] of [['missing key', { key: false }], ['missing profile', { profile: false }]]) {
    await t.test(name, async t => {
      const { home, failureLog } = await summaryFixture(t, options);
      if (options.key === false) await fs.writeFile(failureLog, 'previous failure\n');
      const result = summaryCLI(home, '() => { throw new Error("Unexpected API call"); }');
      assert.equal(result.status, 0, result.stderr);
      assert.equal(result.stderr, '');
      assert.deepEqual(JSON.parse(result.stdout), {
        status: 'unconfigured', window_from: '-45m', note: UNCONFIGURED_NOTE,
      });
      if (options.key === false) assert.equal(await fs.readFile(failureLog, 'utf8'), 'previous failure\n');
      else await assert.rejects(fs.stat(failureLog), { code: 'ENOENT' });
    });
  }
});

test('configured CLI exits nonzero and logs HTTP, API, parse and subsequent page failures', async t => {
  for (const [name, fetchSource, message] of [
    ['HTTP', '() => Response.json({}, { status: 403 })', /HTTP 403/],
    ['API', '() => Response.json({ errors: [{ code: "forbidden" }, { code: "private-test-key" }] })', /forbidden/],
    ['JSON', '() => new Response("private-test-key")', /non-JSON/],
    ['schema', '() => Response.json({ data: {} })', /unexpected list response/],
    ['row', '() => Response.json({ data: [{ domain: "example.com" }] })', /valid timestamp/],
    ['next page', '(url) => url.searchParams.has("cursor") ? Response.json({}, { status: 503 }) : Response.json({ data: [], meta: { pagination: { cursor: "page2" } } })', /HTTP 503/],
  ]) {
    await t.test(name, async t => {
      const { home, failureLog } = await summaryFixture(t);
      const result = summaryCLI(home, fetchSource);
      assert.equal(result.status, 1, result.stderr);
      assert.equal(result.stdout, '');
      assert.match(result.stderr, message);
      assert.ok(!result.stderr.includes(FIXTURE_KEY));
      const log = await fs.readFile(failureLog, 'utf8');
      const record = JSON.parse(log);
      assert.match(record.message, message);
      assert.ok(record.timestamp && record.surface && record.operation);
      assert.ok(!log.includes(FIXTURE_KEY));
    });
  }
});

test('CLI waits for a slow IPv4 connection when IPv6 is unreachable', async t => {
  const { home } = await summaryFixture(t);
  // The stand-in connects to a local server, then stays busy past Node's default limit of 250 ms.
  // 100::1 is in the discard-only range, like an IPv6 address on a network without IPv6.
  const result = summaryCLI(home, `async () => {
    const net = await import('node:net');
    const server = net.createServer(socket => socket.end()).listen(0, '127.0.0.1');
    await new Promise(resolve => server.once('listening', resolve));
    try {
      await new Promise((resolve, reject) => {
        const socket = net.connect({
          host: 'slow.example', port: server.address().port, autoSelectFamily: true,
          lookup: (host, options, callback) => callback(null, [
            { address: '127.0.0.1', family: 4 }, { address: '100::1', family: 6 },
          ]),
        });
        socket.once('connect', () => { socket.destroy(); resolve(); });
        socket.once('error', reject);
        setImmediate(() => { const end = performance.now() + 400; while (performance.now() < end); });
      });
    } finally { server.close(); }
    return Response.json({ data: [] });
  }`);
  assert.equal(result.status, 0, result.stderr);
  assert.equal(JSON.parse(result.stdout).status, 'ok');
});

test('summary uses one deadline for both pages and aborts a response body within eight seconds', async t => {
  const { home, failureLog } = await summaryFixture(t);
  const start = performance.now();
  const result = summaryCLI(home, `async (url, { signal }) => {
    const { setTimeout } = await import('node:timers/promises');
    if (!url.searchParams.has('cursor')) {
      await setTimeout(1500, null, { signal });
      return Response.json({ data: [], meta: { pagination: { cursor: 'page2' } } });
    }
    return { status: 200, ok: true, text: () => setTimeout(10000, '', { signal }) };
  }`);
  assert.equal(result.status, 1, result.stderr);
  assert.ok(performance.now() - start < 8000);
  const record = JSON.parse(await fs.readFile(failureLog, 'utf8'));
  assert.match(record.message, /timed out/);
  assert.equal(record.cause, 'TimeoutError');
});

test('summary groups service bursts, separates infrastructure and omits private query fields', async t => {
  const { stateDirectory } = await summaryFixture(t, { profile: false });
  const phone = { id: 'phone-id', name: 'Phone', model: 'iPhone', localIp: '192.0.2.2' };
  const tablet = { id: 'tablet-id', model: 'iPad' };
  const row = (minute, domain, device = phone, changes = {}) => ({
    timestamp: `2026-07-08T15:${minute}:10.123Z`, domain, device,
    clientIp: '203.0.113.1', coordinates: [12.34567, 23.45678], token: FIXTURE_KEY, ...changes,
  });
  const pages = [
    [
      row('25', 'preview.ytimg.com'),
      row('24', 'watch.youtube.com', { id: phone.id }),
      row('23', 'content.googlevideo.com', phone, { status: 'blocked' }),
      row('23', 'www.youtube.com'),
      row('22', 'api.door.dash', phone, { status: 'blocked' }),
      row('22', 'www.doordash.com'), row('20', 'www.doordash.com'),
      row('22', 'api.ubereats.com', tablet), row('21', 'api.ubereats.com', tablet),
      row('19', 'download.icloud.com'), row('19', 'push.apple.com'), row('19', 'images.mzstatic.com'),
      row('19', 'cdn.aaplimg.com'), row('19', 'edge.apple-dns.net'), row('19', 'service.tailabcdef.ts.net'),
      row('19', 'dns.nextdns.io'), row('19', 'ocsp2.example.net'), row('19', 'crl.example.net'),
      row('19', 'time.example.net'), row('19', 'push-api.example.net'), row('19', 'imap.example.net'),
    ],
    [
      row('18', 'www.station.co.uk'),
      row('18', 'catalog.custom.example.org', phone, { root: 'custom.example.org' }),
      row('18', 'cdn.redd.it', null),
      row('17', 'api.reddit.com', null),
      row('16', '203.0.113.1', { name: '192.0.2.2' }),
      row('16', undefined, null),
    ],
  ];
  const calls = [];
  const result = await run(['summary', '--if-configured', '--profile', 'override', '--from=-30m',
    '--to=2026-07-08T15:26:00Z', '--limit', '50', '--device', 'selection'], {
    stateDirectory,
    fetchImpl: async (url, options) => {
      calls.push({ url, ...options });
      const cursor = url.searchParams.get('cursor');
      return Response.json({ data: pages[cursor ? 1 : 0], meta: { pagination: { cursor: cursor ? 'page3' : 'page2' } } });
    },
  });
  assert.equal(result.status, 'ok');
  assert.equal(result.window_from, '-30m');
  assert.equal(result.window_to, '2026-07-08 10:26:00 CT');
  assert.equal(result.rows_read, pages.flat().length);
  assert.equal(result.rows_without_domain, 2);
  assert.equal(result.more_rows_available, true);
  assert.equal(result.background_infrastructure_summary.queries, 12);
  assert.deepEqual(calls.map(call => call.url.searchParams.get('cursor')), [null, 'page2']);
  assert.equal(calls[0].signal, calls[1].signal);
  for (const call of calls) {
    assert.equal(call.method, 'GET');
    assert.equal(call.url.pathname, '/profiles/override/logs');
    assert.equal(call.url.searchParams.get('limit'), '50');
    assert.equal(call.url.searchParams.get('device'), 'selection');
    assert.equal(call.url.searchParams.get('from'), '-30m');
    assert.equal(call.url.searchParams.get('to'), '2026-07-08T15:26:00Z');
  }
  const [phoneSummary, tabletSummary, unattributed] = result.devices;
  assert.equal(phoneSummary.device, 'Phone');
  assert.equal(phoneSummary.background_infrastructure_summary.queries, 12);
  assert.equal(tabletSummary.device, 'iPad');
  assert.equal(tabletSummary.domains[0].domain, 'ubereats.com');
  assert.equal(unattributed.device, 'unattributed_device');
  assert.equal(unattributed.domains[0].domain, 'reddit.com');
  assert.deepEqual(phoneSummary.domains.map(service => service.domain), [
    'youtube.com', 'doordash.com', 'custom.example.org', 'station.co.uk',
  ]);
  assert.deepEqual(phoneSummary.domains[0], {
    domain: 'youtube.com', service_category: 'video_or_social_feed', queries: 4,
    active_minutes: 3, recent_consecutive_active_minutes: 3, blocked_queries: 1,
    first_seen_ct: '2026-07-08 10:23:10 CT', last_seen_ct: '2026-07-08 10:25:10 CT',
  });
  assert.equal(phoneSummary.domains[1].service_category, 'food_delivery');
  assert.equal(phoneSummary.domains[1].active_minutes, 2);
  assert.equal(phoneSummary.domains[1].recent_consecutive_active_minutes, 1);
  assert.match(result.interpretation_note, /background app refresh/);
  const serialized = JSON.stringify(result);
  for (const omitted of ['203.0.113.1', '192.0.2.2', '12.34567', FIXTURE_KEY, 'page3', 'tailabcdef']) {
    assert.ok(!serialized.includes(omitted), omitted);
  }
});

test('summary bounds high-cardinality output within the trigger monitor source size limit', async t => {
  const { stateDirectory } = await summaryFixture(t);
  const data = Array.from({ length: 1000 }, (_, index) => {
    const domain = [String(index).padEnd(63, 'a'), 'b'.repeat(63), 'c'.repeat(63), 'd'.repeat(61)].join('.');
    return {
      timestamp: '2026-12-13T06:00:00Z', domain, root: domain,
      device: { id: `device-${Math.floor(index / 32)}`, name: '📱'.repeat(40) },
    };
  });
  const result = await run(['summary'], {
    stateDirectory,
    fetchImpl: async url => {
      assert.equal(url.searchParams.get('limit'), '500');
      assert.equal(url.searchParams.get('from'), '-45m');
      const second = url.searchParams.has('cursor');
      return Response.json({ data: second ? data.slice(500) : data.slice(0, 500),
        meta: { pagination: { cursor: second ? null : 'page2' } } });
    },
  });
  assert.equal(result.devices.length, 24);
  assert.equal(result.devices_omitted, 8);
  assert.equal(result.devices[0].domains.length, 25);
  assert.equal(result.devices[0].domains_omitted, 7);
  assert.equal(result.devices[0].domains[0].first_seen_ct, '2026-12-13 00:00:00 CT');
  assert.equal(result.more_rows_available, false);
  assert.ok(Buffer.byteLength(JSON.stringify(result)) < 400_000);
});
