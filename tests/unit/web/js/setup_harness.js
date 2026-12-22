// Runs the real setup.js with no page and prints what MM.setup makes of each case, as JSON.
// Usage: node setup_harness.js
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');
// Timers run only when the harness says so, and the page's visibility is the harness's to set.
const timers = new Map();
let nextTimer = 1;
const doc = {
  visibilityState: 'visible',
  listeners: [],
  getElementById: () => null,
  addEventListener(type, fn) { if (type === 'visibilitychange') this.listeners.push(fn); },
  removeEventListener(type, fn) { this.listeners = this.listeners.filter((f) => f !== fn); },
};
const ctx = vm.createContext({
  document: doc,
  URL,
  setTimeout: (fn) => { timers.set(nextTimer, fn); return nextTimer++; },
  clearTimeout: (id) => { timers.delete(id); },
});
ctx.window = ctx;
vm.runInContext(fs.readFileSync(path.join(JS, 'setup.js'), 'utf8'), ctx);
const S = ctx.MM.setup;

const radarr = { radarr_url: 'http://192.168.1.20:7879', radarr_api_key: 'k' };
const local = { radarr_url: 'http://localhost:7878', radarr_api_key: 'k' };
const smtp = { mail_provider: 'smtp', smtp_host: 'smtp.example.com', smtp_port: '', smtp_security: 'tls' };
const words = (svc, answer, typed) => S.checkWords(svc, answer, typed);
const values = (map) => (key) => map[key] || '';

const out = {
  ok: words('radarr', { ok: true }, radarr),
  refused: words('radarr', { error: 'connection_refused' }, radarr),
  localhost: words('radarr', { error: 'ssrf_blocked' }, local),
  timeout: words('sonarr', { error: 'timeout' }, { sonarr_url: 'http://10.0.0.99:8989' }),
  authPlex: words('plex', { error: 'auth_failed' }, { plex_url: 'http://plex.test:32400' }),
  plexOk: words('plex', { ok: true, name: 'Living room', version: '1.41.0.8992-8463ad060' }, { plex_url: 'http://plex.test:32400' }),
  plexOkUnnamed: words('plex', { ok: true }, { plex_url: 'http://plex.test:32400' }),
  notFound: words('plex', { error: 'ssrf_blocked', data: { detail: [{ loc: ['body', 'plex_url'], why: 'not_found' }] } }, { plex_url: 'http://plexx.lan:32400' }),
  notPlex: words('plex', { error: 'not_plex' }, { plex_url: 'http://plex.test:80' }),
  badReply: words('nzbget', { error: 'bad_reply' }, { nzbget_url: 'http://10.0.0.4:6789' }),
  urls: ['invalid_url', 'ssrf_blocked', 'url_too_long', 'ssrf_refused'].map((e) => words('sonarr', { error: e }, { sonarr_url: 'ftp://x' })),
  http: words('radarr', { error: 'other: HTTP 502' }, radarr),
  limit: words('radarr', { status: 429, error: 'too_many_requests' }, radarr),
  offline: words('radarr', { status: 0, error: 'network_error' }, radarr),
  cancelled: words('radarr', { error: 'reauth_cancelled' }, radarr),
  unknown: words('radarr', { error: 'Radarr URL and API key are required' }, radarr),
  smtpOk: words('email', { ok: true }, smtp),
  smtpRefused: words('email', { error: 'connection_refused' }, smtp),
  smtpAuth: words('email', { error: 'auth_failed' }, smtp),
  hostNotFound: words('email', { error: 'host_not_found' }, smtp),
  mailgunAuth: words('email', { error: 'auth_failed' }, { mail_provider: 'mailgun' }),
  sesOk: words('email', { ok: true }, { mail_provider: 'ses', ses_from_address: 'a@b.c' }),
  bodyMail: S.testBody('email', values({ mail_provider: 'ses', ses_region: 'eu-west-1', mailgun_domain: 'mg.example.com', ses_secret_access_key: '' })),
  bodyNzbget: S.testBody('nzbget', values({ nzbget_url: ' http://10.0.0.4:6789 ', nzbget_password: '****', radarr_url: 'x' })),
  base: ['', 'mediaman.example.com', 'ftp://mediaman.example.com', 'https://amy:pw@mediaman.example.com', 'https://mediaman.example.com']
    .map((t) => S.baseUrl(t)),
  words: Object.fromEntries(
    ['unreachable', 'bad_url', 'missing_roots', 'no_room', 'schema', 'busy', 'setup_done', 'expired', 'no_app', 'no_plex', 'failed', 'paused', 'limit', 'nonsense']
      .map((code) => [code, S.importWords(code, ['/media/films', '/media/tv'])]),
  ),
  oneRoot: S.importWords('missing_roots', ['/media/films']),
  listedRoots: [S.importWords('missing_roots', ['/media/films', '/media/tv'], true), S.importWords('missing_roots', ['/media/films'], true)],
  ownWords: {
    unreachable: S.importError('unreachable', { message: 'Radarr refused the API key (HTTP 401). Nothing was changed.' }),
    badUrl: S.importError('bad_url', { message: 'Sonarr: that address names this machine.' }),
    bare: S.importError('unreachable', {}),
    kept: S.importError('unreachable', { message: 'Radarr stopped answering. What was adopted before this is kept, each title whole; run it again to adopt the rest.' }),
    failed: S.importError('failed', { message: 'The import stopped; run it again.' }),
  },
  phases: [
    S.importPhase('Reading Sonarr', 0, 0),
    S.importPhase('Adding titles', 1200, 5000),
    S.importPhase('adopt', 1, 2),
    S.importPhase('sync', 0, 1),
    S.importPhase('Adding titles', 9, 5),
  ],
  fill: {
    none: S.importBody(values({})),
    sonarr: S.importBody(values({ 'src-sonarr-url': ' http://10.0.0.5:8989 ', 'src-sonarr-key': ' k1 ' })),
    both: S.importBody(values({ 'src-sonarr-url': 'http://s', 'src-sonarr-key': 'a', 'src-radarr-url': 'http://r', 'src-radarr-key': 'b' })),
    noKey: S.importBody(values({ 'src-radarr-url': 'http://r' })),
    noUrl: S.importBody(values({ 'src-sonarr-key': 'a' })),
    mapped: S.importBody(values({ 'src-sonarr-url': 'http://s', 'src-sonarr-key': 'a', 'src-root-map': ' /tv=/media/tv\n/films=/media/films\n ' })),
  },
  missing: S.missingRoots({ roots: [{ path: '/a', present: true }, { path: '/b', present: false }, { path: '/c', present: false }] }),
};
const settle = () => new Promise((resolve) => setImmediate(resolve));
const runTimers = () => { const due = [...timers.values()]; timers.clear(); due.forEach((fn) => fn()); };
const showPage = (state) => { doc.visibilityState = state; doc.listeners.slice().forEach((fn) => fn()); };

// A watch whose answers the harness gives one at a time: how many calls went out after each move.
async function watching() {
  const answers = [];
  let calls = 0;
  const w = S.watcher(() => { calls += 1; return new Promise((resolve) => answers.push(resolve)); });
  const seen = {};
  w.poke();
  showPage('hidden');
  showPage('visible');
  showPage('visible');
  await settle();
  seen.showWhileAsking = calls;
  answers.shift()(2000);
  await settle();
  showPage('visible');
  seen.showWhileWaiting = calls;
  showPage('hidden');
  runTimers();
  seen.dueWhileHidden = calls;
  showPage('visible');
  seen.backInView = calls;
  answers.shift()(0);
  await settle();
  showPage('visible');
  runTimers();
  seen.afterTheLast = calls;
  return seen;
}

watching().then((seen) => {
  out.watch = seen;
  console.log(JSON.stringify(out));
});
