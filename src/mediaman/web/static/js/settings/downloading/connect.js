/**
 * settings/downloading/connect.js — saving NZBGet's or an indexer's connection, which the server
 * does only once it works, and telling what is still the matter. No page: whoever draws a form
 * calls it, and shows what it gives.
 *
 *   C.nzbget({url, username, password, more}, data)
 *   C.indexer({address, key, path, id, more}, data)
 *     → a Promise of {data, id, field, text, needsPath, checked}
 *
 * `data` is the body of GET /api/engine/downloading. A saved NZBGet, or an indexer's `id`, is
 * changed, else one is added; only what differs is sent, and a value left out or empty keeps the
 * saved one. `more` holds other fields of the record to save with it. An indexer's name that was
 * made from its address follows a new address until the indexer has worked.
 *
 * In the answer `data` is read again, `id` is null where nothing was saved, `field` names the
 * input that is wrong (null when none is) and `text` says what is the matter ('' when all works).
 * `needsPath` says the site answers but has no API at that path. `checked` is false where the
 * check did not run, or did not get to this one. It rejects as MM.api does, or with error
 * 'reauth_cancelled'.
 *
 *   C.nameOf(address, taken)   a name for an indexer, from its address, none of `taken`
 *   C.refusal(err)             {field, text} of the server's refusal of what was typed, else null
 *   C.split(address, whole)    {base_url, api_path, api_key} of a pasted API address, or null
 *                              for one to keep as it is; with `whole` any path is taken apart
 *   C.badUrl(value)            why that is no address, '' when it is one
 *   C.missed(data, what)       why the check just answered did not get to *what*, given as it
 *                              was asked for; '' where it did
 *
 * Load after core/api.js, core/reauth.js and words.js.
 */
(function () {
  'use strict';

  window.MM = window.MM || {};
  MM.settings = MM.settings || {};

  var API = '/api/engine/downloading';
  var INDEXERS = '/api/engine/indexers';
  var CLIENTS = '/api/engine/clients';
  var KEYS_WHY = 'Your password makes sure nobody else can send your keys somewhere else.';
  var UNCHECKED = 'Saved, but not checked. ';
  var NO_ANSWER = 'mediaman didn’t answer.';
  // The server's names for fields, where they differ, and what its refusal calls them.
  var FIELDS = { base_url: 'address', api_path: 'path', api_key: 'key' };
  var LABELS = {
    base_url: 'The address', url: 'The address', api_path: 'The API path', api_key: 'The key',
    username: 'The user name', password: 'The password', name: 'The name',
    categories: 'The categories', expires_on: 'The date', daily_query_limit: 'The searches a day',
    daily_grab_limit: 'The downloads a day',
    category_movie: 'The category', category_tv: 'The category', category_anime: 'The category'
  };

  function split(address, whole) {
    var m = /^(https?:\/\/[^\s\/?#]+)(\/[^\s?#]*)?(?:\?([^\s#]*))?$/i.exec(address);
    if (!m) return null;
    var key = m[3] ? new window.URLSearchParams(m[3]).get('apikey') : null;
    if (m[3] !== undefined && !key) return null;
    if (!key && !whole) return null;
    return { base_url: m[1], api_path: m[2] && m[2] !== '/' ? m[2] : '', api_key: key || '' };
  }

  function badUrl(value) {
    if (!value) return 'Type the address.';
    if (!/^https?:\/\//i.test(value)) return 'It starts with http:// or https://.';
    if (!/^https?:\/\/[^\s\/?#]+/i.test(value) || /\s/.test(value)) return 'That isn’t a whole address.';
    if (/[?#]/.test(value)) return 'Leave off everything from the question mark.';
    return '';
  }

  function withScheme(value, scheme) {
    var text = String(value || '').trim();
    return text && !/^[a-z]+:\/\//i.test(text) ? scheme + '://' + text : text;
  }

  function nameOf(address, taken) {
    var host;
    try { host = new window.URL(withScheme(address, 'https')).hostname; } catch (e) { host = ''; }
    var base = host;
    // A number for a machine has no word in it to take.
    if (!/^[\d.]+$|^\[/.test(host)) {
      var word = host.split('.').filter(function (part) { return ['www', 'api', 'nzb'].indexOf(part) === -1; })[0] || 'Indexer';
      base = word.charAt(0).toUpperCase() + word.slice(1);
    }
    var used = (taken || []).map(function (name) { return String(name).toLowerCase(); });
    var name = base;
    for (var n = 2; used.indexOf(name.toLowerCase()) !== -1; n++) name = base + ' ' + n;
    return name;
  }

  /* The name to give *row* at its new *address*, or null to leave it: only one made from the
     address it had, of a site that has not answered there, is replaced. */
  function renamed(row, address, rows) {
    var taken = rows.filter(function (i) { return i !== row; }).map(function (i) { return i.name; });
    if (row.worked || row.name !== nameOf(row.base_url, taken)) return null;
    var name = nameOf(address, taken);
    return name === row.name ? null : name;
  }

  function answer(data, more) {
    return Object.assign({ data: data, id: null, field: null, text: '', needsPath: false, checked: false }, more);
  }

  /* A refusal that names a field, as {field, text}; null where it names none. */
  function refusal(err) {
    if (err && err.error === 'not_working') {
      return { field: FIELDS[err.data.field] || err.data.field, text: err.data.message, needsPath: err.data.field === 'path' };
    }
    var first = err && err.status === 422 && err.data && Array.isArray(err.data.detail) && err.data.detail[0];
    if (!first || !first.loc) return null;
    var name = first.loc[1];
    if (!LABELS[name]) return null;
    var why = String(first.msg || '').replace(/^Value error, /, '').replace(/\.$/, '');
    return { field: FIELDS[name] || name, text: LABELS[name] + ' ' + why + '.' };
  }

  /* Writes, and reads the page again. NZBGet is checked besides, for what keeps no save back, as
     is anything the server saved without asking it. Once written this never rejects. */
  function save(write, what, words, data) {
    return (write ? MM.reauth.run(write, words) : Promise.resolve({})).then(function (got) {
      var record = got.indexer || got.client;
      var id = record ? record.id : what.id;
      var asked = what.what === 'indexer' ? { what: 'indexer', id: id } : { what: what.what };
      var read = got.checked ? MM.api.get(API) : MM.api.post(API + '/check', asked);
      return read.then(function (fresh) {
        return answer(fresh, { id: id, checked: true });
      }, function (err) {
        var why = UNCHECKED + MM.api.messageOf(err, NO_ANSWER);
        return MM.api.get(API).then(function (fresh) { return fresh; }, function () { return data; })
          .then(function (fresh) { return answer(fresh, { id: id, text: why }); });
      });
    }, function (err) {
      var no = refusal(err);
      if (no) return answer(data, no);
      throw err;
    });
  }

  /* What the check found not working of the thing asked for, whatever its level. */
  function failed(data, what) {
    return (data.failed || []).filter(function (p) {
      return p.about === what.what && (what.what !== 'indexer' || p.id === what.id);
    })[0];
  }

  /* With *wait*, also what happens next and when. */
  function said(p, data, wait) {
    var words = MM.settings.downloadingWords.problem(p, data);
    return [words.title + '.', words.text, wait ? words.todo : ''].filter(Boolean).join(' ');
  }

  function missed(data, what) {
    var thing = what.what === 'indexer' ? 'indexer-' + what.id : what.what;
    if ((data.unchecked || []).indexOf(thing) === -1) return '';
    var p = failed(data, what);
    return p ? said(p, data, true) : 'It couldn’t be checked just now. Try again in a minute.';
  }

  /* Which input of NZBGet's a problem is about; null where what was typed is not at fault. */
  function nzbgetField(p) {
    if (p.code === 'nzbget_never' || p.code === 'nzbget_down' || p.code === 'nzbget_address') return 'url';
    if (p.code === 'nzbget_login') return p.what === 'add_only' ? 'username' : 'password';
    return p.code === 'nzbget_password_unreadable' ? 'password' : null;
  }

  function indexerField(p) {
    if (p.code === 'indexer_key' || p.code === 'indexer_key_unreadable') return 'key';
    if (p.code === 'indexer_address') return p.what === 'path' ? 'path' : 'address';
    // Its limit is used up: it takes what was typed.
    return p.code === 'indexer_limited' || p.code === 'indexer_used_up' ? null : 'address';
  }

  function judged(result, about, fieldOf) {
    if (!result.checked) return result;
    var what = { what: about, id: result.id };
    var p = failed(result.data, what);
    if (p) {
      result.field = fieldOf(p);
      result.text = said(p, result.data);
      result.needsPath = result.field === 'path';
    }
    var why = missed(result.data, what);
    if (why) {
      result.checked = false;
      result.text = UNCHECKED + why;
    }
    return result;
  }

  function nzbget(typed, data) {
    var client = data.nzbget;
    var url = withScheme(typed.url, 'http');
    var username = typed.username === undefined ? undefined : String(typed.username).trim();
    var body = {};
    if (url || !client) {
      var wrong = badUrl(url);
      if (wrong) return Promise.resolve(answer(data, { field: 'url', text: wrong }));
      if (!client || url !== client.url) body.url = url;
    }
    if (username !== undefined && username !== ((client && client.username) || '')) body.username = username;
    if (typed.password) body.password = typed.password;
    Object.assign(body, typed.more);

    var write = null;
    var words = { title: 'Change where NZBGet is?', descText: KEYS_WHY };
    if (!client) {
      write = function () { return MM.api.post(CLIENTS, Object.assign({ name: 'NZBGet' }, body)); };
      words = { title: 'Connect NZBGet?', descText: 'Your password makes sure nobody else can redirect your downloads.' };
    } else if (Object.keys(body).length) {
      write = function () { return MM.api.put(CLIENTS + '/' + client.id, body); };
      if (body.password && !body.url) words.title = 'Save the new password?';
    }
    return save(write, { what: 'nzbget', id: client && client.id }, words, data).then(function (result) {
      // The server's field names are the same as the inputs' here.
      return judged(result, 'nzbget', nzbgetField);
    });
  }

  function indexer(typed, data) {
    var rows = data.indexers || [];
    var row = rows.filter(function (i) { return i.id === typed.id; })[0] || null;
    var adding = typed.id === undefined || typed.id === null;
    var address = withScheme(typed.address, 'https');
    var pasted = split(address);
    var key = (pasted && pasted.api_key) || String(typed.key || '').trim();
    var path = (pasted && pasted.api_path) || String(typed.path || '').trim();
    if (pasted) address = pasted.base_url;

    function no(field, text) { return Promise.resolve(answer(data, { field: field, text: text })); }

    if (address || adding) {
      var wrong = badUrl(address);
      if (wrong) return no('address', wrong);
    }
    if (adding && !key) return no('key', 'Paste the key.');
    if (path && !/^\/[^\s?#]*$/.test(path)) return no('path', 'It starts with a slash, such as /api.');

    var body = {};
    var saved = row || {};
    if (address && address !== saved.base_url) body.base_url = address;
    if (path && path !== (row ? row.api_path : '/api')) body.api_path = path;
    if (key) body.api_key = key;
    Object.assign(body, typed.more);

    var write = null;
    var words = { title: 'Change how ' + (saved.name || 'this indexer') + ' is reached?', descText: KEYS_WHY };
    if (adding) {
      if (!body.name) body.name = nameOf(address, rows.map(function (i) { return i.name; }));
      write = function () { return MM.api.post(INDEXERS, body); };
      words = { title: 'Add this indexer?', descText: 'Your password makes sure nobody else can add one.' };
    } else if (Object.keys(body).length) {
      var name = row && body.base_url && !body.name ? renamed(row, body.base_url, rows) : null;
      if (name) body.name = name;
      write = function () { return MM.api.put(INDEXERS + '/' + typed.id, body); };
    }
    return save(write, { what: 'indexer', id: typed.id }, words, data).then(function (result) {
      return judged(result, 'indexer', indexerField);
    });
  }

  MM.settings.downloadingConnect = {
    nzbget: nzbget, indexer: indexer, nameOf: nameOf, refusal: refusal, split: split, badUrl: badUrl,
    missed: missed
  };
})();
