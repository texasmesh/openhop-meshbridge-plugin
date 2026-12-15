'use strict';
/* Mesh Bridge page, part 6: the Home Assistant (MQTT) tab, then boot(). TLS is on by default and
 * always verified; plain MQTT is allowed only to local addresses (B18). The broker password goes to
 * the service only inside one `_cmd set_mqtt_password`, taken straight back out of config.json
 * (R2a), and is never shown or echoed (B14). */

let mqDirty = false, mqSaving = false, mqTesting = false, mqTest = null, pwBusy = false, pwConfirm = false;

function fillMqttForm() {
  const m = cfg.mqtt;
  els.mqEnabled.checked = m.enabled; els.mqHost.value = m.host; els.mqPort.value = String(m.port); els.mqTls.checked = m.tls;
  els.mqUser.value = m.username; els.mqCa.value = m.ca_file; els.mqBase.value = m.base_topic; els.mqDisc.value = m.discovery_prefix;
  drawTlsNote();
}
const TOPIC_RE = /^[A-Za-z0-9_-]+(?:\/[A-Za-z0-9_-]+)*$/;
const topicMsg = (v, eg) => (v.length <= 100 && TOPIC_RE.test(v) ? '' : 'Use letters, digits, _ and -, with / between levels (no + or #), such as “' + eg + '”.');
function hostMsg() {
  const v = els.mqHost.value.trim();
  if (!v) return els.mqEnabled.checked ? 'Enter the broker’s host name or IP address.' : '';
  if (!validHost(v)) return 'Enter a host name or IP address only, without mqtt:// or a port.';
  if (!els.mqTls.checked && !isLocalHost(v)) return 'Without TLS only a local address is allowed. Turn TLS on, or use a local broker.';
  return '';
}
const portMsg = () => { const n = Number(els.mqPort.value); return els.mqPort.value.trim() !== '' && Number.isInteger(n) && n >= 1 && n <= 65535 ? '' : 'Enter a port from 1 to 65535 (usually 8883 with TLS, 1883 without).'; };
const caMsg = () => { const v = els.mqCa.value.trim(); return !v || v.startsWith('/') && v.length <= 1024 ? '' : 'Enter a full path starting with /, or leave it empty to use the system’s certificates.'; };
const userMsg = () => (els.mqUser.value.length <= 200 && !/[\u0000-\u001f\u007f]/.test(els.mqUser.value) ? '' : 'Use at most 200 characters, with no control characters.');
function drawTlsNote() {
  const off = !els.mqTls.checked;
  els.tlsOff.hidden = !off;
}
async function saveMqtt(ev) {
  ev.preventDefault();
  if (mqSaving) return;
  const checks = [[fHost, hostMsg()], [fPort, portMsg()], [fCa, caMsg()], [fUser, userMsg()],
    [fBase, topicMsg(els.mqBase.value.trim(), 'meshbridge')], [fDisc, topicMsg(els.mqDisc.value.trim(), 'homeassistant')]];
  let first = null;
  for (const [f, msg] of checks) if (!fieldError(f, msg) && !first) first = f.input;
  if (first) { first.focus(); return; }
  mqSaving = true; els.mqSave.disabled = true; els.mqSave.textContent = 'Saving…'; setResult(els.mqOut, '', '');
  const v = { enabled: els.mqEnabled.checked, host: els.mqHost.value.trim(), port: Number(els.mqPort.value), tls: els.mqTls.checked,
    username: els.mqUser.value, ca_file: els.mqCa.value.trim(), base_topic: els.mqBase.value.trim(), discovery_prefix: els.mqDisc.value.trim() };
  try {
    await saveConfig((c) => { c.mqtt = Object.assign({}, isObj(c.mqtt) ? c.mqtt : {}, v); });
    mqDirty = false; mqTest = null;
    setResult(els.mqOut, 'ok', v.enabled ? 'Saved. Mesh Bridge reconnects to the broker within a few seconds.' : 'Saved. MQTT is off.');
    await loadConfig();
  } catch (e) { setResult(els.mqOut, 'bad', 'Not saved: ' + e.message); }
  mqSaving = false; els.mqSave.disabled = false; els.mqSave.textContent = 'Save MQTT settings';
  drawMqtt(true);
}
async function testMqtt() {
  if (mqTesting) return;
  mqTesting = true; mqTest = { level: 'load', text: 'Connecting to the broker…' }; drawMqtt(true);
  try {
    const r = await runCmd('test_mqtt', {}, 30000);
    mqTest = r.connected === true ? { level: 'ok', text: 'Connected to the broker with the saved settings.' }
      : { level: 'bad', text: 'Couldn’t connect: ' + (str(r.error, 300) || 'no reason given') + '.' };
  } catch (e) { mqTest = { level: 'bad', text: 'Not tested: ' + e.message }; }
  mqTesting = false; drawMqtt(true);
}

// ---------------------------------------------------------------- password
async function setPassword(ev) {
  ev.preventDefault();
  if (pwBusy) return;
  const n = els.mqPw.value.length;
  if (!fieldError(fPw, n >= 1 && n <= 200 ? '' : n ? 'Use at most 200 characters.' : 'Enter the broker password.')) { els.mqPw.focus(); return; }
  pwBusy = true; drawPw(); setResult(els.pwOut, 'load', 'Handing the password to Mesh Bridge…');
  const args = { password: els.mqPw.value };
  const res = await runSecretCmd('set_mqtt_password', args);
  pwBusy = false;
  if (res.ok) {
    els.mqPw.value = '';
    setResult(els.pwOut, res.cleanErr ? 'warn' : 'ok', 'Password saved. It won’t be shown again.' + (res.cleanErr ? ' ' + res.cleanErr : ''));
  } else setResult(els.pwOut, 'bad', 'Not saved: ' + res.error + (res.cleanErr ? ' ' + res.cleanErr : ''));
  drawPw(); els.pwOut.focus();
}
async function clearPassword() {
  pwConfirm = false;
  if (pwBusy) return;
  pwBusy = true; drawPw(); setResult(els.pwOut, 'load', 'Clearing…');
  try { await runCmd('clear_mqtt_password', {}); setResult(els.pwOut, 'ok', 'Password cleared.'); }
  catch (e) { setResult(els.pwOut, 'bad', 'Not cleared: ' + e.message); }
  pwBusy = false; drawPw(); els.pwOut.focus();
}
function drawPw() {
  const live = running();
  els.pwSet.disabled = pwBusy || !live;
  els.pwSet.textContent = pwBusy ? 'Saving…' : 'Set password';
  rebuildKeep(els.pwActions, els.pwSet, !pwConfirm && btn('pwclear', 'Clear password', 'danger-ghost', () => { pwConfirm = true; drawPw(); focusFk(els.pwConfirm, 'no'); }, pwBusy || !live));
  rebuild(els.pwConfirm, pwConfirm && confirmRow('Clear the saved MQTT password? Mesh Bridge then signs in without one.', 'Clear password', clearPassword, () => { pwConfirm = false; drawPw(); focusFk(els.pwActions, 'pwclear'); }));
  els.pwPlain.hidden = !(cfg && !cfg.mqtt.tls);
  els.pwLive.textContent = live ? '' : 'Setting the password needs the Mesh Bridge service, and it isn’t running right now.';
}

function drawMqtt(force) {
  if (!els.mqState) return;
  const m = mqttRt(), live = running();
  if (!changed('mqtt', [m, cfg, mqTesting, mqTest, mqDirty, live, cfgState, minute()]) && !force) return;
  if (cfg && !mqDirty) fillMqttForm();
  els.mqSave.disabled = mqSaving || !cfg;
  const label = { off: 'Off', connecting: 'Connecting', connected: 'Connected', error: 'Error' }[m.state];
  const enabled = cfg && cfg.mqtt.enabled;
  rebuild(els.mqState, facts([
    ['Status', badge({ connected: 'ok', error: 'bad', connecting: 'warn', off: '' }[m.state], label)],
    cfg && ['Broker', enabled && cfg.mqtt.host ? cfg.mqtt.host + ':' + cfg.mqtt.port + (cfg.mqtt.tls ? ' (TLS)' : ' (no TLS)') : 'Not set up'],
    ['Last publish', m.last_publish ? ago(m.last_publish) + ' (' + when(m.last_publish) + ')' : 'Never'],
  ]), m.state === 'error' && note('bad', 'Mesh Bridge can’t publish to the broker', (m.error || 'No reason given') + '. Check the settings below, then use Test connection.'),
  h('div', { class: 'actions gap-top' }, btn('mqtest', mqTesting ? 'Testing…' : 'Test connection', null, testMqtt, mqTesting || !live || mqDirty || !enabled)),
  h('p', { class: 'hint', text: !live ? 'Testing needs the Mesh Bridge service, and it isn’t running right now.' : mqDirty ? 'Save your changes first: the test uses the saved settings.'
    : !enabled ? 'Turn MQTT on and save to test it.' : 'Connects once with the saved settings and reports what the broker says.' }),
  resultLine(mqTest));
  drawPw();
}

let fHost, fPort, fCa, fUser, fBase, fDisc, fPw;
function buildMqtt() {
  const mark = () => { mqDirty = true; drawMqtt(true); };
  els.mqState = h('div');
  els.mqEnabled = h('input', { type: 'checkbox', on: { change: mark } });
  els.mqHost = h('input', { type: 'text', autocomplete: 'off', spellcheck: 'false', autocapitalize: 'off', placeholder: 'homeassistant.local', on: { input: mark, blur: () => { if (els.mqHost.value) fieldError(fHost, hostMsg()); } } });
  els.mqPort = h('input', { type: 'number', min: 1, max: 65535, step: 1, inputmode: 'numeric', on: { input: mark } });
  els.mqTls = h('input', { type: 'checkbox', on: { change: () => {
    // Follow the usual ports unless the user picked their own.
    if (!els.mqTls.checked && els.mqPort.value === '8883') els.mqPort.value = '1883';
    else if (els.mqTls.checked && els.mqPort.value === '1883') els.mqPort.value = '8883';
    drawTlsNote(); if (els.mqHost.value) fieldError(fHost, hostMsg()); mark();
  } } });
  els.mqUser = h('input', { type: 'text', autocomplete: 'off', spellcheck: 'false', autocapitalize: 'off', on: { input: mark } });
  els.mqCa = h('input', { type: 'text', autocomplete: 'off', spellcheck: 'false', autocapitalize: 'off', placeholder: '/etc/ssl/certs/my-broker-ca.pem', on: { input: mark } });
  els.mqBase = h('input', { type: 'text', autocomplete: 'off', spellcheck: 'false', autocapitalize: 'off', on: { input: mark } });
  els.mqDisc = h('input', { type: 'text', autocomplete: 'off', spellcheck: 'false', autocapitalize: 'off', on: { input: mark } });
  fHost = field('f-mq-host', 'Broker host', els.mqHost, 'Host name or IP address of your MQTT broker, such as the Mosquitto add-on in Home Assistant.');
  fPort = field('f-mq-port', 'Port', els.mqPort, null, 'narrow');
  fCa = field('f-mq-ca', 'CA certificate file (optional)', els.mqCa, 'Only for a broker with its own certificate authority: the path of its CA file on the repeater. Empty uses the system’s certificates.');
  fUser = field('f-mq-user', 'Username (optional)', els.mqUser);
  fBase = field('f-mq-base', 'Base topic', els.mqBase, 'State topics go under this. Default “meshbridge”.');
  fDisc = field('f-mq-disc', 'Discovery prefix', els.mqDisc, 'Must match Home Assistant’s MQTT discovery prefix. Default “homeassistant”.');
  els.tlsOff = note('warn', 'TLS is off', 'Without TLS, Mesh Bridge connects only to a local address: localhost, 10.x, 172.16–31.x, 192.168.x, an fc00::/7 IPv6 address or a .local name. Anything else is refused and MQTT stays off.');
  els.tlsOff.hidden = true;
  els.mqSave = h('button', { type: 'submit', class: 'primary', text: 'Save MQTT settings' });
  els.mqOut = h('p', { class: 'result', role: 'status' });
  const form = h('form', { novalidate: true, on: { submit: saveMqtt } },
    checkField('f-mq-on', 'Publish to Home Assistant', els.mqEnabled, 'Sensors: packets received and forwarded, uptime, noise floor and neighbour count.'),
    h('div', { class: 'grid2 host-port' }, fHost.wrap, fPort.wrap),
    checkField('f-mq-tls', 'Use TLS', els.mqTls, 'Encrypts the connection and checks the broker’s certificate. Recommended.'),
    els.tlsOff, h('div', { class: 'gap-top' }, fCa.wrap), fUser.wrap,
    h('div', { class: 'grid2' }, fBase.wrap, fDisc.wrap),
    h('div', { class: 'actions' }, els.mqSave), els.mqOut);

  els.mqPw = h('input', { type: 'password', autocomplete: 'new-password', maxlength: 200, spellcheck: 'false' });
  fPw = field('f-mq-pw', 'New password', els.mqPw, 'Kept by the Mesh Bridge service in a private file. Saved passwords aren’t shown.');
  els.pwSet = h('button', { type: 'submit', class: 'primary', text: 'Set password' });
  els.pwActions = h('div', { class: 'actions gap-top' });
  els.pwConfirm = h('div');
  els.pwOut = h('p', { class: 'result', role: 'status', tabindex: -1 });
  els.pwPlain = note('warn', null, 'TLS is off, so the password crosses your network unencrypted.');
  els.pwLive = h('p', { class: 'hint' });
  const pwForm = h('form', { novalidate: true, autocomplete: 'off', on: { submit: setPassword } }, fPw.wrap, els.pwPlain,
    els.pwActions, els.pwConfirm, els.pwLive, els.pwOut);

  tabPanels.mqtt.append(
    panel('mqstate', 'Home Assistant', 'Publishes the repeater’s sensors to your MQTT broker with discovery, so they appear in Home Assistant on their own.', els.mqState),
    panel('mqset', 'Broker', 'Saved to Mesh Bridge’s settings; other settings are left alone.', form),
    panel('mqpw', 'Broker password', null, pwForm));
  cfgListeners.push(() => drawMqtt(true));
}

boot();
