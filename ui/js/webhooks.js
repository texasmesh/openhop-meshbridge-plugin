'use strict';
/* Mesh Bridge page, part 3: the Webhooks tab. A webhook URL carries its own credential (B13): it
 * goes to the service only inside one `_cmd set_webhook`, which runSecretCmd takes straight back
 * out of config.json (R2a). It is never shown again, stored by this page or logged; the list shows
 * only what runtime.json reports: name, host and the last 4 characters. */

const whBusy = {}, whMsg = {};          // per webhook name: 'test' | 'delete'; {level, text}
let whConfirm = null, addBusy = false, formatTouched = false;

/* What uses a webhook, from the saved config: delete is refused while anything does. */
function usedBy(name) {
  if (!cfg) return [];
  const out = cfg.relay.channels.filter((c) => c.target === name).map((c) => c.channel + ' relay');
  if (cfg.event_target === name) out.push('events');
  return out;
}
function whHealth(w) {
  if (w.last_error && (!w.last_ok || (w.last_error_at || 0) > w.last_ok)) return ['bad', 'Failing'];
  if (w.last_ok) return ['ok', 'Working'];
  return ['', 'Not used yet'];
}

async function testWebhook(name) {
  if (whBusy[name]) return;
  whBusy[name] = 'test'; whMsg[name] = { level: 'load', text: 'Queuing a test message…' }; drawWebhooks(true);
  try {
    await runCmd('test_webhook', { name });
    whMsg[name] = { level: 'ok', text: 'Test queued. “Mesh Bridge test” should appear in that channel within a few seconds; if not, the result shows here as Last error.' };
  } catch (e) { whMsg[name] = { level: 'bad', text: 'Not sent: ' + e.message }; }
  delete whBusy[name]; drawWebhooks(true);
}
async function deleteWebhook(name) {
  whConfirm = null;
  if (whBusy[name]) return;
  whBusy[name] = 'delete'; whMsg[name] = { level: 'load', text: 'Deleting…' }; drawWebhooks(true);
  try {
    await runCmd('delete_webhook', { name });
    delete whMsg[name];
    setResult(els.whListOut, 'ok', 'Deleted “' + name + '”. Mesh Bridge has forgotten its URL. To stop the URL working for good, delete the webhook in Discord or Slack too.');
    els.whListOut.focus();
  } catch (e) { whMsg[name] = { level: 'bad', text: 'Not deleted: ' + e.message }; }
  delete whBusy[name]; drawWebhooks(true);
}

function webhookCard(w) {
  const [hc, ht] = whHealth(w), users = usedBy(w.name), busy = whBusy[w.name], live = running();
  const failing = hc === 'bad';
  return h('li', { class: 'card' },
    h('div', { class: 'card-head' },
      h('div', { class: 'row-info' }, h('span', { class: 'card-title', text: w.name }),
        h('span', { class: 'small muted' }, w.host || 'unknown host', ' · ', h('span', { class: 'mono', text: '••••' + (w.last4 || '????') }), sr(' (last 4 characters of the URL)'))),
      h('div', { class: 'badges' }, badge('', w.format ? FORMATS[w.format] : 'Unknown format'), badge(hc, ht))),
    facts([
      ['Relay', w.relay.sent.toLocaleString() + ' sent · ' + w.relay.dropped.toLocaleString() + ' dropped'],
      ['Events', w.event.sent.toLocaleString() + ' sent · ' + w.event.dropped.toLocaleString() + ' dropped'],
      ['Last OK', w.last_ok ? ago(w.last_ok) + ' (' + when(w.last_ok) + ')' : 'Never'],
      ['Used by', users.length ? users.join(', ') : 'Nothing yet'],
    ]),
    w.last_error && note(failing ? 'bad' : 'warn', (failing ? 'Last error' : 'Earlier error') + (w.last_error_at ? ', ' + ago(w.last_error_at) : ''), w.last_error),
    whConfirm === w.name ? confirmRow('Delete “' + w.name + '”? Mesh Bridge forgets its URL. This can’t be undone; you’d paste the URL again to add it back.', 'Yes, delete', () => deleteWebhook(w.name), () => { whConfirm = null; drawWebhooks(true); focusFk(els.whList, 'del:' + w.name); })
      : h('div', { class: 'actions gap-top' },
        btn('test:' + w.name, busy === 'test' ? 'Sending…' : 'Send test', null, () => testWebhook(w.name), !!busy || !live),
        btn('del:' + w.name, busy === 'delete' ? 'Deleting…' : 'Delete', 'danger-ghost', () => { whConfirm = w.name; drawWebhooks(true); focusFk(els.whList, 'no'); }, !!busy || !live || users.length > 0)),
    users.length > 0 && whConfirm !== w.name && h('p', { class: 'hint', text: 'To delete it, first point ' + users.join(' and ') + ' at another webhook.' }),
    resultLine(whMsg[w.name]));
}
function drawWebhooks(force) {
  if (!els.whList) return;
  const list = webhooks(), s = serviceStatus();
  if (!changed('wh', [list, s.level, cfg, whBusy, whMsg, whConfirm, minute()]) && !force) return;
  if (s.level !== 'ok' && !list.length) rebuildKeep(els.whList, h('p', { class: 'muted', text: s.level === 'load' ? 'Loading…' : 'The webhook list comes from the Mesh Bridge service, which isn’t running.' }));
  else if (!list.length) rebuildKeep(els.whList, empty('No webhooks yet', 'Add one below. Discord and Slack each give you a webhook URL for a channel; any service that accepts a JSON POST works as Generic.'));
  else rebuildKeep(els.whList, h('ul', { class: 'cards' }, list.map(webhookCard)));
  drawAddState();
}

// ---------------------------------------------------------------- add a webhook
function drawAddState() {
  const name = els.whName.value.trim(), exists = webhooks().some((w) => w.name === name);
  els.whAdd.disabled = addBusy || !running();
  els.whAdd.textContent = addBusy ? 'Saving…' : exists ? 'Replace URL' : 'Add webhook';
  els.whReplaceHint.textContent = exists ? '“' + name + '” already exists: saving replaces its URL and format. Use this to swap in a new URL after rotating it.' : '';
  els.whLive.textContent = running() ? '' : 'Adding a webhook needs the Mesh Bridge service, and it isn’t running right now.';
}
const nameMsg = (v) => (NAME_RE.test(v) ? '' : v ? 'Use 1 to 32 letters, digits, spaces, _ or -.' : 'Give the webhook a name, such as “discord-mesh”.');
async function addWebhook(ev) {
  ev.preventDefault();
  if (addBusy) return;
  const name = els.whName.value.trim(), format = els.whFormat.value;
  const okN = fieldError(fName, nameMsg(name));
  const okU = fieldError(fUrl, webhookUrlError(els.whUrl.value, format));
  if (!okN || !okU) { (okN ? els.whUrl : els.whName).focus(); return; }
  addBusy = true; drawAddState();
  setResult(els.whOut, 'load', 'Handing the URL to Mesh Bridge…');
  const args = { name, url: els.whUrl.value.trim(), format };
  const res = await runSecretCmd('set_webhook', args);
  addBusy = false;
  if (res.ok) {
    els.whUrl.value = ''; els.whName.value = ''; formatTouched = false; els.whFormat.value = 'discord';
    const host = str(res.result.host, 253), last4 = str(res.result.last4, 4);
    setResult(els.whOut, res.cleanErr ? 'warn' : 'ok', 'Saved “' + (str(res.result.name, 32) || name) + '”' + (host ? ' (' + host + (last4 ? ', ending ' + last4 : '') + ')' : '') + '. The URL won’t be shown again. Use Send test to check it.' + (res.cleanErr ? ' ' + res.cleanErr : ''));
    await refreshRuntime();
  } else {
    setResult(els.whOut, 'bad', 'Not saved: ' + res.error + (res.cleanErr ? ' ' + res.cleanErr : ''));
  }
  drawWebhooks(true);
  els.whOut.focus();
}
let fName, fUrl, fFormat;
function buildWebhooks() {
  els.whList = h('div');
  els.whListOut = h('p', { class: 'result', role: 'status', tabindex: -1 });
  els.whName = h('input', { type: 'text', maxlength: 32, autocomplete: 'off', spellcheck: 'false', on: { input: drawAddState, blur: () => { if (els.whName.value) fieldError(fName, nameMsg(els.whName.value.trim())); } } });
  els.whUrl = h('input', { type: 'url', inputmode: 'url', autocomplete: 'off', spellcheck: 'false', autocapitalize: 'off', placeholder: 'https://discord.com/api/webhooks/…',
    on: { input: () => { const k = detectFormat(els.whUrl.value); if (k && !formatTouched) els.whFormat.value = k; },
      blur: () => { if (els.whUrl.value) fieldError(fUrl, webhookUrlError(els.whUrl.value, els.whFormat.value)); } } });
  els.whFormat = h('select', { on: { change: () => { formatTouched = true; if (els.whUrl.value) fieldError(fUrl, webhookUrlError(els.whUrl.value, els.whFormat.value)); } } },
    Object.entries(FORMATS).map(([v, t]) => h('option', { value: v, text: t })));
  fName = field('f-wh-name', 'Name', els.whName, 'How you’ll pick it for a channel or for events. Letters, digits, spaces, _ and -.');
  fUrl = field('f-wh-url', 'Webhook URL', els.whUrl, 'Kept by the Mesh Bridge service in a private file. This page never shows it again; you’ll see only its host and last 4 characters.');
  fFormat = field('f-wh-format', 'Format', els.whFormat, 'Picked for you from the URL. Discord and Slack URLs must use their own format; Generic sends plain JSON.');
  els.whAdd = h('button', { type: 'submit', class: 'primary', text: 'Add webhook' });
  els.whReplaceHint = h('p', { class: 'hint', role: 'status' });
  els.whLive = h('p', { class: 'hint' });
  els.whOut = h('p', { class: 'result', role: 'status', tabindex: -1 });
  const form = h('form', { novalidate: true, autocomplete: 'off', on: { submit: addWebhook } },
    h('div', { class: 'grid2' }, fName.wrap, fFormat.wrap), fUrl.wrap,
    h('div', { class: 'actions' }, els.whAdd), els.whReplaceHint, els.whLive, els.whOut);
  tabPanels.webhooks.append(
    panel('wh', 'Webhooks', 'Where Mesh Bridge posts relayed messages and events. Each has its own hourly budget: 30 relayed messages and 10 events, so a busy channel never crowds out events.', els.whList, els.whListOut),
    panel('whadd', 'Add a webhook', null, form));
  cfgListeners.push(() => drawWebhooks(true));
}
