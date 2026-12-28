// Runs panel/letter.js against a made-up document, style sheet and shadow root.
// Usage: node panel_letter_harness.js draw <json: {viewport, room, button}>
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { makeDocument, build } = require('./fake_dom.js');

const { viewport, room, button } = JSON.parse(process.argv[3]);
const doc = makeDocument();
const mail = makeDocument();
mail.body.appendChild(build(mail, ['table', {}, ['a', { href: 'https://example.com/keep' }, 'Monsoon Hotel']]));
mail.body.appendChild(build(mail, ['style', {}, 'b{}']));
mail.body.setAttribute('class', 'pg');
mail.body.setAttribute('style', 'margin:0');
const styles = [build(mail, ['style', {}, '.pg{color:red}']), build(mail, ['style', {}, '.cd{}'])];
mail.querySelectorAll = () => styles;
Object.defineProperty(mail.body, 'childNodes', { value: mail.body.childNodes });
mail.body.childNodes.forEach((n) => { n.nodeName = n.tagName; });

const window = {
  MM: {},
  DOMParser: class { parseFromString() { return mail; } },
  CSSStyleSheet: class { replaceSync(css) { this.css = css; } },
  matchMedia: (q) => ({ matches: viewport <= Number(/\d+/.exec(q)[0]) }),
};
const ctx = { window, document: doc, Array, Math, String };
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(path.resolve(__dirname, '../../../../src/mediaman/web/static/js/panel/letter.js'), 'utf8'), ctx);

const box = doc.body.appendChild(build(doc, [button ? 'button' : 'div', {}]));
box.clientWidth = room;
const host = box.appendChild(build(doc, ['span', {}]));
host.attachShadow = () => {
  const root = doc.createElement('shadow');
  root.replaceChildren = (node) => { root.appendChild(node); };
  host.shadowRoot = root;
  return root;
};
window.MM.panel.letter.draw(host, '<html>');
const root = host.shadowRoot;
const drawn = root.firstElementChild;
console.log(JSON.stringify({
  sheet: root.adoptedStyleSheets[0].css,
  text: root.textContent,
  body: [drawn.className, drawn.getAttribute('style')],
  inert: host.inert,
  links: drawn.querySelectorAll('a[href]').length,
  zoom: host.style.zoom,
  width: host.style.width,
}));
