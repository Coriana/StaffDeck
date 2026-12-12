import { Link2, LoaderCircle, Sparkles } from 'lucide-react';
import { useEffect, useState } from 'react';

import { api, ApiError } from '@/api/client';
import { Button } from '@/components/ui';
import type { TwinLearningDraft } from './PersonalTwinLearning';

export type TwinFeishuStatus = {
  connected: boolean;
  can_connect: boolean;
  can_discover?: boolean;
  name?: string;
  code?: string;
  message?: string;
  cloud?: {
    enabled: boolean;
    checked_at: string | null;
    needs_connection: boolean;
    documents: Record<string, { revision: string | null; available: boolean }>;
    learning_draft?: TwinLearningDraft | null;
  } | null;
};

type TwinFeishuSetup = { status: 'configured' | 'pending_user'; verification_url?: string | null };

export default function TwinFeishuConnection({
  tenantId, agentId, status, onStatus, disabled, onAutoLearn, reading, manualLinks,
}: {
  tenantId: string;
  agentId?: string;
  status: TwinFeishuStatus | null;
  onStatus: (status: TwinFeishuStatus) => void;
  disabled: boolean;
  onAutoLearn?: () => void;
  reading?: boolean;
  manualLinks?: boolean;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [setup, setSetup] = useState<TwinFeishuSetup | null>(null);
  const [verificationUrl, setVerificationUrl] = useState('');
  const [learnAfterAuthorization, setLearnAfterAuthorization] = useState(false);
  const [retry, setRetry] = useState(0);
  const path = '/api/enterprise/agents/personal-twin/feishu';
  const tenant = `tenant_id=${encodeURIComponent(tenantId)}`;
  const params = agentId ? `${tenant}&agent_id=${encodeURIComponent(agentId)}` : tenant;
  const needsSetup = status?.code === 'FEISHU_AUTH_REQUIRED';
  const needsDiscovery = Boolean(onAutoLearn && status?.connected && !status.can_discover);

  useEffect(() => {
    const controller = new AbortController();
    setError('');
    api.get<TwinFeishuStatus>(`${path}?${params}`, { signal: controller.signal })
      .then((result) => { if (!controller.signal.aborted) onStatus(result); })
      .catch(() => { if (!controller.signal.aborted) setError('Could not check the Feishu connection.'); });
    return () => controller.abort();
  }, [params, onStatus, retry]);

  async function authorize(action: 'setup' | 'connect' | 'confirm', discover = false) {
    setBusy(true);
    setError('');
    try {
      if (action === 'setup') {
        const result = await api.post<TwinFeishuSetup>(`${path}/setup?${tenant}`);
        if (result.status === 'configured') {
          setSetup(null);
          setRetry((value) => value + 1);
        } else {
          setSetup(result);
        }
      } else if (action === 'connect') {
        const params = discover ? `${tenant}&discover_documents=true` : tenant;
        const result = await api.post<{ verification_url: string }>(`${path}/connect?${params}`);
        setLearnAfterAuthorization(discover);
        setVerificationUrl(result.verification_url);
      } else {
        const result = await api.post<TwinFeishuStatus>(`${path}/confirm?${tenant}`);
        onStatus({ ...result, cloud: status?.cloud });
        setVerificationUrl('');
        if (learnAfterAuthorization) {
          if (result.can_discover) onAutoLearn?.();
          else setError('Feishu has not granted document discovery access yet.');
        }
      }
    } catch (cause) {
      if (cause instanceof ApiError && cause.code === 'FEISHU_LOGIN_EXPIRED') setVerificationUrl('');
      setError(cause instanceof Error ? cause.message : 'Feishu authorization failed. Try again.');
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="personal-twin-account grid gap-2 p-3 text-sm">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex min-w-0 items-center gap-2">
          <Link2 size={16} className="shrink-0 text-[#246055]" aria-hidden="true" />
          <span className="font-medium">Personal Feishu documents</span>
          <span className="min-w-0 truncate text-xs text-muted-foreground">
            {status?.connected
              ? [needsDiscovery ? 'Discovery access needed' : 'Authorized', status.name].filter(Boolean).join(' · ')
              : status ? 'Awaiting connection' : 'Checking connection…'}
          </span>
        </div>
        {setup ? (
          <div className="flex flex-wrap gap-2">
            {setup.verification_url && (
              <Button size="sm" variant="outline" asChild>
                <a href={setup.verification_url} target="_blank" rel="noreferrer">Finish setup in Feishu</a>
              </Button>
            )}
            <Button size="sm" disabled={disabled || busy} onClick={() => void authorize('setup')}>
              {busy ? 'Checking authorization…' : setup.verification_url ? 'I have finished setup' : 'Check setup status'}
            </Button>
          </div>
        ) : verificationUrl ? (
          <div className="flex flex-wrap gap-2">
            <Button size="sm" variant="outline" asChild>
              <a href={verificationUrl} target="_blank" rel="noreferrer">Authorize in Feishu</a>
            </Button>
            <Button size="sm" disabled={disabled || busy} onClick={() => void authorize('confirm')}>
              {busy ? 'Checking authorization…' : 'I have authorized'}
            </Button>
          </div>
        ) : needsSetup ? (
          <Button size="sm" variant="outline" disabled={disabled || busy} onClick={() => void authorize('setup')}>
            {busy ? 'Connecting…' : 'Set up my Feishu connection'}
          </Button>
        ) : onAutoLearn && status?.can_connect ? (
          <div className="flex flex-wrap items-center gap-2">
            {manualLinks && !status.connected && (
              <Button size="sm" variant="ghost" disabled={disabled || busy} onClick={() => void authorize('connect')}>
                Authorize selected links
              </Button>
            )}
            <Button
              size="sm"
              className="personal-twin-primary"
              disabled={disabled || busy}
              onClick={() => status.can_discover ? onAutoLearn() : void authorize('connect', true)}
            >
              {busy || reading
                ? <LoaderCircle size={15} className="animate-spin motion-reduce:animate-none" aria-hidden="true" />
                : <Sparkles size={15} aria-hidden="true" />}
              {reading ? 'Learning from Feishu documents…'
                : busy ? 'Connecting…'
                  : status.can_discover ? 'Learn automatically'
                    : status.connected ? 'Authorize discovery and learn' : 'Connect Feishu and learn'}
            </Button>
          </div>
        ) : status?.can_connect && !status.connected ? (
          <Button size="sm" variant="outline" disabled={disabled || busy} onClick={() => void authorize('connect')}>
            {busy ? 'Connecting…' : 'Authorize document access'}
          </Button>
        ) : status?.connected && status.cloud?.needs_connection && (
          <Button size="sm" variant="outline" disabled={disabled || busy} onClick={() => void authorize('connect')}>
            Reconnect Feishu
          </Button>
        )}
      </div>
      {setup ? (
        <p className="m-0 text-xs leading-5 text-muted-foreground">
          Finish setting up your personal app in Feishu, then return to authorize document access.
        </p>
      ) : status?.message && (
        <div className="flex flex-wrap items-center gap-x-2 text-xs leading-5 text-muted-foreground">
          <span>{status.message}</span>
          {!needsSetup && (
            <button type="button" className="cursor-pointer underline" onClick={() => setRetry((value) => value + 1)}>
              Check again
            </button>
          )}
        </div>
      )}
      {!setup && !status?.message && (
        <p className="m-0 text-xs leading-5 text-muted-foreground">
          {onAutoLearn
            ? 'Use the default model to learn from Feishu documents you created and edited in the past 30 days. After reviewing, you can keep learning from updates automatically.'
            : 'Read selected cloud documents using your Feishu account.'}
        </p>
      )}
      {error && <p className="m-0 text-xs text-destructive" role="alert">{error}</p>}
    </div>
  );
}
