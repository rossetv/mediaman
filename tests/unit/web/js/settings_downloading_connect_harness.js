// Runs Settings, Downloading's saving-and-checking script on the real fetch wrapper and words,
// with no page, and prints every scenario's outcome as one JSON object.
// Usage: node settings_downloading_connect_harness.js
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');
const SCRIPTS = ['core/api.js', 'settings/downloading/words.js', 'settings/downloading/connect.js'];

const INDEXER = { id: 4, name: 'Example', base_url: 'https://example.test', api_path: '/api', has_key: true };
const CLIENT = { id: 2, url: 'http://nzbget.test:6789', username: 'mediaman' };

const data = (more) => Object.assign({ problems: [], indexers: [], nzbget: null }, more);
const problem = (code, more) => Object.assign({
  code, level: 'stop', about: /^nzbget/.test(code) ? 'nzbget' : 'indexer', id: null, name: 'Example',
  worked: false, what: null, text: 'Server words.',
}, more);

/* The script alone; `answer(method, url)` gives what a request gets, {ok: true} by default. */
function load(answer = () => undefined) {
  const seen = { requests: [], asked: [] };
  const ctx = {
    console, URL, URLSearchParams,
    location: { pathname: '/', search: '', href: 'http://app.test/', origin: 'http://app.test' },
    addEventListener() {}, removeEventListener() {}, setTimeout, clearTimeout,
    fetch: (url, opts) => {
      const sent = opts.body ? JSON.parse(opts.body) : null;
      seen.requests.push([opts.method, url].concat(sent ? [sent] : []));
      const got = answer(opts.method, url) || { ok: true };
      const status = got.status || 200;
      return Promise.resolve({ ok: status < 400, status, redirected: false, json: () => Promise.resolve(got) });
    },
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  require('./fake_reach')(ctx);
  SCRIPTS.forEach((s) => vm.runInContext(fs.readFileSync(path.join(JS, s), 'utf8'), ctx, { filename: s }));
  ctx.MM.reauth = { running: () => true, run: (fn, words) => { seen.asked.push(words.what); return fn(); } };
  return { C: ctx.MM.settings.downloadingConnect, seen };
}

const made = (method, url) => (method === 'POST' && url === '/api/engine/indexers'
  ? { ok: true, indexer: { id: 4 }, status: 201 } : undefined);
/* As the server answers once it has asked the indexer itself. */
const asked = (method, url) => made(method, url) && Object.assign({ checked: true }, made(method, url));
const checked = (body, first = () => undefined) => (method, url) => first(method, url) ||
  (/\/check$/.test(url) ? body : undefined);
const short = (result) => ({ id: result.id, field: result.field, text: result.text, needsPath: result.needsPath, checked: result.checked });

const scenarios = {
  async add() {
    const p = load(checked(data(), asked));
    const result = await p.C.indexer({ address: ' https://api.example.test/nab/api?apikey=abc123 ' }, data({ indexers: [{ id: 1, name: 'example' }] }));
    return { result: short(result), requests: p.seen.requests, asked: p.seen.asked };
  },

  async names() {
    const { C } = load();
    return [
      C.nameOf('nzb.lantern.test', []),
      C.nameOf('https://lantern.test', ['Lantern', 'lantern 2']),
      C.nameOf('http://10.0.0.7:5076', []),
      C.nameOf('not an address', []),
    ];
  },

  // The name each change of an address sends along, by the row it is made to.
  async renamed() {
    const sent = async (row, typed, others = []) => {
      const rows = [Object.assign({ id: 4, worked: false }, row)].concat(others);
      const p = load(checked(data({ indexers: rows })));
      await p.C.indexer(Object.assign({ id: 4 }, typed), data({ indexers: rows }));
      return p.seen.requests[0][2].name || null;
    };
    const slip = { name: 'Lantren', base_url: 'https://lantren.test' };
    const right = { address: 'https://lantern.test' };
    return {
      slip: await sent(slip, right),
      numbered: await sent({ name: 'Lantren 2', base_url: 'https://lantren.test' }, right,
        [{ id: 1, name: 'Lantren' }, { id: 2, name: 'Lantern' }]),
      typed: await sent({ name: 'My site', base_url: 'https://lantren.test' }, right),
      retyped: await sent(slip, Object.assign({ more: { name: 'Mine' } }, right)),
      worked: await sent(Object.assign({ worked: true }, slip), right),
      sameName: await sent(slip, { address: 'http://lantren.test' }),
    };
  },

  async refused() {
    const out = {};
    for (const [name, p] of Object.entries({
      key: problem('indexer_key', { id: 4 }),
      path: problem('indexer_address', { id: 4, what: 'path' }),
      silent: problem('indexer_never', { id: 4 }),
      limited: problem('indexer_used_up', { id: 4, what: 'searches' }),
      other: problem('indexer_key', { id: 9 }),
    })) {
      const run = load(checked(data({ failed: [p], indexers: [INDEXER] }), made));
      out[name] = short(await run.C.indexer({ address: 'https://example.test', key: 'k' }, data()));
    }
    return out;
  },

  // Down, but only to be waited for, as far as the page's own list goes.
  async waiting() {
    const run = load(checked(data({ failed: [problem('indexer_down', { id: 4, level: 'wait' })], indexers: [INDEXER] }), made));
    return short(await run.C.indexer({ address: 'https://example.test', key: 'k' }, data()));
  },

  async skipped() {
    const limited = problem('indexer_limited', { id: 4, level: 'wait', until: '2026-12-22T14:00:00+00:00' });
    const site = load(checked(data({ unchecked: ['indexer-4'], failed: [limited], indexers: [INDEXER], now: '2026-12-22T13:12:00+00:00' }), made));
    const client = load(checked(data({ unchecked: ['nzbget'], nzbget: CLIENT })));
    return {
      site: short(await site.C.indexer({ address: 'https://example.test', key: 'k' }, data())),
      client: short(await client.C.nzbget({ password: 'pw' }, data({ nzbget: CLIENT }))),
    };
  },

  async kept() {
    const p = load(checked(data({ indexers: [INDEXER], nzbget: CLIENT })));
    await p.C.indexer({ id: 4, address: 'https://example.test', key: '', path: '/api' }, data({ indexers: [INDEXER] }));
    await p.C.nzbget({ url: 'http://nzbget.test:6789', username: 'mediaman', password: '' }, data({ nzbget: CLIENT }));
    return { writes: p.seen.requests.filter((r) => !/\/check$/.test(r[1])), checks: p.seen.requests.length, asked: p.seen.asked };
  },

  async client() {
    const fresh = load(checked(data({ failed: [problem('nzbget_login', { what: 'wrong' })], nzbget: CLIENT }),
      (method, url) => (url === '/api/engine/clients' ? { ok: true, client: { id: 2 }, status: 201 } : undefined)));
    const added = await fresh.C.nzbget({ url: 'nzbget.test:6789', username: '', password: 'pw' }, data());
    const change = load(checked(data({ failed: [problem('nzbget_never')], nzbget: CLIENT })));
    const moved = await change.C.nzbget({ url: 'http://other.test:6789', more: { enabled: true } }, data({ nzbget: CLIENT }));
    return { added: short(added), post: fresh.seen.requests[0], moved: short(moved), put: change.seen.requests[0], asked: change.seen.asked };
  },

  async unsent() {
    const p = load();
    const results = [
      await p.C.indexer({ address: '', key: 'k' }, data()),
      await p.C.indexer({ address: 'https://example.test', key: '' }, data()),
      await p.C.indexer({ address: 'https://example.test?t=caps', key: 'k' }, data()),
      await p.C.nzbget({ url: 'ftp://nzbget.test', password: 'pw' }, data()),
    ];
    return { fields: results.map((r) => r.field), requests: p.seen.requests };
  },

  async invalid() {
    const p = load(() => ({ status: 422, detail: [{ loc: ['body', 'base_url'], msg: 'Value error, must not hold a user name or password' }] }));
    const result = await p.C.indexer({ address: 'https://u:p@example.test', key: 'k' }, data());
    return { result: short(result), requests: p.seen.requests.length };
  },

  async notWorking() {
    const p = load(() => ({ status: 422, error: 'not_working', field: 'api_key', message: 'Refused, so nothing was saved.' }));
    const result = await p.C.indexer({ address: 'https://example.test', key: 'k' }, data());
    return { result: short(result), requests: p.seen.requests.length };
  },

  async unchecked() {
    const p = load((method, url) => made(method, url) ||
      (/\/check$/.test(url) ? { ok: false, message: 'Too many tests.', status: 429 } : data({ indexers: [INDEXER] })));
    const result = await p.C.indexer({ address: 'https://example.test', key: 'k' }, data());
    return { result: short(result), indexers: result.data.indexers.length };
  },
};

(async () => {
  const out = {};
  for (const [name, run] of Object.entries(scenarios)) out[name] = await run();
  process.stdout.write(JSON.stringify(out));
})().catch((e) => { process.stderr.write(String(e && e.stack)); process.exit(1); });
