// The page the harnesses of the panel's shared scripts run them in: the fake DOM, the real
// MM.api errors, MM.dom and MM.save, a made-up server and a clock the test moves.
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { Node, makeDocument, build, click, fire, settle } = require('./fake_dom.js');

Node.prototype.replaceChildren = function (...kids) { this.textContent = ''; this.append(...kids); };

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');
const clone = (x) => JSON.parse(JSON.stringify(x));
const SECRETS = ['plex_token', 'tmdb_read_token', 'omdb_api_key', 'openai_api_key', 'anthropic_api_key', 'mailgun_api_key', 'smtp_password'];

/* *routes* answers a request: routes(method, url, body, w) gives the data, {fail: status, ...} or
   {silent: true}; a PUT of the settings is stored by itself unless routes answers it. */
function world({ stored = {}, routes = () => null, scripts = [] }) {
  const doc = makeDocument();
  doc.dispatchEvent = (e) => (doc.listeners[e.type] || []).forEach((fn) => fn(e));
  doc.documentElement.classList.add('has-you');
  let now = 0;
  let timers = [];
  let ids = 0;
  const kept = {};
  const w = {
    doc, server: clone(stored), requests: [], said: [], errors: [], asked: [], waited: [], sheets: [], events: [],
    answerYes: true, reauths: [], confirms: true,
  };
  const ctx = {
    document: doc, console, URL, URLSearchParams, AbortController, Promise, JSON,
    location: { pathname: '/', search: '', href: 'http://app.example/' },
    addEventListener() {},
    localStorage: { getItem: (k) => (k in kept ? kept[k] : null), setItem: (k, v) => { kept[k] = String(v); } },
    CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init.detail; } },
    setTimeout: (fn, ms) => { timers.push({ id: ++ids, at: now + (ms || 0), fn }); return ids; },
    clearTimeout: (id) => { timers = timers.filter((t) => t.id !== id); },
    Date: class extends Date { static now() { return now; } },
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  const load = (file) => vm.runInContext(fs.readFileSync(path.join(JS, file), 'utf8'), ctx);
  load('core/api.js');
  load('core/dom.js');
  const { APIError } = ctx.MM.api;

  const masked = () => {
    const out = clone(w.server);
    SECRETS.forEach((k) => { if (out[k]) out[k] = '****'; });
    return out;
  };
  function reply(method, url, body) {
    w.requests.push(body === undefined ? [method, url] : [method, url, clone(body)]);
    const answer = routes(method, url, body, w);
    if (answer && answer.hang) return new Promise((resolve) => { w.release = () => resolve(answer.then); });
    if (answer && answer.silent) return Promise.reject(new APIError('network_error', 'mediaman didn’t answer.', 0));
    if (answer && answer.fail !== undefined) {
      return Promise.reject(new APIError(answer.error, answer.message, answer.fail, null, answer.data || answer));
    }
    if (answer) return Promise.resolve(clone(answer));
    if (method === 'GET' && url === '/api/settings') return Promise.resolve(masked());
    if (method === 'PUT' && url === '/api/settings') {
      Object.keys(body).forEach((key) => {
        if (key === 'disk_thresholds') w.server[key] = { ...w.server[key], ...body[key] };
        else if (key !== 'plex_libraries_base') w.server[key] = body[key];
      });
      return Promise.resolve({ ok: true, plex_libraries: w.server.plex_libraries || [], disk_thresholds: w.server.disk_thresholds || {} });
    }
    return Promise.resolve({ ok: true });
  }
  ctx.MM.api.poll = (fn) => fn;
  ctx.MM.api.get = (url) => reply('GET', url);
  ctx.MM.api.post = (url, body) => reply('POST', url, body);
  ctx.MM.api.put = (url, body) => reply('PUT', url, body);
  ctx.MM.reauth = {
    run: (fn, words) => {
      w.reauths.push(words.what);
      return w.confirms ? fn() : Promise.reject(new APIError('reauth_cancelled', 'Cancelled', 0));
    },
  };
  ctx.MM.parts = {
    say: (text, o) => (o && o.error ? w.errors : w.said).push(text),
    confirm: (words) => { w.asked.push(words); return Promise.resolve(w.answerYes); },
    subs() {},
    wait: (button) => { const word = { button }; w.waited.push(word); return (said) => { word.said = said; }; },
    sheet: (o, then) => {
      const s = { options: o, el: doc.body.appendChild(build(doc, ['form', {}])), open: true };
      o.body.forEach((node) => s.el.appendChild(node));
      s.input = s.el.querySelector('input');
      s.input.value = '';
      s.close = () => { if (s.open) { s.open = false; o.onClose(); } };
      s.submit = () => Promise.resolve(then(s)).then((yes) => { if (yes !== false) s.close(); });
      w.sheets.push(s);
      return s;
    },
  };
  ['mm:service', 'mm:disks-read', 'mm:places'].forEach((type) => doc.addEventListener(type, (e) => w.events.push([type, clone(e.detail)])));
  scripts.forEach(load);

  w.ctx = ctx;
  w.kept = kept;
  w.build = (spec) => doc.body.appendChild(build(doc, spec));
  w.click = (node) => click(doc, node);
  w.fire = (node, type, extra) => fire(doc, node, type, extra);
  w.emit = (type, detail = {}) => doc.dispatchEvent({ type, detail });
  /* Moves the clock, running what comes due and letting promises settle between. */
  w.advance = async (ms = 0) => {
    const end = now + ms;
    await settle();
    for (;;) {
      const due = timers.filter((t) => t.at <= end).sort((a, b) => a.at - b.at || a.id - b.id)[0];
      if (!due) break;
      timers = timers.filter((t) => t !== due);
      now = due.at;
      due.fn();
      await settle();
    }
    now = end;
  };
  w.now = () => now;
  w.sent = (method, part) => w.requests.filter((r) => r[0] === method && r[1].indexOf(part) !== -1);
  return w;
}

/* Runs the scenario named on the command line with the json argument, and prints what it gives. */
function run(scenarios) {
  scenarios[process.argv[2]](JSON.parse(process.argv[3] || '{}'))
    .then((out) => console.log(JSON.stringify(out)));
}

module.exports = { world, run, clone };
