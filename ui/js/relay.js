'use strict';
/* Mesh Bridge page, part 4: the Channel relay tab. Relay is off until a hashtag channel, or Public,
 * is opted in by name (B20). Channel names and counts come from config.json and runtime.json and are shown
 * as text only. The page tells the operator what they owe the people being relayed (B23). */

let relayBusy = false, relayMsg = null, relayDirty = false, relaySaving = false, relayConfirm = null;

/* "Discord", "Discord and Slack", …: where this bridge's relayed channels actually go. */
function relayServices() {
  const fm = {};
  for (const w of webhooks()) fm[w.name] = w.format;
  const names = [...new Set((cfg ? cfg.relay.channels : []).map((c) => fm[c.target]).filter(Boolean))]
    .map((f) => (f === 'generic' ? 'a webhook service' : FORMATS[f]));
  if (!names.length) return 'Discord or Slack';
  return names.length === 1 ? names[0] : names.slice(0, -1).join(', ') + ' and ' + names[names.length - 1];
}

/* Change the channel list: re-read, edit, save, re-read. One change at a time. */
async function editChannels(fn, okText) {
  if (relayBusy) return false;
  relayBusy = true; relayMsg = { level: 'load', text: 'Saving…' }; drawRelay(true);
  let ok = true;
  try {
    await saveAndReload((c) => {
      const raw = isObj(c.relay) ? c.relay : {};
      c.relay = Object.assign({}, raw, { channels: fn(normConfig(c).relay.channels) });
    });
    relayMsg = { level: 'ok', text: okText };
  } catch (e) { ok = false; relayMsg = { level: 'bad', text: 'Not saved: ' + e.message }; }
  relayBusy = false; drawRelay(true);
  return ok;
}
const chMsg = (v) => (CHANNEL_RE.test(v) ? '' : !v || v === '#' ? 'Enter a hashtag channel, such as #mesh, or Public.'
  : 'A hashtag channel is # followed by 1 to 31 letters, digits, _ or -. For the Public channel, type Public.');
const PUBLIC_WARN = 'Public is every node’s default channel: nobody on it chose to be bridged, and you can’t tell them all. Relay it only if your community has agreed.';
async function addChannel(ev) {
  ev.preventDefault();
  let v = els.chName.value.trim();
  if (v.toLowerCase() === 'public') v = 'Public';  // the Public channel; #public is a hashtag channel
  else if (v && !v.startsWith('#')) v = '#' + v;
  els.chName.value = v;
  const target = els.chTarget.value;
  let msg = chMsg(v);
  if (!msg && cfg && cfg.relay.channels.some((c) => c.channel.toLowerCase() === v.toLowerCase())) msg = v + ' is already relayed. Change its webhook in the list above.';
  if (!msg && cfg && cfg.relay.channels.length >= LIMITS.channels) msg = 'Mesh Bridge relays at most ' + LIMITS.channels + ' channels. Remove one first.';
  if (!fieldError(fCh, msg)) { els.chName.focus(); return; }
  if (!fieldError(fChT, target ? '' : 'Choose the webhook to post to.')) { els.chTarget.focus(); return; }
  // #public is a hashtag channel, not Public: say so once; Add again with the same text goes ahead.
  if (v.toLowerCase() === '#public' && els.chName.dataset.publicHint !== v) {
    els.chName.dataset.publicHint = v;
    fieldError(fCh, 'That’s the hashtag channel ' + v + ', not the Public channel. To relay Public, type Public. To relay ' + v + ' anyway, select Add channel again.');
    els.chName.focus(); return;
  }
  delete els.chName.dataset.publicHint;
  if (await editChannels((list) => list.concat([{ channel: v, target }]), 'Relaying ' + v + ' to “' + target + '”. ' + (v === 'Public' ? PUBLIC_WARN : 'Tell people on ' + v + ' that it’s bridged.'))) els.chName.value = '';
}
function channelRow(c, stats) {
  const sel = h('select', { 'data-fk': 'tgt:' + c.channel, disabled: relayBusy, on: { change: (e) => {
    const t = e.target.value;
    editChannels((list) => list.map((x) => (x.channel === c.channel ? { channel: x.channel, target: t } : x)), c.channel + ' now goes to “' + t + '”.');
  } } });
  webhookOptions(sel, c.target);
  sel.setAttribute('aria-label', 'Webhook for ' + c.channel);
  const missing = !webhooks().some((w) => w.name === c.target);
  const st = stats || { relayed: 0, optout: 0, blocked: 0, rate: 0, last_at: null };
  return h('li', { class: 'card' },
    h('div', { class: 'card-head' },
      h('span', { class: 'card-title', text: c.channel }),
      h('div', { class: 'ch-target' }, h('span', { class: 'small muted', 'aria-hidden': 'true', text: 'to' }), sel)),
    h('ul', { class: 'counts', 'aria-label': 'Counts for ' + c.channel },
      h('li', null, h('span', { class: 'count-v', text: fmtN(st.relayed) }), ' relayed'),
      h('li', null, h('span', { class: 'count-v', text: fmtN(st.optout) }), ' opted out'),
      h('li', null, h('span', { class: 'count-v', text: fmtN(st.blocked) }), ' blocked sender'),
      h('li', null, h('span', { class: 'count-v', text: fmtN(st.rate) }), ' over rate limit')),
    h('p', { class: 'small muted', text: st.last_at ? 'Last relayed ' + ago(st.last_at) + ' (' + when(st.last_at) + ')' : 'Nothing relayed yet' }),
    c.channel === 'Public' && note('warn', null, PUBLIC_WARN),
    missing && note('warn', null, 'The webhook “' + c.target + '” doesn’t exist any more, so nothing from ' + c.channel + ' is posted. Choose another one.'),
    relayConfirm === c.channel ? confirmRow('Stop relaying ' + c.channel + '? Messages already posted stay where they are.', 'Stop relaying',
      () => { relayConfirm = null; editChannels((list) => list.filter((x) => x.channel !== c.channel), 'Stopped relaying ' + c.channel + '.'); },
      () => { relayConfirm = null; drawRelay(true); focusFk(els.chList, 'rm:' + c.channel); })
      : h('div', { class: 'actions gap-top' }, btn('rm:' + c.channel, 'Stop relaying', 'danger-ghost ghost-sm', () => { relayConfirm = c.channel; drawRelay(true); focusFk(els.chList, 'no'); }, relayBusy)));
}
function drawRelay(force) {
  if (!els.chList) return;
  const r = relayRt(), list = cfg ? cfg.relay.channels : null, hooks = webhooks();
  if (!changed('relay', [r, list, hooks, relayBusy, relayMsg, relayConfirm, cfgState, minute()]) && !force) return;
  els.notice.textContent = 'Tell people on each channel that it’s relayed to ' + relayServices() + '. Messages that reach Discord or Slack can’t be recalled by this plugin. Anyone can post as any name.';
  if (!list) rebuildKeep(els.chList, h('p', { class: 'muted', text: cfgState === 'error' ? 'Settings couldn’t be loaded.' : 'Loading…' }));
  else if (!list.length) rebuildKeep(els.chList, h('p', { class: 'state-line' }, badge('', 'Off'), ' No channels are relayed. Add one below to start.'));
  else rebuildKeep(els.chList, h('p', { class: 'state-line' }, badge('ok', 'On'), ' Relaying ' + plural(list.length, 'channel', 'channels') + '.'),
    h('ul', { class: 'cards' }, list.map((c) => channelRow(c, r.channels[c.channel]))));
  setResult(els.chOut, relayMsg ? relayMsg.level : '', relayMsg ? relayMsg.text : '');
  // Adding needs a webhook to post to.
  const noHooks = !hooks.length;
  els.chForm.hidden = noHooks;
  els.chNoHooks.hidden = !noHooks;
  const cur = els.chTarget.value;
  webhookOptions(els.chTarget, hooks.some((w) => w.name === cur) ? cur : hooks.length === 1 ? hooks[0].name : '', 'Choose a webhook…');
  els.chAdd.disabled = relayBusy || !cfg;
  els.chAdd.textContent = relayBusy ? 'Saving…' : 'Add channel';
  if (cfg && !relayDirty) fillRelayForm();
}

// ---------------------------------------------------------------- filters and links
function fillRelayForm() {
  els.marker.value = cfg.relay.nobridge_marker;
  els.blocked.value = cfg.relay.blocked_senders.join('\n');
  els.links.checked = cfg.relay.relay_links;
}
const markerMsg = (v) => (v.length >= 2 && v.length <= 32 && !/\s/.test(v) ? '' : 'Use 2 to 32 characters with no spaces, such as #nobridge.');
function blockedList() {
  return [...new Set(els.blocked.value.split('\n').map((s) => s.trim()).filter(Boolean))];
}
function blockedMsg(list) {
  if (list.length > LIMITS.blocked) return 'At most ' + LIMITS.blocked + ' names; you have ' + list.length + '.';
  const long = list.find((s) => s.length > LIMITS.sender);
  return long ? 'Names are at most ' + LIMITS.sender + ' characters, as on the mesh. Shorten “' + long.slice(0, 40) + '”.' : '';
}
async function saveRelayForm(ev) {
  ev.preventDefault();
  if (relaySaving) return;
  const marker = els.marker.value.trim(), blocked = blockedList();
  const okM = fieldError(fMarker, markerMsg(marker)), okB = fieldError(fBlocked, blockedMsg(blocked));
  if (!okM || !okB) { (okM ? els.blocked : els.marker).focus(); return; }
  relaySaving = true; els.relaySave.disabled = true; els.relaySave.textContent = 'Saving…'; setResult(els.relaySaveOut, '', '');
  try {
    const links = els.links.checked;
    await saveConfig((c) => {
      c.relay = Object.assign({}, isObj(c.relay) ? c.relay : {}, { nobridge_marker: marker, blocked_senders: blocked, relay_links: links });
    });
    relayDirty = false;
    setResult(els.relaySaveOut, 'ok', 'Saved. Mesh Bridge picks this up within a few seconds.');
    await loadConfig();
  } catch (e) { setResult(els.relaySaveOut, 'bad', 'Not saved: ' + e.message); }
  relaySaving = false; els.relaySave.disabled = false; els.relaySave.textContent = 'Save filters';
}
let fCh, fChT, fMarker, fBlocked;
function buildRelay() {
  const mark = () => { relayDirty = true; };
  els.notice = h('p', { class: 'small' });
  els.chList = h('div');
  els.chOut = h('p', { class: 'result', role: 'status', tabindex: -1 });
  els.chName = h('input', { type: 'text', maxlength: 32, autocomplete: 'off', spellcheck: 'false', autocapitalize: 'off', placeholder: '#mesh' });
  els.chTarget = h('select');
  fCh = field('f-ch', 'Channel', els.chName, 'As it’s named on the mesh, or Public for the Public channel. Private channels can’t be relayed.');
  fChT = field('f-ch-target', 'Post to', els.chTarget);
  els.chAdd = h('button', { type: 'submit', class: 'primary', text: 'Add channel' });
  els.chForm = h('form', { novalidate: true, class: 'add-row', on: { submit: addChannel } }, fCh.wrap, fChT.wrap, h('div', { class: 'actions' }, els.chAdd));
  els.chNoHooks = empty('Add a webhook first', 'A channel needs somewhere to post. Add a Discord, Slack or generic webhook, then come back here.', goTab('webhooks', 'Go to Webhooks'));
  els.chNoHooks.hidden = true;

  els.marker = h('input', { type: 'text', maxlength: 32, autocomplete: 'off', spellcheck: 'false', on: { input: mark } });
  els.blocked = h('textarea', { rows: 4, spellcheck: 'false', on: { input: mark } });
  els.links = h('input', { type: 'checkbox', on: { change: mark } });
  fMarker = field('f-marker', 'Opt-out marker', els.marker, 'A message containing this is never relayed. Tell people on the channel about it.');
  fBlocked = field('f-blocked', 'Blocked senders', els.blocked, 'One name per line, as typed on the mesh; case doesn’t matter. Up to ' + LIMITS.blocked + '. Names aren’t verified, so this stops casual noise, not someone determined.');
  els.relaySave = h('button', { type: 'submit', class: 'primary', text: 'Save filters' });
  els.relaySaveOut = h('p', { class: 'result', role: 'status' });
  const form = h('form', { novalidate: true, on: { submit: saveRelayForm } }, fMarker.wrap, fBlocked.wrap,
    checkField('f-links', 'Relay links', els.links, 'Off: links are shown as hxxps[:]// so they can’t be clicked. On: links are posted as typed, so anyone on the mesh can put a clickable link in your Discord or Slack.'),
    h('div', { class: 'actions' }, els.relaySave), els.relaySaveOut);

  tabPanels.relay.append(
    panel('relay', 'Channel relay', 'Posts messages from the hashtag channels you choose, and Public if you add it, as “[#channel] sender: text”. Nothing else is sent: no signal, path, position or key. Private channels and direct messages are never relayed.',
      h('div', { class: 'note warn notice' }, h('strong', { text: 'Before you relay a channel' }), els.notice),
      h('div', { class: 'gap-top' }, els.chList), els.chOut,
      h('h3', { class: 'sub-title', text: 'Add a channel' }), els.chForm, els.chNoHooks),
    panel('filters', 'Filters and links', 'Saved to Mesh Bridge’s settings; other settings are left alone.', form));
  cfgListeners.push(() => drawRelay(true));
}
