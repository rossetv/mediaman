'use strict';
/* Runs core/api.js against a 422 with the JSON body given; prints what messageOf makes of it. */
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const file = path.join(__dirname, '../../../../src/mediaman/web/static/js/core/api.js');
const body = JSON.parse(process.argv[2]);
const window = {
  location: { href: 'http://x/', pathname: '/', search: '', hash: '' },
  fetch: () => Promise.resolve({ status: 422, ok: false, statusText: 'Unprocessable', json: () => Promise.resolve(body) }),
};
vm.runInNewContext(fs.readFileSync(file, 'utf8'), Object.assign(window, { window, console }));
window.MM.api.post('/api/x', {}).catch((err) => process.stdout.write(JSON.stringify(window.MM.api.messageOf(err, 'FALLBACK'))));
