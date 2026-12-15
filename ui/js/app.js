'use strict';
/* Mesh Bridge page, part 2: state, checks, tabs, banners, the openHop connection (token lifecycle)
 * and polling. webhooks.js, relay.js, events.js and mqtt.js draw their tabs; boot() runs from
 * mqtt.js, the last script. Uses api.js.
 * Everything from runtime.json, config.json, a _cmd result or openHop is untrusted: it is checked
 * here and reaches the DOM only as text (h()). */

const POLL_MS = 2000, FAST_MS = 500, STALE_S = 20, CMD_WAIT_MS = 20000, CONNECT_WAIT_MS = 30000, CFG_RELOAD_MS = 30000;

let rt = null, rtState = 'loading', rtError = '';   // runtime.json; state: loading | ok | empty | error
// Is the service alive? Judge by the BROWSER's clock: when did updated_at last change? Comparing
// updated_at with Date.now() would misfire whenever the repeater's clock is off.
let beatValue = null, beatSeenAt = 0, beatChanged = false;
const els = {};

const repeaterNow = () => (rt && typeof rt.updated_at === 'number' && beatSeenAt ? Math.round(rt.updated_at * 1000 + (Date.now() - beatSeenAt)) : Date.now());

/* One answer to "is the service up?": checking until the heartbeat has changed at least once
 * since this page opened (a stale file from a dead service never changes), then running. */
function serviceStatus() {
  if (rtState === 'loading') return { level: 'load', pill: 'Loading' };
  if (rtState === 'error') return { level: 'bad', pill: 'Offline', title: "Can't reach the repeater", msg: 'Check your connection and that you are signed in to openHop.', detail: rtError };
  if (rtState === 'empty') return { level: 'bad', pill: 'Offline', title: "The Mesh Bridge service isn't running", msg: "It hasn't reported anything yet. Enable Mesh Bridge on openHop's Plugins page, or restart it." };
  if (Date.now() - beatSeenAt > STALE_S * 1000) return { level: 'bad', pill: 'Offline', title: "The Mesh Bridge service isn't running", msg: "It hasn't reported in over " + STALE_S + ' seconds. Restart it on openHop’s Plugins page.' };
  if (!beatChanged) return { level: 'load', pill: 'Checking', title: 'Checking the Mesh Bridge service…', msg: 'This takes a few seconds.' };
  return { level: 'ok', pill: 'Running' };
}
const running = () => serviceStatus().level === 'ok';

// ---------------------------------------------------------------- the contract's rules (DESIGN.md Contracts 1.0)
const HEX64 = /^[0-9a-f]{64}$/;
const NAME_RE = /^[A-Za-z0-9 _-]{1,32}$/;           // webhook name
const CHANNEL_RE = /^(#[A-Za-z0-9_-]{1,31}|Public)$/; // hashtag channel, or Public (B20)
const FORMATS = { discord: 'Discord', slack: 'Slack', generic: 'Generic JSON' };
const LIMITS = { channels: 20, watchlist: 50, blocked: 200, sender: 32 };
const int0 = (v) => (Number.isInteger(v) && v >= 0 ? v : 0);
const numOr = (v, d = null) => (typeof v === 'number' && isFinite(v) ? v : d);
const intIn = (v, lo, hi, d) => (Number.isInteger(v) && v >= lo && v <= hi ? v : d);
const sub = (k, from) => { const o = from === undefined ? rt : from; return o && isObj(o[k]) ? o[k] : {}; };
const arr = (v) => (Array.isArray(v) ? v : []);

/* B6: a webhook's format must match its host. Same rules as the service's set_webhook check; the
 * service has the last word. The URL itself never appears in a message. */
const DISCORD_HOSTS = ['discord.com', 'discordapp.com'];
function parseHttps(raw) {
  try { const u = new URL(raw); return u.protocol === 'https:' && u.hostname ? u : null; } catch (_) { return null; }
}
function detectFormat(raw) {
  const u = parseHttps(raw.trim());
  if (!u) return null;
  const host = u.hostname.toLowerCase();
  if (DISCORD_HOSTS.includes(host)) return 'discord';
  if (host === 'hooks.slack.com') return 'slack';
  return null;
}
function webhookUrlError(raw, format) {
  const v = raw.trim();
  if (!v) return 'Paste the webhook URL.';
  if (v.length > 2000 || /\s/.test(v)) return 'That doesn’t look like a single URL. Paste just the webhook URL.';
  const u = parseHttps(v);
  if (!u) return 'Enter a full https:// URL.';
  const host = u.hostname.toLowerCase(), kind = detectFormat(v);
  if (format === 'discord' && !(DISCORD_HOSTS.includes(host) && u.pathname.startsWith('/api/webhooks/')))
    return 'A Discord webhook URL starts with https://discord.com/api/webhooks/. Copy it from the Discord channel’s Integrations → Webhooks.';
  if (format === 'slack' && host !== 'hooks.slack.com') return 'A Slack webhook URL starts with https://hooks.slack.com/. Copy it from your Slack app’s Incoming Webhooks page.';
  if (format === 'generic' && kind) return 'This is a ' + FORMATS[kind] + ' webhook. Choose the ' + FORMATS[kind] + ' format so mentions, embeds and link previews are switched off.';
  return '';
}

/* Plain MQTT is allowed only to loopback, RFC1918/ULA or .local hosts (the service enforces it). */
const HOST_RE = /^(?=.{1,253}$)[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*\.?$/;
const IPV6_RE = /^[0-9A-Fa-f:.]{2,45}$/;
const bareHost = (v) => v.trim().replace(/^\[(.*)\]$/, '$1');
function validHost(raw) { const v = bareHost(raw); return HOST_RE.test(v) || v.includes(':') && IPV6_RE.test(v); }
function isLocalHost(raw) {
  const v = bareHost(raw).toLowerCase().replace(/\.$/, '');
  if (v === 'localhost' || v.endsWith('.local') || v === '::1') return true;
  const m = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/.exec(v);
  if (m) {
    const a = Number(m[1]), b = Number(m[2]);
    return a === 127 || a === 10 || a === 192 && b === 168 || a === 172 && b >= 16 && b <= 31;
  }
  return v.includes(':') && /^f[cd][0-9a-f]{0,2}:/.test(v);    // ULA fc00::/7
}
/* A value that looks like one of our secrets: never kept by "Remove from settings". */
const SECRETISH = /:\/\/|hooks\.slack\.com|discord(?:app)?\.com\/api\/webhooks/i;

// ---------------------------------------------------------------- config.json, checked
/* The page's view of config.json: every key the contract defines, each checked, with the
 * contract's defaults for anything missing or wrong. Forms fill from this; saves change only the
 * keys they own (saveConfig re-reads the stored config first). */
let cfg = null, cfgState = 'loading', cfgErr = '', cfgAt = 0;
const cfgListeners = [];
const strIn = (v, max, d = '') => (typeof v === 'string' && v.length <= max ? v : d);
function normConfig(c) {
  const ev = sub('events', c), rl = sub('relay', c), mq = sub('mqtt', c);
  const seen = new Set();
  return {
    event_target: typeof c.event_target === 'string' && NAME_RE.test(c.event_target) ? c.event_target : null,
    events: { new_node: ev.new_node === true, silence: ev.silence === true, collision: ev.collision === true },
    silence_hours: intIn(c.silence_hours, 1, 168, 6),
    watchlist: arr(c.watchlist).filter((k) => typeof k === 'string' && HEX64.test(k) && !seen.has(k) && seen.add(k)).slice(0, LIMITS.watchlist),
    relay: {
      channels: arr(rl.channels).filter((x) => isObj(x) && typeof x.channel === 'string' && CHANNEL_RE.test(x.channel) && typeof x.target === 'string' && NAME_RE.test(x.target))
        .map((x) => ({ channel: x.channel, target: x.target })).slice(0, LIMITS.channels),
      nobridge_marker: strIn(rl.nobridge_marker, 32, '#nobridge'),
      blocked_senders: arr(rl.blocked_senders).filter((s) => typeof s === 'string' && s.length && s.length <= LIMITS.sender).slice(0, LIMITS.blocked),
      relay_links: rl.relay_links === true,
    },
    mqtt: {
      enabled: mq.enabled === true, host: typeof mq.host === 'string' && (mq.host === '' || validHost(mq.host)) ? mq.host : '',
      port: intIn(mq.port, 1, 65535, 8883), tls: mq.tls !== false, username: strIn(mq.username, 200),
      ca_file: strIn(mq.ca_file, 1024), base_topic: strIn(mq.base_topic, 100, 'meshbridge'),
      discovery_prefix: strIn(mq.discovery_prefix, 100, 'homeassistant'), sensors_every_s: intIn(mq.sensors_every_s, 1, 86400, 60),
    },
  };
}
async function loadConfig() {
  cfgAt = Date.now();
  try { cfg = normConfig(await fetchConfig(false)); cfgState = 'ok'; cfgErr = ''; }
  catch (e) { cfgState = cfg ? 'ok' : 'error'; cfgErr = e.message; }
  cfgAt = Date.now();
  for (const f of cfgListeners) f();
  render();
}
/* Save through the queue, then re-read so every tab shows what is actually stored. */
async function saveAndReload(edit) {
  await saveConfig(edit);
  await loadConfig();
}

// ---------------------------------------------------------------- runtime.json, checked
const CONN_STATES = ['disconnected', 'connected', 'rejected', 'unreachable'];
function conn() {
  const c = sub('connection');
  return { state: CONN_STATES.includes(c.state) ? c.state : 'disconnected', token_id: isId(c.token_id) ? c.token_id : null,
    error: str(c.error, 200), last_poll: numOr(c.last_poll), next_poll: numOr(c.next_poll),
    token_in_config: c.token_in_config === true, secret_in_config: c.secret_in_config === true };
}
const pair = (o) => ({ sent: int0(isObj(o) ? o.sent : 0), dropped: int0(isObj(o) ? o.dropped : 0) });
function webhooks() {
  return arr(rt && rt.webhooks).filter((w) => isObj(w) && typeof w.name === 'string' && NAME_RE.test(w.name)).slice(0, 100).map((w) => ({
    name: w.name, host: str(w.host, 253), format: FORMATS[w.format] ? w.format : null, last4: str(w.last4, 4),
    relay: pair(w.relay), event: pair(w.event),
    last_ok: numOr(w.last_ok), last_error: str(w.last_error, 300), last_error_at: numOr(w.last_error_at),
  }));
}
function relayRt() {
  const r = sub('relay');
  const channels = {};
  for (const c of arr(r.channels).slice(0, 100)) {
    if (!isObj(c) || typeof c.channel !== 'string' || !CHANNEL_RE.test(c.channel)) continue;
    channels[c.channel] = { relayed: int0(c.relayed), optout: int0(c.skipped_optout), blocked: int0(c.skipped_blocked), rate: int0(c.skipped_rate), last_at: numOr(c.last_at) };
  }
  return { channels, gap: r.gap === true };
}
function eventsRt() {
  const e = sub('events');
  return { pending_new: int0(e.pending_new), last_batch_at: numOr(e.last_batch_at), collisions_known: int0(e.collisions_known),
    silent: arr(e.silent).filter((s) => isObj(s) && typeof s.pubkey === 'string' && HEX64.test(s.pubkey)).slice(0, LIMITS.watchlist)
      .map((s) => ({ pubkey: s.pubkey, name: str(s.name, 32), last_seen: numOr(s.last_seen) })) };
}
const MQTT_STATES = ['off', 'connecting', 'connected', 'error'];
function mqttRt() {
  const m = sub('mqtt');
  return { state: MQTT_STATES.includes(m.state) ? m.state : 'off', error: str(m.error, 300), last_publish: numOr(m.last_publish) };
}

// ---------------------------------------------------------------- formatting
const fmtN = (n) => (typeof n === 'number' && isFinite(n) ? n.toLocaleString() : '—');
const tsMs = (v) => (typeof v === 'number' && isFinite(v) && v > 0 ? (v > 1e12 ? v : v * 1000) : null);
const DT = new Intl.DateTimeFormat(undefined, { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' });
const DTY = new Intl.DateTimeFormat(undefined, { day: 'numeric', month: 'short', year: 'numeric' });
function when(v) {
  const t = tsMs(v);
  if (t === null) return '';
  return new Date(t).getFullYear() === new Date(repeaterNow()).getFullYear() ? DT.format(t) : DTY.format(t);
}
function span(s) {
  if (s < 3600) return Math.max(1, Math.floor(s / 60)) + ' min';
  if (s < 86400) return Math.floor(s / 3600) + ' h';
  return Math.floor(s / 86400) + ' d';
}
function ago(v) {
  const t = tsMs(v);
  if (t === null) return '';
  const s = (repeaterNow() - t) / 1000;
  if (s < -60) return 'in ' + span(-s);
  if (s < 60) return 'just now';
  return span(s) + ' ago';
}
const plural = (n, one, many) => fmtN(n) + ' ' + (n === 1 ? one : many);
const shortKey = (k) => k.slice(0, 8) + '…' + k.slice(-4);

// ---------------------------------------------------------------- small view helpers
const panel = (id, title, lead, ...kids) => h('section', { class: 'panel', 'aria-labelledby': 'h-' + id },
  h('h2', { class: 'display panel-title', id: 'h-' + id, text: title }), lead && h('p', { class: 'panel-lead', text: lead }), kids);
const facts = (rows) => h('dl', { class: 'facts' }, rows.filter(Boolean).map(([k, v]) => [h('dt', { text: k }), h('dd', null, v)]));
const note = (cls, title, msg, extra) => h('div', { class: 'note ' + cls, role: cls === 'bad' ? 'alert' : null },
  title && h('strong', { text: title }), msg && h('p', { class: 'small', text: msg }), extra);
const sr = (text) => h('span', { class: 'sr', text });
const rebuild = (el, ...kids) => el.replaceChildren(...kids.flat(3).filter(Boolean));
function focusFk(root, fk) { const b = [...root.querySelectorAll('[data-fk]')].find((x) => x.getAttribute('data-fk') === fk); if (b) b.focus(); }
/* Rebuild a container but keep keyboard focus on "the same" control, found by data-fk. */
function rebuildKeep(el, ...kids) {
  const a = document.activeElement, fk = a && el.contains(a) && a.getAttribute('data-fk');
  rebuild(el, ...kids);
  if (fk) focusFk(el, fk);
}
/* Redraw only when what a section shows has changed. */
const memo = {};
function changed(key, deps) { const s = JSON.stringify(deps); if (memo[key] === s) return false; memo[key] = s; return true; }
const minute = () => Math.floor(Date.now() / 60000);
const empty = (title, msg, action) => h('div', { class: 'empty' }, h('p', { class: 'empty-title', text: title }), msg && h('p', { class: 'small muted', text: msg }), action);
const goTab = (id, label) => h('button', { type: 'button', class: 'primary', text: label, on: { click: () => setTab(id, true) } });
const badge = (cls, text) => h('span', { class: 'badge ' + cls, text });
const btn = (fk, label, cls, onClick, disabled) => h('button', { type: 'button', class: cls || null, 'data-fk': fk, text: label, disabled: !!disabled, on: { click: onClick } });
const resultLine = (msg) => h('p', { class: 'result ' + (msg ? msg.level : ''), role: 'status', tabindex: -1, text: msg ? msg.text : '' });
const setResult = (el, level, text) => { el.className = 'result ' + (text ? level : ''); el.textContent = text || ''; };

/* A labelled field: the label, the control, an error line and a hint, wired with aria-describedby. */
function field(id, label, input, hint, cls) {
  const err = h('p', { class: 'err', id: id + '-err' });
  input.id = id;
  input.setAttribute('aria-describedby', [hint ? id + '-hint' : '', id + '-err'].filter(Boolean).join(' '));
  const wrap = h('div', { class: 'field' + (cls ? ' ' + cls : '') }, h('label', { for: id, text: label }), input, err, hint && h('p', { class: 'hint', id: id + '-hint', text: hint }));
  // An edit clears the field's error at once. Clearing it later, on blur, would move the Save
  // button out from under the click that caused the blur, and the click would be lost.
  const clear = () => { if (input.getAttribute('aria-invalid')) { err.textContent = ''; input.removeAttribute('aria-invalid'); } };
  input.addEventListener('input', clear);
  input.addEventListener('change', clear);
  return { wrap, err, input };
}
function checkField(id, label, input, hint) {
  input.id = id;
  if (hint) input.setAttribute('aria-describedby', id + '-hint');
  return h('div', { class: 'check' }, input, h('div', null, h('label', { for: id, text: label }), hint && h('p', { class: 'hint', id: id + '-hint', text: hint })));
}
function fieldError(f, msg) {
  f.err.textContent = msg;
  if (msg) f.input.setAttribute('aria-invalid', 'true'); else f.input.removeAttribute('aria-invalid');
  return !msg;
}
/* Fill a <select> with the configured webhooks (names come from runtime.json, checked). A target
 * that config names but the service doesn't know is kept, marked missing. */
function webhookOptions(sel, current, noneLabel) {
  const list = webhooks(), opts = [];
  if (noneLabel) opts.push(h('option', { value: '', text: noneLabel }));
  for (const w of list) opts.push(h('option', { value: w.name, text: w.name + ' (' + (FORMATS[w.format] || 'unknown format') + ')' }));
  if (current && !list.some((w) => w.name === current)) opts.push(h('option', { value: current, text: current + ' (missing)' }));
  sel.replaceChildren(...opts);
  sel.value = current || '';
}

// ---------------------------------------------------------------- mailbox round trips
const resultFor = (id) => (rt && isObj(rt.mailbox) && isObj(rt.mailbox.results) && isObj(rt.mailbox.results[id]) ? rt.mailbox.results[id] : null);
async function waitResult(id, ms) {
  const until = Date.now() + ms;
  for (;;) {
    const r = resultFor(id);
    if (r || Date.now() > until) return r;
    await sleep(FAST_MS);
    await refreshRuntime();
  }
}
const noAnswer = (ms) => "Mesh Bridge didn't answer within " + ms / 1000 + ' seconds. Check that the service is running, then try again.';
/* Send a command and wait for its answer; resolves with the result object or throws a sentence. */
async function runCmd(action, args, ms = CMD_WAIT_MS) {
  const id = await sendCmd(action, args);
  const r = await waitResult(id, ms);
  if (!r) throw new Error(noAnswer(ms));
  if (r.ok !== true) throw new Error(str(r.error, 200) || 'The service refused the request.');
  return isObj(r.result) ? r.result : {};
}
/* The same for a command that carries a secret (R2a): whatever happens, the command is taken back
 * out of config.json as soon as the answer arrives or the wait ends. `args` should be the caller's
 * only reference to the secret; its values are emptied here once sent. Resolves with
 * {ok, result, error, cleanErr}; never throws. */
let secretFlows = 0, secretEndedAt = 0;
const secretQuiet = () => secretFlows > 0 || Date.now() - secretEndedAt < 10000;
async function runSecretCmd(action, args, ms = CMD_WAIT_MS) {
  secretFlows++;
  const track = { id: null };
  let r = null, error = '', cleanErr = '';
  try {
    const id = await sendCmd(action, args, track);
    for (const k of Object.keys(args)) args[k] = null;
    r = await waitResult(id, ms);
  } catch (e) { error = e.message; }
  for (const k of Object.keys(args)) args[k] = null;
  if (track.id) {
    try { await clearCmd(track.id); } catch (e) { cleanErr = e.message; }
    if (!r) { await refreshRuntime(); r = resultFor(track.id); }
  }
  secretFlows--; secretEndedAt = Date.now();
  const ok = !!(r && r.ok === true);
  if (!ok && (!error || r)) error = r ? str(r.error, 200) || 'The service refused it.' : noAnswer(ms);
  if (cleanErr) cleanErr = 'Couldn’t re-save the settings without it (' + cleanErr + '). Reload this page; if a warning about a secret in the settings appears, use its Remove button.';
  return { ok, result: ok && isObj(r.result) ? r.result : {}, error: ok ? '' : error, cleanErr };
}

// ---------------------------------------------------------------- tabs
const TABS = [['connection', 'Connection'], ['webhooks', 'Webhooks'], ['relay', 'Channel relay'], ['events', 'Events'], ['mqtt', 'Home Assistant'], ['about', 'About']];
let tab = 'connection';
const tabBtns = {}, tabPanels = {};
function buildTabs() {
  const list = h('div', { class: 'tabs', role: 'tablist', 'aria-label': 'Mesh Bridge settings' });
  for (const [id, label] of TABS) {
    tabBtns[id] = h('button', { type: 'button', role: 'tab', id: 'tab-' + id, 'aria-controls': 'panel-' + id, class: 'tab', text: label,
      on: { click: () => setTab(id, false), keydown: tabKey } });
    tabPanels[id] = h('div', { role: 'tabpanel', id: 'panel-' + id, 'aria-labelledby': 'tab-' + id, class: 'tabpanel', tabindex: -1, hidden: true });
    list.append(tabBtns[id]);
  }
  return list;
}
function tabKey(e) {
  const ids = TABS.map((t) => t[0]), i = ids.indexOf(tab);
  const j = { ArrowRight: i + 1, ArrowLeft: i - 1, Home: 0, End: ids.length - 1 }[e.key];
  if (j === undefined) return;
  e.preventDefault();
  setTab(ids[(j + ids.length) % ids.length], false);
  tabBtns[tab].focus();
}
function setTab(id, focusPanel) {
  if (!tabBtns[id]) return;
  tab = id;
  for (const [t] of TABS) {
    const on = t === id;
    tabBtns[t].setAttribute('aria-selected', String(on));
    tabBtns[t].tabIndex = on ? 0 : -1;
    tabPanels[t].hidden = !on;
  }
  // On a phone the tab strip scrolls sideways: keep the chosen tab in view.
  const strip = tabBtns[id].parentElement, b = tabBtns[id];
  if (strip && (b.offsetLeft < strip.scrollLeft || b.offsetLeft + b.offsetWidth > strip.scrollLeft + strip.clientWidth)) strip.scrollLeft = b.offsetLeft - 16;
  try { history.replaceState(null, '', '#' + id); } catch (_) { /* sandboxed */ }
  render();
  if (focusPanel) (id === 'connection' && els.connPrimary && els.connPrimary.isConnected ? els.connPrimary : tabPanels[id]).focus();
}

// ---------------------------------------------------------------- header pill and banners
function pillState() {
  const s = serviceStatus();
  if (s.level !== 'ok') return s;
  return { connected: { level: 'ok', pill: 'Connected' }, rejected: { level: 'bad', pill: 'Token rejected' },
    unreachable: { level: 'warn', pill: 'openHop unreachable' }, disconnected: { level: '', pill: 'Not connected' } }[conn().state];
}
function drawBanners() {
  const s = serviceStatus(), c = conn(), quiet = secretQuiet() || !!flow || Date.now() - flowEndedAt < 10000, gap = relayRt().gap;
  if (!changed('banners', [s, c, tab, quiet, tidying, tidyMsg, gap, cfgState, cfgErr])) return;
  const out = [];
  if (s.level === 'bad' || s.level === 'load' && s.title) out.push(note(s.level === 'bad' ? 'bad' : '', s.title, s.msg, s.detail && h('p', { class: 'small muted', text: s.detail })));
  if (cfgState === 'error') out.push(note('bad', 'Couldn’t load Mesh Bridge’s settings', cfgErr, h('div', { class: 'actions' }, btn('cfgretry', 'Try again', null, loadConfig))));
  // While our own hand-over runs, a secret is briefly in config.json by design (R2a).
  if ((c.token_in_config || c.secret_in_config) && !quiet) {
    const both = c.token_in_config && c.secret_in_config, it = both ? 'them' : 'it';
    out.push(note('bad', 'Mesh Bridge’s settings contain ' + [c.token_in_config && 'an openHop API token', c.secret_in_config && 'a webhook URL or password'].filter(Boolean).join(' and '),
      'Anyone who can open openHop’s plugin settings can read ' + it + '. Remove ' + it + ' from the settings, then replace what was exposed: '
        + [c.token_in_config && 'use Reconnect on the Connection tab', c.secret_in_config && 'create a new webhook URL in Discord or Slack and add it again under the same name, or change the MQTT password'].filter(Boolean).join('; ') + '.',
      [h('div', { class: 'actions' }, h('button', { type: 'button', class: 'primary', 'data-fk': 'tidy', text: tidying ? 'Removing…' : 'Remove from settings', disabled: tidying, on: { click: tidyConfig } })),
        tidyMsg && h('p', { class: 'small', role: 'status', text: tidyMsg })]));
  }
  if (gap && s.level === 'ok') out.push(note('warn', 'Some channel messages may have been missed', 'More group messages arrived between two polls than Mesh Bridge reads at once, so it skipped ahead. Nothing is relayed twice. This clears once traffic calms down.'));
  if (s.level === 'ok' && tab !== 'connection') {
    if (c.state === 'disconnected') out.push(note('info', 'Mesh Bridge isn’t connected to openHop', 'It needs an openHop API token to read what your repeater hears. Nothing is relayed until it’s connected.', h('div', { class: 'actions' }, goTab('connection', 'Go to Connection'))));
    else if (c.state === 'rejected') out.push(note('bad', 'openHop rejected Mesh Bridge’s token', 'The token was probably revoked in openHop. Nothing is relayed until you reconnect.', h('div', { class: 'actions' }, goTab('connection', 'Go to Connection'))));
    else if (c.state === 'unreachable') out.push(note('warn', 'Mesh Bridge can’t reach openHop', (c.error ? c.error + '. ' : '') + 'It keeps trying on every poll.'));
  }
  rebuildKeep(els.banners, out);
}
/* The banner's fix: rebuild the config from the keys the contract defines, each checked, so
 * anything else (a pasted URL, a "password" key, a token) is dropped, and drop any secret-carrying
 * command. Free-text fields that look like a webhook URL are emptied. */
let tidying = false, tidyMsg = '';
const R5_URL = /^http:\/\/(?:127\.0\.0\.1|localhost|\[::1\]):\d{1,5}$/;
async function tidyConfig() {
  if (tidying) return;
  tidying = true; tidyMsg = ''; drawBanners();
  try {
    await saveConfig((c) => {
      const n = normConfig(c), cmd = c._cmd;
      const clean = (v) => (SECRETISH.test(v) ? '' : v);
      n.mqtt.username = clean(n.mqtt.username); n.mqtt.ca_file = clean(n.mqtt.ca_file);
      n.mqtt.base_topic = clean(n.mqtt.base_topic) || 'meshbridge'; n.mqtt.discovery_prefix = clean(n.mqtt.discovery_prefix) || 'homeassistant';
      n.relay.nobridge_marker = clean(n.relay.nobridge_marker) || '#nobridge';
      n.relay.blocked_senders = n.relay.blocked_senders.filter((x) => !SECRETISH.test(x));
      const keep = { schema_version: intIn(c.schema_version, 1, 1000, 1) };
      if (typeof c.openhop_url === 'string' && R5_URL.test(c.openhop_url)) keep.openhop_url = c.openhop_url;
      if (Number.isInteger(c.poll_seconds)) keep.poll_seconds = intIn(c.poll_seconds, 10, 120, 15);
      for (const k of Object.keys(c)) delete c[k];
      Object.assign(c, keep, n);
      if (isObj(cmd) && !isSecretCmd(cmd) && hasOpenCmd(cmd)) c._cmd = cmd;
    });
    tidyMsg = 'Removed. This warning clears once Mesh Bridge re-reads its settings (a few seconds). If it stays, open Mesh Bridge’s settings on openHop’s Plugins page and remove the value by hand.';
    loadConfig();
  } catch (e) { tidyMsg = 'Not removed: ' + e.message; }
  tidying = false; drawBanners();
}
/* A secret-carrying command left behind by a tab that closed mid-hand-over: take it out (R2a). */
let staleChecked = false;
async function clearStaleSecretCmd() {
  if (staleChecked || rtState !== 'ok') return;
  staleChecked = true;
  try {
    const c = await fetchConfig(true);
    if (isSecretCmd(c._cmd) && !hasOpenCmd(c._cmd)) await clearCmd(c._cmd.id);
  } catch (_) { staleChecked = false; }
}

// ---------------------------------------------------------------- Connection tab (R2a, R11)
let flow = null, flowMsg = null, flowEndedAt = 0, confirming = null;
const ownIds = new Map();               // token id -> ms: tokens this page just created; not offered as leftovers yet
let tokens = null, tokensState = 'idle', tokensErr = '', tokensAt = 0;
const revoking = new Set();

function setFlow(level, text) { flowMsg = text ? { level, text } : null; drawConnection(); drawBanners(); }
async function loadTokens() {
  tokensState = 'loading'; tokensAt = Date.now();
  try { tokens = await listTokens(); tokensState = 'ok'; tokensErr = ''; }
  catch (e) { tokensState = 'error'; tokensErr = e.message; }
  tokensAt = Date.now();
  drawConnection();
}
const currentToken = () => (tokens && conn().token_id ? tokens.find((t) => t.id === conn().token_id) || null : null);
function orphans() {
  if (!tokens || flow) return [];
  const cur = conn().token_id, now = Date.now();
  return tokens.filter((t) => t.name.startsWith(TOKEN_PREFIX) && t.id !== cur && !(ownIds.has(t.id) && now - ownIds.get(t.id) < 60000));
}

/* Connect, or Reconnect when a token is already in use: create a token in openHop, hand it to
 * the service in one _cmd, take it straight back out of config.json, and revoke whichever token
 * lost. The token string lives only in local variables here; it is never shown, stored or logged. */
async function connectFlow() {
  if (flow || !running()) return;
  const c = conn(), oldId = c.state !== 'disconnected' ? c.token_id : null;
  flow = oldId ? 'reconnect' : 'connect'; confirming = null;
  setFlow('load', 'Creating an API token in openHop…');
  let tokenId = null, res = null, err = '';
  try {
    let created = await createToken();
    tokenId = created.token_id; ownIds.set(tokenId, Date.now());
    setFlow('load', 'Handing the token to Mesh Bridge, which checks it with openHop…');
    const args = { token: created.token, token_id: tokenId };
    created = null;
    res = await runSecretCmd('connect', args, CONNECT_WAIT_MS);
  } catch (e) { err = e.message; }
  const ok = !!(res && res.ok && res.result.connected === true);
  const msgs = [];
  if (ok) {
    msgs.push(oldId ? 'Reconnected with a new token.' : 'Connected. openHop accepted the token and Mesh Bridge has stored it.');
    if (oldId && oldId !== tokenId) {
      try { await revokeToken(oldId); msgs.push('The old token is revoked.'); }
      catch (e) { msgs.push('The old token couldn’t be revoked (' + e.message + '); it’s listed under Leftover tokens.'); }
    }
  } else {
    msgs.push((oldId ? 'Not reconnected: ' : 'Not connected: ') + (err || res && res.error || 'Mesh Bridge refused the token.'));
    if (tokenId) {
      ownIds.delete(tokenId);
      try { await revokeToken(tokenId); msgs.push('The new token was revoked again.'); }
      catch (e) { msgs.push('The new token couldn’t be revoked (' + e.message + '); revoke it under Leftover tokens.'); }
    }
    if (oldId) msgs.push('Mesh Bridge keeps its previous token.');
  }
  if (res && res.cleanErr) msgs.push(res.cleanErr);
  flow = null; flowEndedAt = Date.now();
  await refreshRuntime();
  setFlow(ok && !(res && res.cleanErr) ? 'ok' : ok ? 'warn' : 'bad', msgs.join(' '));
  loadTokens();
  render();
}
/* Disconnect: revoke in openHop FIRST (if that fails, stay connected: forgetting a still-valid
 * token would strand it), then tell the service to delete its copy. */
async function disconnectFlow() {
  if (flow) return;
  confirming = null; flow = 'disconnect';
  const id = conn().token_id;
  setFlow('load', 'Revoking the token in openHop…');
  try { if (id) await revokeToken(id); }
  catch (e) { flow = null; setFlow('bad', 'Couldn’t revoke the token in openHop (' + e.message + '), so Mesh Bridge is still connected. Try again.'); return; }
  setFlow('load', 'Telling Mesh Bridge to delete its copy…');
  let level = 'ok', text = 'Disconnected. The token is revoked in openHop and deleted from Mesh Bridge. Relaying and events have stopped; webhooks and settings are kept.';
  try { await runCmd('disconnect', {}); }
  catch (e) { level = 'warn'; text = 'The token is revoked in openHop, so it no longer works, but Mesh Bridge didn’t confirm deleting its copy: ' + e.message; }
  flow = null; flowEndedAt = Date.now();
  await refreshRuntime();
  setFlow(level, text);
  loadTokens(); render();
}
async function refreshNow() {
  if (flow) return;
  flow = 'refresh'; setFlow('load', 'Asking Mesh Bridge to poll openHop now…');
  let level = 'ok', text = 'Polled openHop just now.';
  try { await runCmd('refresh', {}); } catch (e) { level = 'bad'; text = 'Didn’t poll: ' + e.message; }
  flow = null; setFlow(level, text); render();
}
async function revokeOrphans(ids) {
  confirming = null;
  for (const id of ids) revoking.add(id);
  drawConnection();
  const failed = [];
  for (const id of ids) { try { await revokeToken(id); } catch (e) { failed.push(e.message); } revoking.delete(id); }
  setFlow(failed.length ? 'bad' : 'ok', failed.length ? 'Couldn’t revoke ' + plural(failed.length, 'token', 'tokens') + ': ' + failed[0]
    : 'Revoked ' + plural(ids.length, 'leftover token', 'leftover tokens') + '.');
  await loadTokens();
  if (els.orphansPanel.hidden) els.conn.querySelector('[role="status"]').focus();
}

const ask = (key, root) => { confirming = key; drawConnection(); focusFk(root, 'no'); };
const cancelAsk = () => { confirming = null; drawConnection(); };
function confirmRow(question, yesLabel, onYes, onNo) {
  return h('div', { class: 'confirm', role: 'group', 'aria-label': 'Confirm' }, h('p', { class: 'small', text: question }),
    h('div', { class: 'actions' }, btn('yes', yesLabel, 'danger', onYes), btn('no', 'Cancel', null, onNo || cancelAsk)));
}
function drawConnection() {
  if (!els.conn) return;
  const c = conn(), s = serviceStatus(), cur = currentToken(), orph = orphans();
  if (!changed('conn', [c, s.level, flow, flowMsg, confirming, tokens, tokensState === 'error' && tokensErr, [...revoking], minute(), orph.map((t) => t.id)])) return;
  const busy = !!flow, live = s.level === 'ok', out = [];
  els.connPrimary = null;
  const primary = (b) => { els.connPrimary = b; return b; };
  const notLive = !live && h('p', { class: 'hint', text: 'Connecting and refreshing need the Mesh Bridge service, and it isn’t running right now.' });

  if (c.state === 'disconnected') {
    out.push(h('p', { class: 'measure', text: 'Mesh Bridge reads what your repeater hears through openHop’s API, which needs an API token. Connecting creates a token named “' + TOKEN_PREFIX + ' ' + localDay() + '” and hands it straight to the Mesh Bridge service, which keeps it in a private file. This page never shows it.' }),
      note('warn', 'openHop tokens can’t be limited', 'This token has full administrator access to openHop, just like your own sign-in. Mesh Bridge uses it only to read adverts, stats and group-channel packets.'),
      h('div', { class: 'actions gap-top' }, primary(btn('connect', flow === 'connect' ? 'Connecting…' : 'Connect to openHop', 'primary', connectFlow, busy || !live))), notLive);
  } else {
    if (c.state === 'rejected') out.push(note('bad', 'openHop rejected the token', 'It was probably revoked in openHop. Reconnect to create a new token for Mesh Bridge.' + (c.error ? ' (' + c.error + ')' : '')));
    if (c.state === 'unreachable') out.push(note('warn', 'Mesh Bridge can’t reach openHop', (c.error ? c.error + '. ' : '') + 'It tries again on every poll. If this persists, check that openHop is running.'));
    const used = tokensState === 'error' && !tokens ? 'Couldn’t read openHop’s token list' : !tokens ? 'Loading…'
      : !cur ? 'Not in openHop’s token list: it may have been revoked. Reconnect to replace it.' : cur.last_used ? ago(cur.last_used) + ' (openHop updates this at most every 5 min)' : 'Never';
    out.push(h('div', { class: 'gap-top' }, facts([
      ['Status', badge(c.state === 'connected' ? 'ok' : c.state === 'rejected' ? 'bad' : 'warn', { connected: 'Connected', rejected: 'Token rejected', unreachable: 'openHop unreachable' }[c.state])],
      ['Last poll', c.last_poll ? ago(c.last_poll) + ' (' + when(c.last_poll) + ')' : 'Not yet'],
      c.state === 'connected' && c.next_poll && ['Next poll', ago(c.next_poll)],
      ['Token', cur ? cur.name : c.token_id ? 'id ' + c.token_id : 'unknown'],
      ['Token last used', h('span', { class: tokens && !cur ? 'warn-ink' : null, text: used })],
    ])));
    if (confirming === 'disconnect') {
      out.push(confirmRow('Disconnect Mesh Bridge? This revokes its token in openHop, and relaying and events stop. Webhooks and settings are kept.', 'Yes, disconnect', disconnectFlow));
    } else {
      const fix = c.state !== 'connected';    // rejected or unreachable: Reconnect leads
      const rec = btn('reconnect', flow === 'reconnect' ? 'Reconnecting…' : 'Reconnect', fix ? 'primary' : null, connectFlow, busy || !live);
      const ref = c.state !== 'rejected' ? btn('refresh', flow === 'refresh' ? 'Polling…' : 'Refresh now', fix ? null : 'primary', refreshNow, busy || !live) : null;
      const dis = btn('disconnect', flow === 'disconnect' ? 'Disconnecting…' : 'Disconnect', 'danger-ghost', () => ask('disconnect', els.conn), busy);
      out.push(h('div', { class: 'actions gap-top' }, fix ? [primary(rec), ref] : [primary(ref), rec], dis),
        h('p', { class: 'hint', text: (ref ? 'Refresh now polls openHop straight away (at most every 30 seconds). ' : '') + 'Reconnect replaces the token with a new one and revokes the old one.' }), notLive);
    }
  }
  out.push(resultLine(flowMsg));
  out.push(note('info', null, 'Disconnect before uninstalling Mesh Bridge, or its token stays valid in openHop.'));
  rebuildKeep(els.conn, out);

  // Leftover tokens (R11): shown only when there are some, or the list couldn't be read.
  const left = [];
  if (tokensState === 'error') left.push(note('warn', 'Couldn’t list openHop’s API tokens', tokensErr + ' Leftover Mesh Bridge tokens can’t be checked.', h('div', { class: 'actions' }, btn('tokretry', 'Try again', null, loadTokens))));
  else if (orph.length) {
    left.push(h('p', { class: 'small measure', text: 'These tokens were made for Mesh Bridge but aren’t the one it uses now, perhaps from an earlier install or an interrupted connect. Each still has full access to openHop.' }),
      h('ul', { class: 'rows' }, orph.map((t) => h('li', null,
        h('div', { class: 'row-info' }, h('span', { class: 'strong', text: t.name }),
          h('span', { class: 'small muted', text: 'Created ' + (when(t.created_at) || 'unknown') + ' · last used ' + (t.last_used ? ago(t.last_used) : 'never') })),
        confirming === 'tok:' + t.id ? h('div', { class: 'actions' }, btn('yes', 'Revoke', 'danger', () => revokeOrphans([t.id])), btn('no', 'Cancel', null, cancelAsk))
          : btn('tok:' + t.id, revoking.has(t.id) ? 'Revoking…' : 'Revoke', 'danger-ghost', () => ask('tok:' + t.id, els.orphans), revoking.has(t.id) || busy)))),
      orph.length > 1 && (confirming === 'tok:all' ? confirmRow('Revoke all ' + orph.length + ' leftover Mesh Bridge tokens? Anything still using them stops working.', 'Revoke all', () => revokeOrphans(orph.map((t) => t.id)))
        : h('div', { class: 'actions gap-top' }, btn('tokall', 'Revoke all ' + orph.length, 'danger-ghost', () => ask('tok:all', els.orphans), busy))));
  }
  els.orphansPanel.hidden = !left.length;
  rebuildKeep(els.orphans, left);
}
function buildConnection() {
  els.conn = h('div');
  els.orphans = h('div');
  els.orphansPanel = panel('orph', 'Leftover tokens', null, els.orphans);
  els.orphansPanel.hidden = true;
  els.service = h('div');
  tabPanels.connection.append(
    panel('conn', 'openHop connection', null, els.conn),
    els.orphansPanel,
    panel('svc', 'Service', null, els.service));
}
function drawService() {
  const s = serviceStatus(), m = sub('manager');
  const problems = rt && Array.isArray(rt.problems) ? rt.problems.slice(0, 20).map((p) => str(p, 300)).filter(Boolean) : [];
  if (!changed('svc', [s, m, problems, rt && rt.version])) return;
  rebuild(els.service, facts([
    ['Service', s.pill],
    ['Plugin manager', m.reachable === false ? 'unreachable' : str(m.state, 40) || 'unknown'],
    ['Version', str(rt && rt.version, 20) || 'unknown'],
  ]), m.reachable === false && note('warn', 'Can’t reach openHop’s plugin manager', str(m.error, 300) || null),
  problems.length && note('warn', 'Problems reported by the service', null, h('ul', null, problems.map((p) => h('li', { text: p })))));
}

// ---------------------------------------------------------------- render and polling
const drawers = { connection: () => { drawConnection(); drawService(); if (tokensState !== 'loading' && Date.now() - tokensAt > 60000) loadTokens(); } };
function render() {
  if (!els.pill) return;
  const p = pillState();
  els.pill.textContent = p.pill; els.pill.className = 'pill ' + p.level;
  drawBanners();
  if (drawers[tab]) drawers[tab]();
}
async function refreshRuntime() {
  try {
    rt = await fetchRuntime(); rtState = Object.keys(rt).length ? 'ok' : 'empty'; rtError = '';
    if (rt.updated_at !== beatValue) { if (beatValue !== null) beatChanged = true; beatValue = rt.updated_at; beatSeenAt = Date.now(); }
  } catch (e) { rtState = 'error'; rtError = e.message; if (!rt) rt = {}; }
}
async function poll() {
  await refreshRuntime();
  clearStaleSecretCmd();
  if (Date.now() - cfgAt > CFG_RELOAD_MS && cfgState !== 'loading') loadConfig();
  render();   // each section redraws only when what it shows has changed
  setTimeout(poll, document.hidden ? 8000 : POLL_MS);
}

function boot() {
  els.pill = $('#pill');
  cmdCtx.now = repeaterNow;
  cmdCtx.isProcessed = (id) => !!(rt && isObj(rt.mailbox) && (isObj(rt.mailbox.results) && isObj(rt.mailbox.results[id]) || Array.isArray(rt.mailbox.processed) && rt.mailbox.processed.includes(id)));
  cmdCtx.refresh = refreshRuntime;
  const view = $('#view');
  els.banners = h('div', { class: 'banners' });
  view.append(buildTabs(), els.banners, ...TABS.map(([id]) => tabPanels[id]));
  buildConnection(); buildWebhooks(); buildRelay(); buildEvents(); buildMqtt();
  Object.assign(drawers, { webhooks: drawWebhooks, relay: drawRelay, events: drawEvents, mqtt: drawMqtt, about: () => renderAbout(tabPanels.about) });
  const fromHash = () => { const w = location.hash.slice(1); return TABS.some((t) => t[0] === w) ? w : null; };
  window.addEventListener('hashchange', () => { const w = fromHash(); if (w && w !== tab) setTab(w, false); });
  setTab(fromHash() || 'connection', false);
  loadTokens();   // R11: look for leftover tokens on every load
  loadConfig();
  poll();
}
