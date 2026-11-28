// What the TV app's files need of a DOM beyond fake_dom.js: markup read into nodes, a box per
// node that a test may set, and a style that knows of transforms. tv_harness.js uses it to run
// static/js/tv/ beside tv.js.
'use strict';
const { makeDocument } = require('./fake_dom');

const VOID = new Set(['br', 'img', 'input', 'meta', 'link', 'hr', 'source', 'wbr']);
const decode = (text) => text.replace(/&amp;/g, '&').replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&quot;/g, '"')
  .replace(/&#(\d+);/g, (all, n) => String.fromCharCode(Number(n))).replace(/&rsquo;/g, '’');

/* Reads markup into `parent`; enough of HTML for templates and what the app draws. */
function parse(doc, html, parent) {
  const stack = [parent];
  const re = /<!--[\s\S]*?-->|<\/([\w-]+)\s*>|<([\w-]+)((?:\s+[\w:-]+(?:="[^"]*")?)*)\s*(\/?)>|([^<]+)/g;
  let m;
  while ((m = re.exec(html))) {
    const top = stack[stack.length - 1];
    if (m[1]) {
      const at = stack.map((n) => n.tagName).lastIndexOf(m[1].toUpperCase());
      if (at > 0) stack.length = at;
    } else if (m[2]) {
      const el = doc.createElement(m[2]);
      const attrs = /([\w:-]+)(?:="([^"]*)")?/g;
      let a;
      while ((a = attrs.exec(m[3]))) el.setAttribute(a[1], decode(a[2] || ''));
      top.appendChild(el);
      if (!m[4] && !VOID.has(m[2].toLowerCase())) stack.push(el);
    } else if (m[5] && m[5].trim()) {
      top.appendChild(doc.createTextNode(decode(m[5])));
    }
  }
  return parent;
}

/* A fake_dom document whose elements have a settable box, a style with a transform, and click(),
   which bubbles through each onclick and click listener to `atDocument(e)`. */
function appDocument(atDocument) {
  const doc = makeDocument();
  const make = doc.createElement;
  doc.createElement = (tag) => {
    const node = make(tag);
    node.style.transform = '';
    node.box = null;
    node.getBoundingClientRect = function () {
      const b = this.box || { left: 0, top: 0, width: 20, height: 20 };
      return { left: b.left, top: b.top, width: b.width, height: b.height, right: b.left + b.width, bottom: b.top + b.height };
    };
    node.removeChild = function (child) { child.remove(); return child; };
    node.click = function () {
      const e = { target: this, preventDefault() {}, stopPropagation() {} };
      for (let a = this; a; a = a.parentNode) {
        if (a.onclick) a.onclick(e);
        (a.listeners.click || []).forEach((fn) => fn(e));
      }
      if (atDocument) atDocument(e);
    };
    return node;
  };
  return doc;
}

module.exports = { parse, appDocument };
