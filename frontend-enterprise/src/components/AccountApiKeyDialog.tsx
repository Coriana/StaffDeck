import {
  Button,
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  notify,
} from '@/components/ui';
import {
  Ban,
  Check,
  Copy,
  KeyRound,
  LoaderCircle,
  RefreshCw,
  ShieldCheck,
  UsersRound,
} from 'lucide-react';
import { useEffect, useMemo, useRef, useState } from 'react';

import { api } from '../api/client';
import { copyTextToClipboard } from '../lib/clipboard';

export type AccountApiKeySubject = {
  id: string;
  username: string;
  display_name?: string;
  role: 'admin' | 'member';
};

type AccountApiCredential = {
  id: string;
  user_id: string;
  name: string;
  access: 'user_full_access';
  key_prefix: string;
  scopes: string[];
  status: string;
  expires_at?: string | null;
  last_used_at?: string | null;
  created_at: string;
  revoked_at?: string | null;
};

type AccountApiCredentialCreated = AccountApiCredential & { api_key: string };

export default function AccountApiKeyDialog({
  account,
  open,
  onClose,
}: {
  account: AccountApiKeySubject | null;
  open: boolean;
  onClose: () => void;
}) {
  const [credentials, setCredentials] = useState<AccountApiCredential[]>([]);
  const [loading, setLoading] = useState(false);
  const [creating, setCreating] = useState(false);
  const [actingId, setActingId] = useState<string | null>(null);
  const [revealed, setRevealed] = useState<AccountApiCredentialCreated | null>(null);
  const [copied, setCopied] = useState(false);
  const revealedKeyRef = useRef<HTMLInputElement | null>(null);
  const displayName = useMemo(
    () => account?.display_name || account?.username || 'Username',
    [account],
  );

  async function load() {
    if (!account) return;
    setLoading(true);
    try {
      const rows = await api.get<AccountApiCredential[]>(
        '/api/auth/me/api-credentials',
      );
      setCredentials(rows);
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Failed to load account API keys');
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    if (!open || !account) return;
    setRevealed(null);
    setCopied(false);
    void load();
  }, [account, open]);

  async function createCredential() {
    if (!account) return;
    setCreating(true);
    try {
      const created = await api.post<AccountApiCredentialCreated>(
        '/api/auth/me/api-credentials',
        {
          name: `${displayName} account full-access key`,
        },
      );
      setRevealed(created);
      setCopied(false);
      await load();
      notify.success('Account full-access key created. Copy and save it now.');
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Failed to create account API key');
    } finally {
      setCreating(false);
    }
  }

  async function rotateCredential(row: AccountApiCredential) {
    if (!account) return;
    setActingId(row.id);
    try {
      const rotated = await api.post<AccountApiCredentialCreated>(
        `/api/auth/me/api-credentials/${encodeURIComponent(row.id)}/rotate`,
        {},
      );
      setRevealed(rotated);
      setCopied(false);
      await load();
      notify.success('Key rotated. The old key is now invalid.');
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Failed to rotate account API key');
    } finally {
      setActingId(null);
    }
  }

  async function revokeCredential(row: AccountApiCredential) {
    if (!account || !window.confirm(`Disable "${row.name}"? API calls using it will fail immediately.`)) return;
    setActingId(row.id);
    try {
      await api.post(
        `/api/auth/me/api-credentials/${encodeURIComponent(row.id)}/revoke`,
        {},
      );
      if (revealed?.id === row.id) setRevealed(null);
      await load();
      notify.success('Account API key disabled');
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Failed to disable account API key');
    } finally {
      setActingId(null);
    }
  }

  async function copyKey() {
    if (!revealed?.api_key) return;
    try {
      await copyTextToClipboard(revealed.api_key);
      setCopied(true);
      notify.success('Key copied');
    } catch {
      revealedKeyRef.current?.focus();
      revealedKeyRef.current?.select();
      setCopied(false);
      notify.error('Automatic copy is restricted by the browser. The key is selected; press Command/Ctrl+C.');
    }
  }

  return (
    <Dialog open={open} onOpenChange={(next) => { if (!next && !creating && !actingId) onClose(); }}>
      <DialogContent
        aria-describedby="account-api-key-description"

        className="flex max-h-[calc(100dvh-3rem)] w-[calc(100%-2rem)] flex-col gap-0 overflow-hidden rounded-[18px] border-0 bg-[#f7f8fa] p-0 shadow-[0_28px_80px_rgba(24,31,46,0.20)] sm:max-w-[780px]"
      >
        <DialogHeader className="border-b border-[#e9ecf2] bg-white px-[26px] py-[22px]">
          <div className="flex items-center gap-[12px]">
            <span className="grid size-[38px] place-items-center rounded-[12px] bg-[#18181a] text-white">
              <KeyRound className="size-[18px]" />
            </span>
            <div>
              <DialogTitle className="text-[16px] font-semibold text-[#18181a]">Account API Keys · {displayName}</DialogTitle>
              <DialogDescription id="account-api-key-description" className="mt-[5px] text-[12px] text-[#757f9c]">
                This is your own account key. It is shown only once, so save it immediately.
              </DialogDescription>
            </div>
          </div>
        </DialogHeader>

        <div className="min-h-0 flex-1 space-y-[18px] overflow-y-auto px-[26px] py-[22px]">
          <section className="relative overflow-hidden rounded-[16px] border border-[#cfe7dc] bg-[#eef8f3] p-[18px]">
            <span className="absolute right-[14px] top-[14px] rounded-full bg-[#d8efe4] px-[8px] py-[3px] text-[10px] font-semibold text-[#207451]">Account-level</span>
            <ShieldCheck className="size-[20px] text-[#207451]" />
            <h3 className="mt-[13px] text-[14px] font-semibold text-[#18181a]">Account full-access key</h3>
            <p className="mt-[4px] text-[12px] font-medium text-[#464c5e]">Access and manage digital employees as the current account</p>
            <div className="mt-[10px] grid gap-[7px] text-[11px] leading-[17px] text-[#647064] sm:grid-cols-2">
              <span className="flex gap-[6px]"><UsersRound className="mt-[1px] size-[14px] shrink-0" />Browse the gallery, add employees, and run every digital employee available to the current account.</span>
              <span className="flex gap-[6px]"><RefreshCw className="mt-[1px] size-[14px] shrink-0" />Create and manage employees allowed by your account; permissions update automatically with role, ownership, and publication status.</span>
            </div>
            <p className="mt-[10px] text-[10px] leading-[16px] text-[#7f897f]">Manage employees, SOPs, knowledge, skills, tools, and scheduled tasks within your UI permissions; the key cannot exceed account permissions, cross tenants, read provider secrets, or manage other account keys.</p>
            <Button
              type="button"
              disabled={creating || Boolean(actingId)}
              onClick={() => void createCredential()}
              className="mt-[14px] h-[32px] w-full rounded-[10px] bg-[#207451] text-[12px] text-white hover:bg-[#185d40]"
            >
              {creating && <LoaderCircle className="size-[14px] animate-spin" />}
              Create account full-access key
            </Button>
          </section>

          {revealed && (
            <section className="rounded-[16px] border border-[#f0d28e] bg-[#fff9e9] p-[18px]" aria-live="polite">
              <div className="flex items-start justify-between gap-[14px]">
                <div>
                  <strong className="text-[13px] text-[#6b4d12]">Copy it now. It cannot be viewed again after closing.</strong>
                  <p className="mt-[4px] text-[11px] text-[#96732f]">Account full-access key · {revealed.name}</p>
                </div>
                <span className="rounded-full bg-[#f7e8bc] px-[8px] py-[3px] text-[10px] text-[#7b5c19]">Shown once</span>
              </div>
              <div className="mt-[12px] flex items-center gap-[8px] rounded-[12px] bg-[#1d2027] p-[8px] pl-[12px]">
                <input
                  ref={revealedKeyRef}
                  readOnly
                  value={revealed.api_key}
                  onFocus={(event) => event.currentTarget.select()}
                  className="min-w-0 flex-1 bg-transparent font-mono text-[12px] text-[#e7ebf3] outline-none"
                />
                <Button type="button" onClick={() => void copyKey()} className="h-[30px] shrink-0 rounded-[8px] bg-white px-[10px] text-[11px] text-[#18181a] hover:bg-[#edf0f5]">
                  {copied ? <Check className="size-[13px]" /> : <Copy className="size-[13px]" />}
                  {copied ? 'Copied' : 'Copy'}
                </Button>
              </div>
            </section>
          )}

          <section>
            <div className="mb-[10px] flex items-center justify-between">
              <div>
                <h3 className="text-[13px] font-semibold text-[#18181a]">Created keys</h3>
                <p className="mt-[3px] text-[11px] text-[#8a92a3]">Only the prefix, permissions, and usage status are shown.</p>
              </div>
              <Button type="button" variant="ghost" disabled={loading} onClick={() => void load()} className="h-[30px] rounded-[9px] px-[9px] text-[11px] text-[#687187] hover:bg-white">
                <RefreshCw className={loading ? 'size-[13px] animate-spin' : 'size-[13px]'} />
                Refresh
              </Button>
            </div>

            <div className="overflow-hidden rounded-[16px] border border-[#e4e8ef] bg-white">
              {loading && !credentials.length ? (
                <div className="grid h-[92px] place-items-center text-[#8b93a5]"><LoaderCircle className="size-[18px] animate-spin" /></div>
              ) : credentials.length ? credentials.map((row, index) => (
                <div key={row.id} className={`flex flex-col gap-[12px] px-[16px] py-[14px] md:flex-row md:items-center ${index ? 'border-t border-[#edf0f4]' : ''}`}>
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-[7px]">
                      <strong className="truncate text-[12px] text-[#252932]">{row.name}</strong>
                      <span className="rounded-full bg-[#e5f4ec] px-[7px] py-[2px] text-[9px] font-medium text-[#207451]">Account full-access key</span>
                      <span className={row.status === 'active'
                        ? 'rounded-full bg-[#e8f7ec] px-[7px] py-[2px] text-[9px] text-[#218546]'
                        : 'rounded-full bg-[#f1f2f5] px-[7px] py-[2px] text-[9px] text-[#8a92a2]'}
                      >
                        {row.status === 'active' ? 'Enable' : 'Disabled'}
                      </span>
                    </div>
                    <div className="mt-[6px] flex flex-wrap gap-x-[14px] gap-y-[3px] text-[10px] text-[#8a92a3]">
                      <code>{row.key_prefix}</code>
                      <span>Created {formatDate(row.created_at)}</span>
                      <span>{row.last_used_at ? `Last used ${formatDate(row.last_used_at)}` : 'Not used yet'}</span>
                    </div>
                  </div>
                  <div className="flex shrink-0 items-center gap-[6px]">
                    <Button type="button" variant="outline" disabled={Boolean(actingId)} onClick={() => void rotateCredential(row)} className="h-[29px] rounded-[9px] border-[#e2e6ed] px-[9px] text-[10px] text-[#5e687c] hover:bg-[#f4f6f9]">
                      <RefreshCw className={actingId === row.id ? 'size-[12px] animate-spin' : 'size-[12px]'} />
                      Rotate
                    </Button>
                    <Button type="button" variant="outline" disabled={row.status !== 'active' || Boolean(actingId)} onClick={() => void revokeCredential(row)} className="h-[29px] rounded-[9px] border-[#f0d8d8] px-[9px] text-[10px] text-[#bd4141] hover:bg-[#fff1f1] hover:text-[#a62d2d]">
                      <Ban className="size-[12px]" />
                      Disable
                    </Button>
                  </div>
                </div>
              )) : (
                <div className="flex h-[92px] flex-col items-center justify-center text-[#9098a9]">
                  <KeyRound className="size-[18px]" />
                  <span className="mt-[7px] text-[11px]">You have not created an account API key yet</span>
                </div>
              )}
            </div>
          </section>
        </div>
      </DialogContent>
    </Dialog>
  );
}

function formatDate(value?: string | null): string {
  if (!value) return '-';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return new Intl.DateTimeFormat('en-US', {
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
  }).format(date);
}
