import { useEffect, useState, useRef } from 'react';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { backendClient, useCurrentWorkspace } from '@/app/infra/http';
import { useFormContext, useWatch } from 'react-hook-form';
import { gwpadSavedAccounts } from './gwpad-login-policy';
import { toast } from 'sonner';

type Config = Record<string, unknown>;
type Choice = { label: string; config: Config };
const localApi = 'http://127.0.0.1:18062/api';
const localWs = 'ws://127.0.0.1:18089/ws/sync';

export default function GWPadCredentials({
  apply,
}: {
  apply: (field: string, value: unknown) => void;
}) {
  const { control, getValues } = useFormContext<Config>();
  const selectedMode = useWatch({ control, name: 'mode' });
  const mode = selectedMode === 'cloud' ? 'cloud' : 'local';
  const [panel, setPanel] = useState<'paste' | 'select' | 'create'>('paste');
  const [admin, setAdmin] = useState('');
  const [busy, setBusy] = useState(false);
  const [choices, setChoices] = useState<Choice[]>([]);
  const workspace = useCurrentWorkspace();
  const cloud = mode === 'cloud';
  const previous = useRef(mode);
  const generation = useRef<symbol | null>(null);
  useEffect(() => {
    if (previous.current !== mode) {
      apply('access_token', '');
      apply('api_url', cloud ? '' : localApi);
      apply('websocket_url', cloud ? '' : localWs);
      previous.current = mode;
    }
    if (!cloud && !getValues('api_url') && !getValues('websocket_url')) {
      apply('api_url', localApi);
      apply('websocket_url', localWs);
    }
    setAdmin('');
    setPanel('paste');
    setBusy(false);
    setChoices([]);
    return () => {
      generation.current = null;
    };
  }, [mode, workspace?.workspace.uuid, cloud, apply, getValues]);

  const setAccount = (config: Config) => {
    apply('api_url', config.api_url || (cloud ? '' : localApi));
    apply('websocket_url', config.websocket_url || (cloud ? '' : localWs));
    apply('access_token', config.access_token);
    setAdmin('');
    setChoices([]);
    setPanel('paste');
    toast.success('已填入账号令牌，请保存配置后扫码');
  };
  const load = async () => {
    const id = Symbol();
    generation.current = id;
    setBusy(true);
    setChoices([]);
    setAdmin('');
    setPanel('select');
    try {
      const { bots } = await backendClient.getBots();
      if (id === generation.current) setChoices(gwpadSavedAccounts(bots, mode));
    } catch {
      if (id === generation.current) toast.error('读取已保存的机器人配置失败');
    } finally {
      if (id === generation.current) setBusy(false);
    }
  };
  const create = async () => {
    if (busy || !admin.trim()) return;
    const id = Symbol();
    generation.current = id;
    setBusy(true);
    try {
      const { api_url, websocket_url } = getValues();
      const data = await backendClient.post<{ access_token: string }>(
        '/api/v1/platform/bots/_/gwpad-token',
        {
          mode,
          admin_token: admin.trim(),
          api_url: api_url || (cloud ? '' : localApi),
        },
        { timeout: 40000, workspaceUuid: workspace?.workspace.uuid },
      );
      if (id !== generation.current) return;
      if (!data.access_token) throw new Error();
      setAccount({ access_token: data.access_token, api_url, websocket_url });
    } catch (error) {
      if (id === generation.current)
        toast.error(
          (error as { code?: string })?.code === 'gwpad_gateway_mismatch'
            ? '当前 API 地址与受信网关不一致，请在 GWPad 控制台创建账号令牌。'
            : '创建未确认，请先在 GWPad 核对凭证及剩余名额，避免重复创建',
        );
    } finally {
      if (id === generation.current) {
        setBusy(false);
        setAdmin('');
      }
    }
  };
  const url = cloud
    ? 'https://gwpad.com/user/cloud/nodes'
    : 'https://gwpad.com/user/access-tokens';
  return (
    <section className="space-y-3 rounded-xl border bg-muted/20 p-3 text-sm">
      <div className="flex flex-wrap gap-1">
        {(['paste', 'select', 'create'] as const).map((p, i) => (
          <Button
            key={p}
            type="button"
            size="sm"
            disabled={busy}
            variant={p === panel ? 'secondary' : 'ghost'}
            aria-pressed={p === panel}
            onClick={() => {
              if (p === 'select') {
                void load();
                return;
              }
              setPanel(p);
              setAdmin('');
              setChoices([]);
              if (
                p === 'paste' &&
                !cloud &&
                !getValues('api_url') &&
                !getValues('websocket_url')
              ) {
                apply('api_url', localApi);
                apply('websocket_url', localWs);
              }
            }}
          >
            {['手动填写', '选择已有令牌', '创建令牌'][i]}
          </Button>
        ))}
      </div>
      {panel === 'paste' && (
        <p className="text-xs text-muted-foreground">
          在下方填写{cloud ? ' Cloud' : '本地'} Access
          Token。已有账号无需管理员令牌。更换令牌后请先保存，再扫码登录对应的微信号。
        </p>
      )}
      {panel === 'select' &&
        (busy ? (
          '读取中…'
        ) : choices.length ? (
          <div className="space-y-2">
            {choices.map((c, i) => (
              <Button
                type="button"
                className="w-full justify-start"
                variant="outline"
                key={i}
                onClick={() => setAccount(c.config)}
              >
                {c.label}
              </Button>
            ))}
            <p className="text-xs text-muted-foreground">
              仅显示当前工作区同一模式保存的配置。避免同时启用同一微信的多个机器人。
            </p>
          </div>
        ) : (
          <p className="text-xs text-muted-foreground">
            当前模式暂无已保存的账号，请手动填写或创建。
          </p>
        ))}
      {panel === 'create' && (
        <div className="space-y-2">
          <Input
            type="password"
            autoComplete="new-password"
            aria-label="管理员令牌（选填）"
            placeholder={
              cloud ? 'Cloud 管理员令牌（选填）' : '本地管理员令牌（选填）'
            }
            disabled={busy}
            value={admin}
            onChange={(e) => setAdmin(e.target.value)}
          />
          <p className="text-xs text-muted-foreground">
            仅本次创建使用，不保存管理员令牌。创建会占用账号名额，留空可前往控制台创建。
          </p>
          {admin.trim() ? (
            <Button
              type="button"
              size="sm"
              disabled={busy}
              onClick={() => void create()}
            >
              {busy ? '正在创建…' : '创建并填入'}
            </Button>
          ) : (
            <a
              href={url}
              target="_blank"
              rel="noreferrer"
              className="text-primary underline"
            >
              打开 GWPad 控制台
            </a>
          )}
        </div>
      )}
    </section>
  );
}
