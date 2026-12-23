'use strict';
/* Runs core/api.js against a failure of the status and JSON body given; prints what messageOf makes of it. */
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const file = path.join(__dirname, '../../../../src/mediaman/web/static/js/core/api.js');
const body = JSON.parse(process.argv[2]);
const status = Number(process.argv[3] || 422);
const window = {
  location: { href: 'http://x/login', pathname: '/login', search: '', hash: '' },
  fetch: () => Promise.resolve({ status, ok: false, statusText: 'Unprocessable', json: () => Promise.resolve(body) }),
  addEventListener() {},
};
require('./fake_reach')(window);
vm.runInNewContext(fs.readFileSync(file, 'utf8'), Object.assign(window, { window, console }));
window.MM.api.post('/api/x', {}).catch((err) => process.stdout.write(JSON.stringify(window.MM.api.messageOf(err, 'FALLBACK'))));
