'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

test('沙箱表单保存、校验、键盘和密钥操作', async () => {
  const ui = path.join(__dirname, '../src/ohmymeme_plugin_sync_ftp/ui');
  const html = fs.readFileSync(path.join(ui, 'index.html'), 'utf8');
  assert.match(html, /<button id="save" type="button">/);
  const element = (tagName, type = '') => ({ tagName, type, _value: '', get value() { return this._value; }, set value(v) { this._value = String(v); }, checked: false, disabled: false, dataset: {}, textContent: '', handlers: {}, addEventListener(n, f) { this.handlers[n] = f; } });
  const controls = [], secrets = [], els = { form: element('FORM'), fields: element('FIELDSET'), save: element('BUTTON'), test: element('BUTTON'), status: element('P') };
  for (const m of html.matchAll(/<(input|select)\b([^>]*data-setting="([^"]+)"[^>]*)>/g)) {
    const attrs = m[2], input = element(m[1].toUpperCase(), /\stype="([^"]+)"/.exec(attrs)?.[1] || (m[1] === 'input' ? 'text' : 'select-one'));
    input.dataset = { setting: m[3], type: /data-type="([^"]+)"/.exec(attrs)[1], default: /data-default=(?:'([^']*)'|"([^"]*)")/.exec(attrs)?.slice(1).find(x => x !== undefined) };
    controls.push(input);
    if (input.dataset.type === 'secret') { const op = element('SELECT', 'select-one'); op.dataset.secretOp = m[3]; secrets.push(op); els['secret-state-' + m[3]] = element('SPAN'); }
  }
  let valid = true, validations = 0;
  els.form.reportValidity = () => { validations++; return valid; };
  const messages = [], parent = { postMessage: m => messages.push(m) }, window = { addEventListener(n, f) { this[n] = f; } };
  const document = { getElementById: id => els[id], querySelectorAll: s => s === '[data-setting]' ? controls : secrets, querySelector: s => secrets.find(x => s === `[data-secret-op="${x.dataset.secretOp}"]`), documentElement: { style: {} } };
  vm.runInNewContext(fs.readFileSync(path.join(ui, 'settings.js'), 'utf8'), { document, window, parent, setTimeout: () => 1, clearTimeout() {} });
  const fire = (el, name, values = {}) => { const e = { target: el, prevented: false, preventDefault() { this.prevented = true; }, ...values }; el.handlers[name](e); return e; };
  const key = (target, extra = {}) => fire(els.form, 'keydown', { target, key: 'Enter', ...extra });
  const reply = async (type, result = {}) => { const last = messages.at(-1); window.message({ source: parent, data: { type, request_id: last.request_id, result } }); await new Promise(resolve => setImmediate(resolve)); };
  fire(els.save, 'click'); fire(els.test, 'click'); assert.equal(messages.length, 1); assert.equal(validations, 0);
  window.message({ source: parent, data: { type: 'init', sdk: 3, settings: {} } });
  valid = false; fire(els.save, 'click'); fire(els.test, 'click'); assert.equal(messages.length, 1); assert.equal(validations, 2); valid = true;
  const text = controls.find(x => x.tagName === 'INPUT' && x.type === 'text'), number = controls.find(x => x.type === 'number'), secret = controls.find(x => x.dataset.type === 'secret'), op = secrets[0];
  for (const target of [els.save, op, element('INPUT', 'checkbox')]) assert.equal(key(target).prevented, false);
  for (const extra of [{ isComposing: true }, { repeat: true }, { ctrlKey: true }, { altKey: true }, { shiftKey: true }, { metaKey: true }]) assert.equal(key(text, extra).prevented, false);
  const formEvent = fire(els.form, 'submit'); assert.equal(formEvent.prevented, true); assert.equal(messages.length, 1);
  fire(els.save, 'click'); assert.equal(messages.at(-1).name, 'save-settings'); assert.equal(messages.at(-1).arguments[secret.dataset.setting].operation, 'keep');
  fire(els.test, 'click'); key(text); assert.equal(messages.length, 2); await reply('result');
  for (const input of [text, number]) { assert.equal(key(input).prevented, true); assert.equal(messages.at(-1).name, 'save-settings'); await reply('result'); }
  op.value = 'set'; fire(op, 'change'); secret.value = 'fixture-secret'; assert.equal(key(secret).prevented, true); assert.deepEqual(JSON.parse(JSON.stringify(messages.at(-1).arguments[secret.dataset.setting])), { operation: 'set', value: 'fixture-secret' }); await reply('result');
  op.value = 'clear'; fire(op, 'change'); fire(els.test, 'click'); assert.deepEqual(JSON.parse(JSON.stringify(messages.at(-1).arguments[secret.dataset.setting])), { operation: 'clear' }); const before = messages.length; await reply('result'); assert.equal(messages.length, before + 1); assert.equal(messages.at(-1).name, 'test'); await reply('result', { ok: true });
  fire(els.test, 'click'); const failed = messages.length; await reply('error'); assert.equal(messages.length, failed);
});
