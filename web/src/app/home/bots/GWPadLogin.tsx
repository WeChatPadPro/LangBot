import { useEffect, useRef, useState } from 'react';
import {
  QrCode,
  Loader2,
  CircleCheck,
  Check,
  Monitor,
  Tablet,
} from 'lucide-react';
import { Button } from '@/components/ui/button';
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
  DialogDescription,
} from '@/components/ui/dialog';
import {
  gwpadPollDelay,
  gwpadDeviceLabel,
  type GWPadMode as Mode,
} from './gwpad-login-policy';
import { backendClient, useCurrentWorkspace } from '@/app/infra/http';

type Step = {
  state: string;
  sync_pending?: boolean;
  qr_device?: Mode;
  login_device?: Mode;
  scan_device?: Mode;
  image?: string;
  session?: string;
  url?: string;
};
const labels: Record<string, string> = {
  loading: '正在获取登录二维码…',
  waiting: '请用手机微信扫码，并在手机上确认登录。',
  scanned: '已扫码，请在手机微信中确认，保持此窗口开启。',
  confirming: '正在等待 GWPad 建立登录会话，最多等待 45 秒。请勿重复扫码。',
  confirmation_timeout:
    '未收到本次登录的有效会话。请核对已保存的账号令牌。换号时请先保存对应的令牌，再扫码。',
  conflict:
    '该令牌已绑定另一个微信号。请关闭窗口，换用本次扫码账号的令牌或未绑定的令牌，保存后再扫码。',
  face: '请保持手机等待页开启，由本人按微信提示完成人脸验证。',
  slider: '请完成微信滑块验证。验证后将自动继续检查登录状态。',
  slider_done: '滑块已通过，请在手机微信上点击确定。正在继续检查登录状态…',
  verify: '请按手机微信提示完成设备验证。完成后将自动继续检查。',
  initializing: '微信已确认，正在等待消息同步初始化，请勿重复扫码。',
  sync_failed: '微信已确认，但消息连接尚未就绪。正在继续检查在线状态。',
  credential: '账号令牌无效、已过期或不可用，请核对后重新保存。',
  protected: '账号受到保护，请先在微信和 GWPad 中核实。',
  offline: '微信当前离线，请重新扫码登录。',
  unbound: '还未绑定微信，请扫码登录。',
  sync_pending: '消息同步尚未就绪，正在检查微信登录状态。',
  uncertain: '最近一次心跳失败，暂时无法确认微信是否在线。正在重新检查。',
  online: '微信已在线。',
  expired: '本次扫码已过期或已取消，请重新获取二维码。',
  failed: '本次登录失败，请检查 GWPad 的网络和账号状态。',
  busy: '该账号正在处理另一项登录请求，请稍后重试。',
  unavailable: '暂时无法获取状态，正在重试。请检查 GWPad 服务和网络。',
  configuration:
    '请先保存账号令牌，确认 API 地址与受信网关一致。自定义地址也可在 GWPad 控制台登录。',
};

export default function GWPadLogin({
  id,
  enabled,
}: {
  id: string;
  enabled: boolean;
}) {
  const workspaceUuid = useCurrentWorkspace()?.workspace.uuid;
  const [open, setOpen] = useState(false);
  const [choice, setChoice] = useState<{ mode: Mode; refresh: boolean }>(() => {
    // Remember the selector only. A preference is never proof of a login.
    let mode: Mode = 'ipad';
    try {
      if (sessionStorage.getItem('gwpad.mode.' + id) === 'mac') mode = 'mac';
    } catch {
      /* Storage may be disabled. */
    }
    return { mode, refresh: false };
  });
  const [step, setStep] = useState<Step>({ state: 'loading' });
  // Keep checking an issued QR if the dialog is dismissed, without issuing
  // another one. Reopen the same challenge when the user needs to act.
  const active = useRef<{
    id: string;
    workspaceUuid?: string;
    mode: Mode;
    session: string;
  } | null>(null);
  const [summary, setSummary] = useState('');
  useEffect(() => {
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const previous = active.current;
    let session =
      previous?.id === id &&
      previous.workspaceUuid === workspaceUuid &&
      previous.mode === choice.mode
        ? previous.session
        : undefined;
    let statusOnly = !open && !session;
    let failures = 0;
    const check = async () => {
      let data: Step;
      try {
        data = await backendClient.post<Step>(
          '/api/v1/platform/bots/' + encodeURIComponent(id) + '/gwpad-login',
          statusOnly
            ? { mode: choice.mode, status_only: true }
            : {
                mode: choice.mode,
                session,
                refresh: choice.refresh && !session,
              },
          { timeout: 40000, workspaceUuid },
        );
      } catch {
        data = { state: 'unavailable' };
      }
      if (cancelled) return;
      // Older servers returned online together with sync_pending.
      if (data.state === 'online' && data.sync_pending)
        data = { state: 'sync_pending' };

      if (data.state === 'busy' || data.state === 'unavailable') {
        failures++;
        if (!session || failures >= 3) {
          setStep(data);
          setSummary('正在重试');
        }
        // Do not automatically repeat a possibly successful QR issuance.
        if (!session && data.state === 'unavailable') statusOnly = true;
        timer = setTimeout(check, Math.min(12000, failures * 2000));
        return;
      }
      failures = 0;
      setSummary(
        (
          {
            waiting: '等待扫码',
            online: '微信在线',
            sync_pending: '同步未就绪',
            uncertain: '心跳异常',
            offline: '微信离线',
            slider: '需要滑块验证',
            slider_done: '请在手机上确认',
            verify: '需要设备验证',
            face: '需要人脸验证',
            scanned: '已扫码',
            confirming: '确认登录中',
            confirmation_timeout: '登录确认超时',
            conflict: '账号与令牌不符',
            unbound: '待扫码',
            initializing: '初始化中',
            sync_failed: '等待连接',
            credential: '检查令牌',
            protected: '需确认',
            configuration: '请先保存',
            expired: '已过期',
            failed: '登录失败',
          } as Record<string, string>
        )[data.state] || '登录中',
      );
      setStep(data);
      session = data.session;
      const mode = data.qr_device ?? choice.mode;
      active.current = session ? { id, workspaceUuid, mode, session } : null;
      if (session && mode !== choice.mode) {
        setChoice({ mode, refresh: false });
        return;
      }
      statusOnly = !session;
      const delay = gwpadPollDelay(data.state, Boolean(session));
      if (delay !== null) timer = setTimeout(check, delay);
    };
    // A disabled bot must not poll its saved account in the background.
    if (enabled || open) timer = setTimeout(check, 100);
    else {
      active.current = null;
      setStep({ state: 'loading' });
      setSummary('');
    }
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [open, id, choice, enabled, workspaceUuid]);
  const deviceLabel = gwpadDeviceLabel(step, step.qr_device ?? choice.mode);
  const loading = step.state === 'loading';
  const online = step.state === 'online';
  const locked = [
    'initializing',
    'confirming',
    'slider_done',
    'scanned',
    'credential',
    'protected',
    'conflict',
    'configuration',
  ].includes(step.state);
  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <div className="flex flex-wrap gap-2 items-center">
        <Button
          type="button"
          variant="outline"
          size="sm"
          onClick={() => {
            setStep({ state: 'loading' });
            setChoice({ mode: choice.mode, refresh: false });
            setOpen(true);
          }}
        >
          <QrCode className="size-4" />
          {online ? '查看登录状态' : '微信扫码登录'}
        </Button>
        <span
          role="status"
          className={
            online
              ? 'text-xs text-emerald-500'
              : 'text-xs text-muted-foreground'
          }
        >
          {summary}
          {deviceLabel && (
            <span className="block text-foreground font-medium">
              {deviceLabel}
            </span>
          )}
        </span>
      </div>
      <DialogContent className="sm:max-w-[414px] max-h-[95dvh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle>GWPad · 微信登录</DialogTitle>
          <DialogDescription>
            {online
              ? '以下为已保存账号的登录状态。'
              : '使用已保存的账号令牌。切换设备后，请扫描新二维码。'}
          </DialogDescription>
        </DialogHeader>
        {!online && (
          <div
            role="group"
            aria-label="选择扫码登录设备"
            className="grid grid-cols-2 gap-1 rounded-xl bg-muted p-1"
          >
            {(['ipad', 'mac'] as const).map((mode) => {
              const selected = (step.qr_device ?? choice.mode) === mode;
              const Icon = mode === 'ipad' ? Tablet : Monitor;
              return (
                <Button
                  key={mode}
                  type="button"
                  disabled={loading || locked}
                  className={
                    selected
                      ? 'h-10 min-w-0 gap-1.5 rounded-lg bg-blue-600 text-white font-semibold shadow-sm hover:bg-blue-600 disabled:opacity-100'
                      : 'h-10 min-w-0 gap-1.5 rounded-lg text-muted-foreground hover:bg-background/60'
                  }
                  variant={selected ? 'default' : 'ghost'}
                  aria-pressed={selected}
                  onClick={() => {
                    if (selected) return;
                    setStep({ state: 'loading' });
                    active.current = null;
                    try {
                      sessionStorage.setItem('gwpad.mode.' + id, mode);
                    } catch {
                      /* The selection still works in memory. */
                    }
                    setChoice({ mode, refresh: true });
                  }}
                >
                  <Icon aria-hidden="true" />
                  {mode === 'ipad' ? 'iPad 8.0.80' : 'Mac'}
                  {selected && <Check aria-hidden="true" strokeWidth={3} />}
                </Button>
              );
            })}
          </div>
        )}
        {deviceLabel && (
          <p
            aria-live="polite"
            className="text-center text-sm font-semibold -mb-1"
          >
            {deviceLabel}
          </p>
        )}
        <div className="flex min-h-56 flex-col items-center justify-center gap-3">
          {step.url && ['slider', 'verify'].includes(step.state) ? (
            <iframe
              key={step.url}
              src={step.url}
              title="微信安全验证"
              className="w-full h-[min(48vh,420px)] bg-white rounded-lg"
              sandbox="allow-scripts allow-forms allow-same-origin"
              referrerPolicy="no-referrer"
            />
          ) : step.image ? (
            <img
              className="size-60 rounded-xl bg-white p-2 object-contain"
              alt={step.state === 'waiting' ? deviceLabel : '微信验证二维码'}
              src={step.image}
            />
          ) : online ? (
            <CircleCheck className="size-12 text-green-600" />
          ) : loading || step.session ? (
            <Loader2 className="size-7 animate-spin" />
          ) : null}
          <p role="status" className="text-center text-sm">
            {labels[step.state] || labels.failed}
            {online &&
              (enabled ? '机器人将自动连接。' : '请启用机器人以接收消息。')}
          </p>
          {step.url && (
            <a
              className="underline"
              href={step.url}
              target="_blank"
              rel="noreferrer"
            >
              在新窗口打开验证页面
            </a>
          )}
        </div>
        <div className="flex justify-end gap-2">
          {!online && !locked && (
            <Button
              type="button"
              variant="outline"
              disabled={loading}
              onClick={() => {
                setStep({ state: 'loading' });
                active.current = null;
                setChoice({ mode: choice.mode, refresh: true });
              }}
            >
              重新取码
            </Button>
          )}
          <Button type="button" onClick={() => setOpen(false)}>
            {online ? '完成' : '关闭'}
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}
