'use strict';
/* Mesh Bridge page, part 5: the Events tab. New nodes, repeaters gone silent (only those on the
 * operator's watchlist, B9) and hop-hash collisions, posted to one webhook. Node names come from the
 * mesh and are shown as text only. */

let evDirty = false, evSaving = false, wlBusy = false, wlMsg = null, found = null;   // found: {keys:[], skipped, already}

function fillEventsForm() {
  webhookOptions(els.evTarget, cfg.event_target, 'Nobody: events are off');
  els.evNew.checked = cfg.events.new_node; els.evSilence.checked = cfg.events.silence; els.evColl.checked = cfg.events.collision;
  els.evHours.value = String(cfg.silence_hours);
}
const hoursMsg = () => { const n = Number(els.evHours.value); return els.evHours.value.trim() !== '' && Number.isInteger(n) && n >= 1 && n <= 168 ? '' : 'Enter a whole number of hours from 1 to 168 (a week).'; };
async function saveEvents(ev) {
  ev.preventDefault();
  if (evSaving) return;
  if (!fieldError(fHours, hoursMsg())) { els.evHours.focus(); return; }
  evSaving = true; els.evSave.disabled = true; els.evSave.textContent = 'Saving…'; setResult(els.evOut, '', '');
  const v = { event_target: els.evTarget.value || null, events: { new_node: els.evNew.checked, silence: els.evSilence.checked, collision: els.evColl.checked }, silence_hours: Number(els.evHours.value) };
  try {
    await saveConfig((c) => { c.event_target = v.event_target; c.events = Object.assign({}, isObj(c.events) ? c.events : {}, v.events); c.silence_hours = v.silence_hours; });
    evDirty = false;
    const any = v.events.new_node || v.events.silence || v.events.collision;
    setResult(els.evOut, v.event_target || !any ? 'ok' : 'warn', !v.event_target && any ? 'Saved, but events stay off until you choose a webhook to send them to.'
      : 'Saved. Mesh Bridge picks this up within a few seconds.');
    await loadConfig();
  } catch (e) { setResult(els.evOut, 'bad', 'Not saved: ' + e.message); }
  evSaving = false; els.evSave.disabled = false; els.evSave.textContent = 'Save event settings';
}

// ---------------------------------------------------------------- watchlist
/* Pull every 64-hex key out of whatever was pasted (a list from openHop, a log, a chat message). */
function findKeys(text) {
  const have = new Set(cfg ? cfg.watchlist : []), keys = [], seen = new Set();
  let skipped = 0, already = 0;
  for (const tok of text.split(/[^0-9A-Fa-f]+/)) {
    if (!tok) continue;
    if (tok.length !== 64) { if (tok.length >= 16) skipped++; continue; }
    const k = tok.toLowerCase();
    if (seen.has(k)) continue;
    seen.add(k);
    if (have.has(k)) already++; else keys.push(k);
  }
  return { keys, skipped, already, picked: new Set(keys) };
}
function onFind() {
  const text = els.wlPaste.value;
  if (!text.trim()) { fieldError(fPaste, 'Paste at least one public key.'); els.wlPaste.focus(); return; }
  found = findKeys(text);
  const msg = !found.keys.length ? (found.already ? 'Every key found is already on the watchlist.' : 'No 64-character hex public keys found in that text.') : '';
  fieldError(fPaste, msg);
  drawEvents(true);
  if (found.keys.length) focusFk(els.wlFound, 'wladd');
}
async function addPicked() {
  if (wlBusy || !found) return;
  const add = found.keys.filter((k) => found.picked.has(k));
  if (!add.length) return;
  const room = LIMITS.watchlist - (cfg ? cfg.watchlist.length : 0);
  if (add.length > room) { wlMsg = { level: 'bad', text: 'The watchlist holds ' + LIMITS.watchlist + ' repeaters; there’s room for ' + Math.max(0, room) + ' more. Untick some, or remove some first.' }; drawEvents(true); return; }
  if (await editWatchlist((wl) => wl.concat(add.filter((k) => !wl.includes(k))), 'Added ' + plural(add.length, 'repeater', 'repeaters') + ' to the watchlist.')) {
    found = null; els.wlPaste.value = ''; fieldError(fPaste, '');
  }
}
async function editWatchlist(fn, okText) {
  if (wlBusy) return false;
  wlBusy = true; wlMsg = { level: 'load', text: 'Saving…' }; drawEvents(true);
  let ok = true;
  try {
    await saveAndReload((c) => { c.watchlist = fn(normConfig(c).watchlist).slice(0, LIMITS.watchlist); });
    wlMsg = { level: 'ok', text: okText };
  } catch (e) { ok = false; wlMsg = { level: 'bad', text: 'Not saved: ' + e.message }; }
  wlBusy = false; drawEvents(true);
  return ok;
}
const keyLabel = (k, name) => h('span', { class: 'key-label' }, name ? h('bdi', { class: 'nm strong', text: name }) : null,
  h('span', { class: 'mono key', title: k, text: shortKey(k) }), sr(' public key ' + k));

function drawEvents(force) {
  if (!els.wl) return;
  const e = eventsRt(), hooks = webhooks();
  if (!changed('events', [e, cfg, hooks, wlBusy, wlMsg, found && [found.keys, [...found.picked]], cfgState, minute()]) && !force) return;
  if (cfg && !evDirty) fillEventsForm();
  els.evSave.disabled = evSaving || !cfg;

  // Status
  const names = {};
  for (const s of e.silent) names[s.pubkey] = s.name;
  rebuild(els.evStatus, facts([
    ['New nodes waiting', e.pending_new ? plural(e.pending_new, 'node', 'nodes') + ' (sent in the next batch)' : 'None'],
    ['Last batch sent', e.last_batch_at ? ago(e.last_batch_at) + ' (' + when(e.last_batch_at) + ')' : 'Not yet'],
    ['Collisions known', fmtN(e.collisions_known)],
    !e.silent.length && ['Silent now', 'None on the watchlist'],
  ]),
  e.silent.length && h('div', null, h('p', { class: 'small strong', text: 'Silent now' }), h('ul', { class: 'rows' }, e.silent.map((s) => h('li', null,
    keyLabel(s.pubkey, s.name), h('span', { class: 'small muted', text: s.last_seen ? 'last heard ' + ago(s.last_seen) : 'never heard' }))))));

  // Watchlist
  const wl = cfg ? cfg.watchlist : [];
  els.wlCount.textContent = cfg ? wl.length + ' of ' + LIMITS.watchlist : '';
  rebuildKeep(els.wl, !cfg ? h('p', { class: 'muted', text: 'Loading…' })
    : !wl.length ? h('p', { class: 'muted small', text: 'No repeaters yet. Silence alerts are sent only for repeaters on this list.' })
      : h('ul', { class: 'rows' }, wl.map((k) => h('li', null, keyLabel(k, names[k]),
        btn('wlrm:' + k, 'Remove', 'ghost-sm', () => editWatchlist((list) => list.filter((x) => x !== k), 'Removed ' + shortKey(k) + ' from the watchlist.'), wlBusy)))));
  setResult(els.wlOut, wlMsg ? wlMsg.level : '', wlMsg ? wlMsg.text : '');

  // Keys found in the pasted text: tick the ones to add.
  if (!found || !found.keys.length) { rebuild(els.wlFound, found && (found.skipped || found.already) ? h('p', { class: 'hint', text: foundSummary() }) : null); return; }
  const n = found.picked.size;
  rebuildKeep(els.wlFound, h('fieldset', { class: 'picks' }, h('legend', { class: 'small strong', text: 'Found ' + plural(found.keys.length, 'key', 'keys') + ': tick the ones to watch' }),
    found.keys.map((k, i) => {
      const cb = h('input', { type: 'checkbox', id: 'wlp-' + i, 'data-fk': 'wlp:' + k, on: { change: (ev) => { if (ev.target.checked) found.picked.add(k); else found.picked.delete(k); drawEvents(true); } } });
      cb.checked = found.picked.has(k);
      return h('div', { class: 'check pick' }, cb, h('label', { for: 'wlp-' + i, class: 'mono key', text: k }));
    })),
  foundSummary() && h('p', { class: 'hint', text: foundSummary() }),
  h('div', { class: 'actions gap-top' }, btn('wladd', wlBusy ? 'Adding…' : 'Add ' + plural(n, 'repeater', 'repeaters'), 'primary', addPicked, wlBusy || !n),
    btn('wlcancel', 'Cancel', null, () => { found = null; drawEvents(true); els.wlPaste.focus(); })));
}
function foundSummary() {
  if (!found) return '';
  return [found.already && plural(found.already, 'key is', 'keys are') + ' already on the watchlist',
    found.skipped && plural(found.skipped, 'entry was', 'entries were') + ' ignored: not a 64-character key'].filter(Boolean).join('. ') + (found.already || found.skipped ? '.' : '');
}

let fHours, fPaste;
function buildEvents() {
  const mark = () => { evDirty = true; };
  els.evTarget = h('select', { on: { change: mark } });
  els.evNew = h('input', { type: 'checkbox', on: { change: mark } });
  els.evSilence = h('input', { type: 'checkbox', on: { change: mark } });
  els.evColl = h('input', { type: 'checkbox', on: { change: mark } });
  els.evHours = h('input', { type: 'number', min: 1, max: 168, step: 1, inputmode: 'numeric', on: { input: mark, blur: () => { if (els.evHours.value !== '' || els.evHours.getAttribute('aria-invalid')) fieldError(fHours, hoursMsg()); } } });
  fHours = field('f-ev-hours', 'Silent after (hours)', els.evHours, 'A watched repeater not heard for this long counts as silent. 1 to 168.');
  els.evSave = h('button', { type: 'submit', class: 'primary', text: 'Save event settings' });
  els.evOut = h('p', { class: 'result', role: 'status' });
  const form = h('form', { novalidate: true, on: { submit: saveEvents } },
    field('f-ev-target', 'Send events to', els.evTarget, 'Events share the webhook’s budget of 10 posts an hour, separate from relayed messages.').wrap,
    h('fieldset', { class: 'plain' }, h('legend', { class: 'label', text: 'Events' }),
      checkField('f-ev-new', 'New node heard', els.evNew, 'Batched: one post every 5 minutes at most, listing up to 20 nodes, then “+N more”. Anyone can create nodes, so this can be busy.'),
      checkField('f-ev-silence', 'Repeater gone silent', els.evSilence, 'Only for repeaters on the watchlist below.'),
      checkField('f-ev-coll', 'New hop-hash collision', els.evColl, 'Two repeaters whose keys start with the same byte, which confuses routing. Batched like new nodes.')),
    fHours.wrap,
    h('div', { class: 'actions' }, els.evSave), els.evOut);

  els.evStatus = h('div');
  els.wl = h('div');
  els.wlCount = h('span', { class: 'count' });
  els.wlOut = h('p', { class: 'result', role: 'status', tabindex: -1 });
  els.wlPaste = h('textarea', { rows: 3, spellcheck: 'false', autocapitalize: 'off', placeholder: 'One or more 64-character hex keys, or any text that contains them' });
  fPaste = field('f-wl-paste', 'Add repeaters by public key', els.wlPaste, 'Paste keys typed in, or a whole list copied from openHop: Mesh Bridge picks out every 64-character hex key and lets you choose.');
  els.wlFound = h('div');
  tabPanels.events.append(
    panel('events', 'Events', 'Posts to one webhook when something changes on the mesh. Names are as advertised, unverified.', form),
    h('section', { class: 'panel', 'aria-labelledby': 'h-wl' }, h('h2', { class: 'display panel-title', id: 'h-wl' }, 'Silence watchlist ', els.wlCount),
      els.wl, els.wlOut, h('div', { class: 'gap-top' }, fPaste.wrap, h('div', { class: 'actions' }, btn('wlfind', 'Find keys', null, onFind)), els.wlFound)),
    panel('evstatus', 'Status', null, els.evStatus));
  cfgListeners.push(() => drawEvents(true));
}
