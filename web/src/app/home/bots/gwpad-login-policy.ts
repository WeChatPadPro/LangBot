export function gwpadAccountChanged(
  previous: Record<string, unknown>,
  next: Record<string, unknown>,
) {
  return ['access_token', 'mode', 'api_url', 'websocket_url'].some(
    (field) => (previous[field] ?? '') !== (next[field] ?? ''),
  );
}

// A new connection attempt must be explicit after a rejected credential,
// an account restriction or a terminal QR result. Never refresh a QR on a timer.
export function gwpadPollDelay(state: string, hasSession: boolean) {
  if (
    [
      'credential',
      'protected',
      'conflict',
      'confirmation_timeout',
      'configuration',
      'expired',
      'failed',
      'invalid',
    ].includes(state)
  )
    return null;
  if (hasSession || state === 'initializing' || state === 'sync_failed')
    return 2500;
  return 10000;
}

export type GWPadMode = 'ipad' | 'mac';

export function gwpadDeviceLabel(
  step: {
    state: string;
    session?: string;
    login_device?: GWPadMode;
    scan_device?: GWPadMode;
  },
  selected: GWPadMode,
) {
  const name = (mode: GWPadMode) => (mode === 'mac' ? 'Mac' : 'iPad');
  if (step.login_device) return '当前登录设备 · ' + name(step.login_device);
  if (step.scan_device) return '本次扫码设备 · ' + name(step.scan_device);
  if (step.state === 'online') return '当前登录设备未知';
  if (step.state === 'waiting') return name(selected) + ' 登录二维码';
  if (step.session) return '本次扫码设备 · ' + name(selected);
  return '';
}

export function gwpadSavedAccounts(
  bots: {
    adapter: string;
    name: string;
    enable?: boolean;
    adapter_config?: object;
  }[],
  mode: 'local' | 'cloud',
) {
  const choices = [];
  const seen = new Set<string>();
  for (const bot of bots) {
    const config = bot.adapter_config as Record<string, unknown> | undefined;
    if (bot.adapter !== 'gwpad' || !config || (config.mode ?? 'local') !== mode)
      continue;
    const token =
      typeof config.access_token === 'string' ? config.access_token.trim() : '';
    if (!token || token.includes('***') || seen.has(token)) continue;
    seen.add(token);
    choices.push({
      label:
        bot.name +
        ' · ••••' +
        (token.length > 4 ? token.slice(-4) : '') +
        (bot.enable ? ' · 已启用' : ''),
      config: {
        access_token: token,
        api_url: config.api_url,
        websocket_url: config.websocket_url,
      },
    });
  }
  return choices;
}
