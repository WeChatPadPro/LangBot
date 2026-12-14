import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  gwpadAccountChanged,
  gwpadSavedAccounts,
  gwpadDeviceLabel,
  gwpadPollDelay,
} from '../../src/app/home/bots/gwpad-login-policy.ts';

test('GWPad stops polling on rejected credentials or terminal QR results', () => {
  for (const state of [
    'credential',
    'protected',
    'conflict',
    'confirmation_timeout',
    'configuration',
    'expired',
    'failed',
    'invalid',
  ]) {
    assert.equal(gwpadPollDelay(state, false), null);
    assert.equal(gwpadPollDelay(state, true), null);
  }
});

test('GWPad keeps checking through WeChat verification and initialization', () => {
  for (const state of [
    'scanned',
    'slider',
    'slider_done',
    'face',
    'verify',
    'confirming',
  ]) {
    assert.equal(gwpadPollDelay(state, true), 2500);
  }
  assert.equal(gwpadPollDelay('initializing', false), 2500);
  assert.equal(gwpadPollDelay('online', false), 10000);
  assert.equal(gwpadPollDelay('offline', false), 10000);
});

test('GWPad invalidates a saved login only when connection settings change', () => {
  const stored = {
    mode: 'local',
    access_token: 'dummy',
    api_url: 'http://localhost/api',
  };
  for (const key of ['access_token', 'mode', 'api_url', 'websocket_url']) {
    assert.ok(gwpadAccountChanged(stored, { ...stored, [key]: 'changed' }));
  }
  assert.ok(
    !gwpadAccountChanged(stored, {
      ...stored,
      websocket_url: '',
      label: 'other',
    }),
  );
});

test('GWPad identifies the QR device while waiting and during verification', () => {
  for (const [mode, label] of [
    ['mac', 'Mac'],
    ['ipad', 'iPad'],
  ]) {
    assert.equal(
      gwpadDeviceLabel({ state: 'waiting', session: 's' }, mode),
      label + ' 登录二维码',
    );
    for (const state of ['scanned', 'face', 'slider', 'confirming']) {
      assert.equal(
        gwpadDeviceLabel({ state, session: 's' }, mode),
        '本次扫码设备 · ' + label,
      );
    }
  }
});

test('GWPad never treats the default selection as the logged-in device', () => {
  assert.equal(
    gwpadDeviceLabel({ state: 'online', login_device: 'mac' }, 'ipad'),
    '当前登录设备 · Mac',
  );
  assert.equal(
    gwpadDeviceLabel({ state: 'online', scan_device: 'mac' }, 'ipad'),
    '本次扫码设备 · Mac',
  );
  assert.equal(
    gwpadDeviceLabel({ state: 'online' }, 'ipad'),
    '当前登录设备未知',
  );
  assert.equal(gwpadDeviceLabel({ state: 'offline' }, 'mac'), '');
});

test('GWPad reuses only distinct accounts in the selected deployment and shows a masked label', () => {
  const local = {
    adapter: 'gwpad',
    name: 'Local',
    enable: true,
    adapter_config: {
      access_token: 'demo-local-1234',
      api_url: 'http://gwpad:18062/api',
      websocket_url: 'ws://gwpad:18089/ws/sync',
      admin_token: 'discard',
    },
  };
  const bots = [
    local,
    { ...local, name: 'duplicate' },
    { ...local, adapter: 'qwpad', adapter_config: { access_token: 'other' } },
    {
      ...local,
      adapter_config: { mode: 'cloud', access_token: 'demo-cloud-9876' },
    },
    { ...local, adapter_config: { mode: 'local', access_token: '*****' } },
    { name: 'hidden', adapter: 'gwpad' },
  ];
  const choices = gwpadSavedAccounts(bots, 'local');
  assert.equal(choices.length, 1);
  assert.equal(choices[0].label, 'Local · ••••1234 · 已启用');
  assert.equal(choices[0].config.access_token, 'demo-local-1234');
  assert.equal(choices[0].config.api_url, local.adapter_config.api_url);
  assert.equal(
    choices[0].config.websocket_url,
    local.adapter_config.websocket_url,
  );
  assert.ok(!('admin_token' in choices[0].config));
  assert.deepEqual(
    gwpadSavedAccounts(bots, 'cloud').map((item) => item.config.access_token),
    ['demo-cloud-9876'],
  );
});
