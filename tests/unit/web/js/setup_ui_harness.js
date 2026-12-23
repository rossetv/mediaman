// Drives a made-up part through setup/ui.js and prints what happened as JSON.
'use strict';
const { load } = require('./setup_dom');

(async () => {
  const page = load(['setup/ui.js']);
  const { MM, doc, click, fire } = page;
  const seen = { watched: [], ran: [], done: [], late: [] };
  MM.setup.part('plex', {
    start: (ctx) => (ctx.state.connected ? 'done' : 'ask'),
    stages: {
      ask: (body) => {
        body.watch((ctx) => seen.watched.push(ctx.state.n));
        body.after(1000, () => seen.ran.push('ask'));
        const live = body.live();
        return {
          lead: 'Made up.',
          html: MM.setup.ui.field({ name: 'tok', label: 'Token', type: 'password' }),
          acts: '<button type="submit" class="btn btn--primary">Go</button><button type="button" data-go="done">Skip</button>',
          submit: (form) => {
            seen.late.push(live());
            MM.setup.ui.refuse(form, 'tok', 'Not that one.');
          },
        };
      },
      done: (body) => ({
        acts: '<button type="submit" class="btn btn--primary">Next</button>',
        submit: () => body.done('Connected'),
      }),
    },
  });

  const ctx = MM.setup.context('setup');
  ctx.state = { n: 1 };
  ctx.done = (name, note) => seen.done.push([name, note]);
  const row = new MM.setup.Row({ name: 'plex', onPress() {} });
  doc.body.appendChild(row.el);
  row.open(ctx, {});
  const q = (s) => row.el.querySelector(s);
  const out = { seen, first: row.body.stage };

  const input = q('input');
  input.value = 'typed';
  fire(doc, q('form'), 'submit');
  out.refused = { kept: input.value, invalid: input.getAttribute('aria-invalid'), help: q('.fs-help').textContent };
  fire(doc, input, 'input');
  out.cleared = { invalid: input.getAttribute('aria-invalid'), help: q('.fs-help').textContent };

  ctx.state = { n: 2 };
  ctx.emit();
  const liveAsk = row.body.live();
  click(doc, q('[data-go="done"]'));
  out.second = row.body.stage;
  ctx.state = { n: 3 };
  ctx.emit();
  await page.tick();
  out.stale = liveAsk();
  fire(doc, q('form'), 'submit');
  row.shut();
  out.shut = { open: row.isOpen(), expanded: row.hd.getAttribute('aria-expanded') };

  // With its one button off, what is drawn takes nothing: the row's own words do.
  MM.setup.part('library', {
    start: () => 'off',
    stages: { off: () => ({ acts: '<button type="submit" class="btn btn--primary" disabled>Bring it over</button>' }) },
  });
  const held = new MM.setup.Row({ name: 'library', onPress() {} });
  doc.body.appendChild(held.el);
  held.open(ctx, {});
  held.body.focus();
  out.offButton = doc.activeElement === held.hd;

  // A stage with nothing to press leaves the keyboard on the row's words, and the next takes it.
  MM.setup.part('tmdb', {
    start: () => 'reading',
    stages: {
      reading: () => ({ html: '<p>Reading</p>' }),
      read: () => ({ acts: '<button type="submit" class="btn btn--primary">Use these</button>' }),
    },
  });
  const wait = new MM.setup.Row({ name: 'tmdb', onPress() {} });
  const other = doc.createElement('button');
  doc.body.append(wait.el, other);
  const through = (meanwhile) => {
    wait.open(ctx, {});
    wait.body.focus();
    if (meanwhile) meanwhile.focus();
    wait.body.go('read');
    return doc.activeElement === other ? 'elsewhere' : doc.activeElement === wait.hd ? 'row' : doc.activeElement.textContent;
  };
  out.onward = [through(), through(other)];

  // Outside a row, a stage with nothing to press yet keeps the keyboard on its heading.
  MM.setup.part('title', { start: () => 'bare', stages: { bare: () => ({ title: 'Choose one' }) } });
  const alone = new MM.setup.Body('title', ctx);
  doc.body.appendChild(alone.box);
  alone.focus();
  out.heading = [doc.activeElement.textContent, doc.activeElement.getAttribute('tabindex')];

  // Held off, a button loses the keyboard, and the question asked meanwhile cannot give it back.
  const back = (moveTo) => {
    const button = doc.createElement('button');
    const elsewhere = doc.createElement('input');
    doc.body.append(button, elsewhere);
    button.focus();
    const undo = MM.setup.ui.busy(button, 'Saving');
    (moveTo === 'elsewhere' ? elsewhere : doc.body).focus();
    undo();
    return doc.activeElement === button;
  };
  out.focus = { lost: back('body'), movedOn: back('elsewhere') };
  process.stdout.write(JSON.stringify(out));
})();
