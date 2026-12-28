// Runs panel/views.js, the frame of a panel page with views of its own, against the small fake
// DOM and prints one scenario's outcome as JSON. Usage: node panel_views_harness.js <scenario>
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { Node, makeDocument, build, click, fire, settle } = require('./fake_dom.js');

const JS = path.resolve(__dirname, '../../../../src/mediaman/web/static/js');

/* Enough of innerHTML for what the views write: tags, attributes and text. */
const ENTITIES = { '&amp;': '&', '&lt;': '<', '&gt;': '>', '&quot;': '"', '&#39;': "'" };
const plain = (text) => text.replace(/&(amp|lt|gt|quot|#39);/g, (e) => ENTITIES[e]);

function parse(doc, into, html) {
  const open = [into];
  const re = /<\/([\w-]+)>|<([\w-]+)((?:\s+[\w-]+(?:="[^"]*")?)*)\s*(\/?)>|([^<]+)/g;
  let m;
  while ((m = re.exec(html))) {
    if (m[1]) open.pop();
    else if (m[5]) open[open.length - 1].appendChild(doc.createTextNode(plain(m[5])));
    else {
      const node = doc.createElement(m[2]);
      (m[3].match(/[\w-]+(?:="[^"]*")?/g) || []).forEach((a) => {
        const [, k, v] = /^([\w-]+)(?:="([^"]*)")?$/.exec(a);
        node.setAttribute(k, plain(v || ''));
      });
      open[open.length - 1].appendChild(node);
      if (!m[4] && !/^(input|br|img)$/.test(m[2])) open.push(node);
    }
  }
}
Object.defineProperty(Node.prototype, 'innerHTML', { set(html) { this.textContent = ''; parse(this.ownerDocument, this, String(html)); } });

const BASE = 'settings/libraries';

async function page({ reads = [true], read } = {}) {
  const doc = makeDocument();
  const root = doc.body.appendChild(build(doc, ['div', { 'data-you-group': 'libraries' },
    ['div', { class: 'stx__body' },
      ['section', { class: 'stx-sec', 'data-sec': 'libraries', 'data-title': 'Libraries' }, ['div', { 'data-files': '' }]]]]));
  const went = [];
  const titles = {};
  const drawn = [];
  const ctx = {
    document: doc, console, performance,
    // A view's slide is over at once.
    setTimeout: (fn) => { fn(); return 0; }, clearTimeout() {},
    matchMedia: () => ({ matches: false }),
    requestAnimationFrame: (fn) => fn(),
    MutationObserver: class { observe() {} disconnect() {} },
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  const load = (file) => vm.runInContext(fs.readFileSync(path.join(JS, file), 'utf8'), ctx);
  load('core/dom.js');
  ctx.MM.you = {
    go: (p, o) => went.push(o && o.replace ? [p, 'replace'] : [p]),
    retitle() {},
    frame: (place, how) => { titles[place] = how.title; },
  };
  load('panel/views.js');
  let F;
  let n = 0;
  const frame = ctx.MM.panel.views({
    group: 'libraries', base: BASE, root, name: 'libraries', attr: 'data-files', ids: ['library', 'title'],
    load: () => {
      if (read) return read(++n);
      const ok = reads[Math.min(n++, reads.length - 1)];
      frame.lost = !ok;
      F.data = ok ? {} : null;
      frame.renderAll('data');
      return Promise.resolve();
    },
  });
  F = frame.page;
  const view = (name, extra) => ({
    title: (v) => name + (v.arg ? ' ' + v.arg : ''),
    draw: (v) => { drawn.push('draw ' + name); v.body.innerHTML = F.head(v) + '<input class="field">'; },
    redraw: (v, why) => drawn.push('redraw ' + name + ' ' + why),
    gone: () => drawn.push('gone ' + name),
    ...extra,
  });
  F.register('home', view('home'));
  F.register('library', view('library', { exists: (v) => v.arg !== '9' }));
  F.register('turned', view('turned'));
  frame.init();
  const tell = async (type, detail) => { (doc.listeners[type] || []).forEach((fn) => fn({ detail })); await settle(); };
  return {
    F, doc, root, went, drawn, titles,
    panels: () => root.querySelectorAll('.stx__body').map((p) => ({
      under: p.classList.contains('is-under'), inert: !!p.inert,
      heading: (p.querySelector('[tabindex="-1"]') || { textContent: '' }).textContent,
    })),
    hidden: () => tell('mm:you-hidden', { group: 'libraries' }),
    shown: (at, group = 'libraries') => tell('mm:you-shown', { group, view: at, path: at }),
    again: (at) => tell('mm:you-shown', { group: 'libraries', view: at, path: at, again: true }),
  };
}

const scenarios = {
  async opensAndComesBack() {
    const p = await page();
    await p.shown(BASE);
    await p.shown(BASE + '/library-2');
    const deeper = p.panels();
    await p.shown(BASE);
    return { deeper, back: p.panels(), drawn: p.drawn };
  },

  async reloadedDeep() {
    const p = await page();
    await p.shown(BASE + '/turned/library-2');
    const three = p.panels();
    // Another pane, then back at the first view.
    await p.hidden();
    await p.shown('settings', 'tiles');
    await p.shown(BASE);
    const back = p.panels();
    await p.shown(BASE + '/turned');
    await p.shown(BASE + '/copies/7');
    return { three, back, another: p.panels() };
  },

  async nowhere() {
    const p = await page();
    await p.shown(BASE + '/library-9');
    await p.shown(BASE);
    await p.shown(BASE + '/turned/nothing');
    const own = p.went.splice(0);
    // A place below the base that is another script's.
    await p.shown(BASE + '/copies/7');
    return { own, others: p.went, title: p.titles[BASE](BASE + '/copies/7') };
  },

  async titles() {
    const p = await page();
    await p.shown(BASE);
    return [BASE, BASE + '/library-2', BASE + '/turned'].map((at) => p.titles[BASE](at));
  },

  async readAgain() {
    const p = await page();
    await p.shown(BASE);
    await p.shown(BASE + '/library-2');
    const top = p.root.querySelectorAll('.stx__body')[1];
    const field = top.querySelector('.field');
    field.value = 'typed';
    top.scrollTop = 40;
    const before = p.drawn.length;
    await p.shown(BASE + '/library-2');
    const plain = p.drawn.length - before;
    await p.again(BASE + '/library-2');
    return {
      plain,
      again: p.drawn.slice(before),
      kept: [top.querySelector('.field') === field, field.value, top.scrollTop, p.panels().length],
    };
  },

  async readsOvertaken() {
    // The first read answers after the second was asked for.
    const answers = [];
    const landed = [];
    const p = await page({ read: (n) => new Promise((r) => answers.push(() => { landed.push(n); r(); })) });
    await p.shown(BASE);
    await p.again(BASE);
    // Whatever was asked for answers newest first.
    for (let i = 0; i < 4 && answers.length; i++) {
      answers.pop()();
      await settle();
    }
    return landed;
  },

  async failsThenReads() {
    const p = await page({ reads: [false, true] });
    await p.shown(BASE);
    const body = p.root.querySelector('[data-files]');
    const failed = body.textContent;
    click(p.doc, body.querySelector('[data-view-retry]'));
    await settle();
    return { failed, then: p.drawn };
  },

  async parts() {
    const p = await page();
    const F = p.F;
    const box = p.doc.body.appendChild(p.doc.createElement('div'));
    box.innerHTML = F.row('Name', 'Sub', F.tog('up', true, 'Keep "looking"')) +
      F.seg('kind', [['tv', 'TV'], ['anime', 'Anime']], 'none', 'Kind') + F.foldHtml('in', false, 'data-f');
    const tog = box.querySelector('[data-tog]');
    const seg = box.querySelector('[data-seg]');
    const fold = box.querySelector('[data-f]');
    const heard = [];
    F.wireTog(tog, (on) => heard.push(on));
    F.wireSeg(seg, (v) => heard.push(v));
    const none = seg.hasAttribute('data-none');
    fire(p.doc, tog, 'keydown', { key: ' ' });
    click(p.doc, seg.querySelectorAll('.aio-seg-b')[1]);
    F.fold(fold, true, true);
    const choices = seg.querySelectorAll('.aio-seg-b');
    return {
      heard, none, lit: choices.map((b) => b.getAttribute('aria-checked')),
      tog: tog.getAttribute('aria-checked'), label: tog.getAttribute('aria-label'),
      row: box.querySelector('.setg-row-sub').textContent, open: !fold.classList.contains('is-shut'),
      changes: [tog, ...choices].every((el) => el.hasAttribute('data-changes')),
    };
  },
};

scenarios[process.argv[2]]().then((out) => { process.stdout.write(JSON.stringify(out)); });
