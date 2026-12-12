import { useEffect, useState } from 'react';
import QRCode from 'qrcode';
import { notify } from '@/components/ui/app-toast';

import { Input } from '@/components/ui';
import { Button as UIButton } from '@/components/ui/button';
import { copyTextToClipboard } from '@/lib/clipboard';

import { api, TENANT_ID } from '../../api/client';
import type { ChannelBindingRead, ChannelCredentialFieldRead, ChannelMetaRead } from '../../types';

const PRIMARY_BUTTON_CLASS =
  'h-8 rounded-[10px] bg-[#18181a] px-5 text-[12px] font-normal text-white hover:bg-[#303030]';
const OUTLINE_BUTTON_CLASS =
  'h-8 rounded-[10px] border-[#e3e7f1] px-5 text-[12px] font-normal text-[#464c5e] hover:bg-[#f6f6f6]';

const DEFAULT_FIELDS: ChannelCredentialFieldRead[] = [
  { key: 'secret', label: 'WeChat Customer Service App Secret', secret: true },
];

export default function WechatKfSetup({
  binding,
  meta,
  onChanged,
}: {
  binding: ChannelBindingRead;
  meta?: ChannelMetaRead;
  onChanged: (updated: ChannelBindingRead) => void;
}) {
  const fields = (meta?.credential_fields || DEFAULT_FIELDS).filter(
    (field) => !['corp_id', 'callback_token', 'encoding_aes_key'].includes(field.key),
  );
  const configured = Boolean(binding.wechat_kf_accounts?.length);
  const callbackReady = Boolean(binding.callback_ready);
  const credentialsSaved = callbackReady && binding.status === 'active';
  const [editing, setEditing] = useState(!configured);
  const [values, setValues] = useState<Record<string, string>>({});
  const [callbackConfig, setCallbackConfig] = useState<{
    token: string;
    aesKey: string;
  } | null>(null);
  const [saving, setSaving] = useState(false);
  const [contactUrl, setContactUrl] = useState('');
  const [generating, setGenerating] = useState(false);
  const [accounts, setAccounts] = useState<Array<{
    open_kfid: string;
    name: string;
    bound?: boolean;
    bound_binding_id?: string | null;
    bound_agent_id?: string | null;
    bound_team_id?: string | null;
  }>>([]);
  const [accountName, setAccountName] = useState('');
  const [avatarMediaId, setAvatarMediaId] = useState('');
  const [avatarName, setAvatarName] = useState('');
  const [avatarUploading, setAvatarUploading] = useState(false);
  const [accountsLoading, setAccountsLoading] = useState(false);
  const [selectedAccount, setSelectedAccount] = useState<{ open_kfid: string; name: string } | null>(null);
  const [accountDetail, setAccountDetail] = useState<string | null>(null);
  const [accountLinks, setAccountLinks] = useState<Record<string, { url: string; qr: string }>>({});
  const [editingAccount, setEditingAccount] = useState<string | null>(null);
  const [editingAccountName, setEditingAccountName] = useState('');
  const callbackUrl = `${window.location.origin}/api/channels/wechat-kf/${binding.id}/callback`;

  async function prepareCallbackConfig() {
    const corpId = String(values.corp_id || binding.corp_id || '').trim();
    if (!corpId) {
      notify.error('Enter the enterprise ID first');
      return;
    }
    setSaving(true);
    try {
      const result = await api.post<{
        callback_token: string;
        encoding_aes_key: string;
      }>(`/api/enterprise/channels/${binding.id}/wechat_kf/callback-config`, {
        tenant_id: TENANT_ID,
        corp_id: corpId,
      });
      setValues((current) => ({ ...current, corp_id: corpId }));
      setCallbackConfig({ token: result.callback_token, aesKey: result.encoding_aes_key });
      notify.success('Callback configuration generated');
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Failed to generate callback configuration');
    } finally {
      setSaving(false);
    }
  }

  async function copyCallbackUrl() {
    await copyTextToClipboard(callbackUrl);
    notify.success('Callback URL copied');
  }

  async function save() {
    if (fields.some((field) => !field.optional && !String(values[field.key] || '').trim())) {
      notify.error('Please complete all credential fields');
      return;
    }
    setSaving(true);
    try {
      const payload: Record<string, string> = {
        tenant_id: TENANT_ID,
        corp_id: String(values.corp_id || binding.corp_id || '').trim(),
        callback_token: callbackConfig?.token || String(values.callback_token || '').trim(),
        encoding_aes_key: callbackConfig?.aesKey || String(values.encoding_aes_key || '').trim(),
      };
      fields.forEach((field) => {
        payload[field.key] = String(values[field.key] || '').trim();
      });
      const updated = await api.post<ChannelBindingRead>(
        `/api/enterprise/channels/${binding.id}/wechat_kf/credentials`,
        payload,
      );
      setValues({});
      setEditing(false);
      onChanged(updated);
      notify.success('WeChat Customer Service API connected to the digital employee');
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Failed to save WeChat Customer Service credentials');
    } finally {
      setSaving(false);
    }
  }

  async function generateContactUrl(openKfId: string, showQr: boolean) {
    setGenerating(true);
    try {
      const result = await api.post<{ url: string }>(
        `/api/enterprise/channels/${binding.id}/wechat_kf/contact-way?tenant_id=${TENANT_ID}&open_kfid=${encodeURIComponent(openKfId)}`,
        {},
      );
      setContactUrl(result.url);
      const qr = showQr ? await QRCode.toDataURL(result.url, { width: 220, margin: 1 }) : '';
      setAccountLinks((current) => ({ ...current, [openKfId]: { url: result.url, qr } }));
      if (showQr) {
        notify.success('Customer service QR code generated');
      } else {
        notify.success('Consultation link generated');
      }
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Failed to generate consultation link');
    } finally {
      setGenerating(false);
    }
  }

  async function copyAccountLink(url: string) {
    try {
      await copyTextToClipboard(url);
      notify.success('Consultation link copied');
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Failed to copy consultation link');
    }
  }

  async function loadAccounts() {
    setAccountsLoading(true);
    try {
      const result = await api.get<{ accounts: Array<{
        open_kfid: string;
        name: string;
        bound?: boolean;
        bound_binding_id?: string | null;
        bound_agent_id?: string | null;
        bound_team_id?: string | null;
      }> }>(
        `/api/enterprise/channels/${binding.id}/wechat_kf/accounts?tenant_id=${TENANT_ID}`,
      );
      setAccounts(result.accounts);
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Failed to load customer service accounts');
    } finally {
      setAccountsLoading(false);
    }
  }

  useEffect(() => {
    if (!callbackReady || binding.status !== 'active') {
      setAccounts([]);
      return;
    }
    void loadAccounts();
  }, [binding.id, binding.status, binding.config_revision, callbackReady]);

  async function selectAccount(openKfId: string) {
    setSaving(true);
    try {
      const updated = await api.post<ChannelBindingRead>(
        `/api/enterprise/channels/${binding.id}/wechat_kf/account`,
        { tenant_id: TENANT_ID, open_kfid: openKfId },
      );
      onChanged(updated);
      setSelectedAccount(
        updated.wechat_kf_accounts?.find((account) => account.open_kfid === openKfId) || {
          open_kfid: openKfId,
          name: '',
        },
      );
      await loadAccounts();
      notify.success('Customer service account bound');
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Failed to bind customer service account');
    } finally {
      setSaving(false);
    }
  }

  async function createAccount() {
    if (!accountName.trim()) {
      notify.error('Enter a customer service account name');
      return;
    }
    if (!avatarMediaId) {
      notify.error('Upload a customer service avatar first');
      return;
    }
    setSaving(true);
    try {
      const updated = await api.post<ChannelBindingRead>(
        `/api/enterprise/channels/${binding.id}/wechat_kf/accounts`,
        { tenant_id: TENANT_ID, name: accountName.trim(), media_id: avatarMediaId },
      );
      setAccountName('');
      setAvatarMediaId('');
      setAvatarName('');
      onChanged(updated);
      const created = updated.wechat_kf_accounts?.[updated.wechat_kf_accounts.length - 1];
      if (created) setSelectedAccount({ open_kfid: created.open_kfid, name: created.name });
      await loadAccounts();
      notify.success('Customer service account created and bound');
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Failed to create customer service account');
    } finally {
      setSaving(false);
    }
  }

  async function updateAccount(openKfId: string) {
    if (!editingAccountName.trim()) {
      notify.error('Enter a customer service account name');
      return;
    }
    setSaving(true);
    try {
      const updated = await api.patch<ChannelBindingRead>(
        `/api/enterprise/channels/${binding.id}/wechat_kf/account`,
        {
          tenant_id: TENANT_ID,
          open_kfid: openKfId,
          name: editingAccountName.trim(),
          ...(avatarMediaId ? { media_id: avatarMediaId } : {}),
        },
      );
      setEditingAccount(null);
      setEditingAccountName('');
      setAvatarMediaId('');
      setAvatarName('');
      onChanged(updated);
      await loadAccounts();
      notify.success('Customer service account updated');
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Failed to update customer service account');
    } finally {
      setSaving(false);
    }
  }

  async function deleteAccount(openKfId: string) {
    if (!window.confirm('Delete this WeChat Customer Service account? It will also be deleted from WeChat Customer Service.')) return;
    setSaving(true);
    try {
      const updated = await api.delete<ChannelBindingRead>(
        `/api/enterprise/channels/${binding.id}/wechat_kf/account/${encodeURIComponent(openKfId)}?tenant_id=${TENANT_ID}`,
      );
      onChanged(updated);
      await loadAccounts();
      setAccountLinks((current) => {
        const next = { ...current };
        delete next[openKfId];
        return next;
      });
      notify.success('Customer service account deleted');
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Failed to delete customer service account');
    } finally {
      setSaving(false);
    }
  }

  async function uploadAvatar(file: File) {
    if (!['image/jpeg', 'image/png'].includes(file.type)) {
      notify.error('Customer service avatars must be JPG or PNG');
      return;
    }
    if (file.size > 2 * 1024 * 1024) {
      notify.error('Customer service avatars cannot exceed 2 MB');
      return;
    }
    setAvatarUploading(true);
    try {
      const form = new FormData();
      form.append('file', file);
      const result = await api.postForm<{ media_id: string }>(
        `/api/enterprise/channels/${binding.id}/wechat_kf/avatar?tenant_id=${TENANT_ID}`,
        form,
      );
      setAvatarMediaId(result.media_id);
      setAvatarName(file.name);
      notify.success('Customer service avatar uploaded');
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Failed to upload customer service avatar');
    } finally {
      setAvatarUploading(false);
    }
  }

  return (
    <div className="flex flex-col gap-[14px] rounded-[10px] bg-[#fafbfc] p-[16px]">
      <div className="flex flex-col gap-[6px]">
        <span className="text-[12px] text-[#464c5e]">WeChat Customer Service Callback URL</span>
        <div className="flex flex-wrap items-center gap-[8px]">
          <code className="min-w-0 flex-1 break-all rounded-[8px] bg-white px-[10px] py-[8px] text-[11px] text-[#464c5e]">
            {callbackUrl}
          </code>
          <UIButton variant="outline" onClick={() => void copyCallbackUrl()} className={OUTLINE_BUTTON_CLASS}>
            Copy
          </UIButton>
        </div>
        <span className="text-[11px] leading-[1.6] text-[#858b9c]">
           Generate the callback configuration first, enter its URL, Token, and EncodingAESKey in WeChat Customer Service, then return to enter the Secret and account ID after creating the API.
        </span>
      </div>

      {!callbackReady && !callbackConfig && !configured ? (
        <div className="flex flex-col gap-[8px]">
          <label className="flex flex-col gap-[6px] text-[12px] text-[#464c5e]">
            Corp ID
            <Input
              value={values.corp_id || ''}
              onChange={(event) => setValues((current) => ({ ...current, corp_id: event.target.value }))}
              className="h-8 rounded-[10px] text-[12px]"
            />
          </label>
          <UIButton onClick={() => void prepareCallbackConfig()} disabled={saving} className={PRIMARY_BUTTON_CLASS}>
            {saving ? 'Generating' : 'Generate Callback Configuration'}
          </UIButton>
        </div>
      ) : credentialsSaved && !editing ? (
        <div className="flex flex-col gap-[10px] rounded-[8px] bg-white p-[12px]">
          <div className="flex flex-wrap items-center gap-[10px]">
            <span className="text-[12px] text-[#464c5e]">Secret saved</span>
            <span className="text-[12px] text-[#858b9c]">
              Select an existing customer service account or create a new one before business callbacks are accepted.
            </span>
            <UIButton
              variant="outline"
              onClick={() => setEditing(true)}
              className={OUTLINE_BUTTON_CLASS}
            >
              Reconfigure Secret
            </UIButton>
          </div>
          <div className="flex flex-wrap items-center gap-[8px]">
            <UIButton variant="outline" onClick={() => void loadAccounts()} disabled={accountsLoading} className={OUTLINE_BUTTON_CLASS}>
              {accountsLoading ? 'Loading' : 'Select Existing Account'}
            </UIButton>
            <Input
              value={accountName}
              placeholder="New customer service account name"
              onChange={(event) => setAccountName(event.target.value)}
              className="h-8 w-[180px] rounded-[10px] text-[12px]"
            />
            <label className="flex h-8 cursor-pointer items-center rounded-[10px] border border-[#e3e7f1] px-[12px] text-[12px] text-[#464c5e]">
              {avatarUploading ? 'Uploading' : avatarName || 'Upload customer service avatar'}
              <input
                type="file"
                accept="image/jpeg,image/png"
                className="hidden"
                disabled={avatarUploading}
                onChange={(event) => {
                  const file = event.target.files?.[0];
                  if (file) void uploadAvatar(file);
                  event.currentTarget.value = '';
                }}
              />
            </label>
            <UIButton onClick={() => void createAccount()} disabled={saving} className={PRIMARY_BUTTON_CLASS}>
              Create and Bind
            </UIButton>
          </div>
          {(binding.wechat_kf_accounts || []).length > 0 && (
            <div className="flex flex-col gap-[6px] rounded-[8px] bg-white p-[10px]">
              <span className="text-[11px] text-[#858b9c]">Bound customer service accounts</span>
              {binding.wechat_kf_accounts?.map((account) => (
                <div key={account.open_kfid} className="flex flex-col gap-2 rounded-[8px] border border-[#eef0f4] p-2 text-[12px] text-[#464c5e]">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span>{account.name || account.open_kfid}</span>
                    <span className="text-[#858b9c]">{account.agent_id || account.team_id || 'Bound'}</span>
                  </div>
                  <div className="flex flex-wrap items-center gap-2">
                    <UIButton
                      variant="outline"
                      onClick={() => void generateContactUrl(account.open_kfid, true)}
                      className="h-7 px-2 text-[11px]"
                    >
                      Scan to Use
                    </UIButton>
                    <UIButton
                      variant="outline"
                      onClick={() => void generateContactUrl(account.open_kfid, false)}
                      className="h-7 px-2 text-[11px]"
                    >
                      Share Link
                    </UIButton>
                    {accountLinks[account.open_kfid]?.qr && (
                      <img
                        src={accountLinks[account.open_kfid].qr}
                        alt="Customer service QR code"
                        className="size-[80px]"
                      />
                    )}
                    {accountLinks[account.open_kfid]?.url && (
                      <div className="flex min-w-0 flex-1 items-center gap-2">
                        <code className="min-w-0 flex-1 break-all text-[11px] text-[#858b9c]">
                          {accountLinks[account.open_kfid].url}
                        </code>
                        <UIButton
                          variant="outline"
                          onClick={() => void copyAccountLink(accountLinks[account.open_kfid].url)}
                          className="h-7 shrink-0 px-2 text-[11px]"
                        >
                          Copy
                        </UIButton>
                      </div>
                    )}
                  </div>
                </div>
              ))}
            </div>
          )}
          {accounts.length > 0 && (
            <div className="flex flex-col gap-[6px] rounded-[8px] bg-white p-[10px]">
              {accounts.map((account) => (
                <div key={account.open_kfid}>
                  <div className="flex items-center justify-between rounded-[6px] px-[8px] py-[6px] text-[12px] hover:bg-[#f4f5f8]">
                  <span>{account.name || account.open_kfid}</span>
                  <div className="flex items-center gap-[6px]">
                    <UIButton variant="outline" onClick={() => setAccountDetail(account.open_kfid)} className="h-7 px-2 text-[11px]">
                      Configuration Details
                    </UIButton>
                    <UIButton
                      variant="outline"
                      onClick={() => {
                        setEditingAccount(account.open_kfid);
                        setEditingAccountName(account.name);
                      }}
                      className="h-7 px-2 text-[11px]"
                    >
                      Edit
                    </UIButton>
                    <UIButton
                      variant="outline"
                      onClick={() => void deleteAccount(account.open_kfid)}
                      className="h-7 px-2 text-[11px] text-[#c62828]"
                    >
                      Delete
                    </UIButton>
                    <UIButton onClick={() => void selectAccount(account.open_kfid)} className="h-7 px-2 text-[11px]">
                      Select
                    </UIButton>
                  </div>
                  </div>
                {accountDetail === account.open_kfid && (
                  <div className="mt-1 rounded-[8px] bg-white p-[10px] text-[12px] text-[#464c5e]">
                    <div>Customer service account ID: {account.open_kfid}</div>
                    <div>Linked channel: {account.bound_binding_id || 'Not linked'}</div>
                    <div>Linked digital employee: {account.bound_agent_id || 'Not linked'}</div>
                    <div>Linked team: {account.bound_team_id || 'Not linked'}</div>
                    <UIButton
                      variant="outline"
                      onClick={() => setAccountDetail(null)}
                      className="mt-2 h-7 px-2 text-[11px]"
                    >
                      Close
                    </UIButton>
                  </div>
                )}
                {editingAccount === account.open_kfid && (
                  <div className="flex flex-wrap items-center gap-2 rounded-[8px] bg-white p-2">
                    <Input
                      value={editingAccountName}
                      placeholder="Customer service account name"
                      onChange={(event) => setEditingAccountName(event.target.value)}
                      className="h-8 w-[180px] rounded-[10px] text-[12px]"
                    />
                    <label className="flex h-8 cursor-pointer items-center rounded-[10px] border border-[#e3e7f1] px-[12px] text-[12px] text-[#464c5e]">
                      {avatarUploading ? 'Uploading' : avatarName || 'Change avatar (optional)'}
                      <input
                        type="file"
                        accept="image/jpeg,image/png"
                        className="hidden"
                        disabled={avatarUploading}
                        onChange={(event) => {
                          const file = event.target.files?.[0];
                          if (file) void uploadAvatar(file);
                          event.currentTarget.value = '';
                        }}
                      />
                    </label>
                    <UIButton onClick={() => void updateAccount(account.open_kfid)} disabled={saving} className="h-7 px-2 text-[11px]">
                      Save
                    </UIButton>
                    <UIButton variant="outline" onClick={() => setEditingAccount(null)} className="h-7 px-2 text-[11px]">
                      Cancel
                    </UIButton>
                  </div>
                )}
                </div>
              ))}
            </div>
          )}
        </div>
      ) : configured && !editing ? (
        <div className="flex flex-col gap-[10px]">
          <div className="flex flex-wrap items-center gap-[10px]">
            <span className="text-[12px] text-[#464c5e]">Linked customer service accounts: {binding.wechat_kf_accounts?.length || 0}</span>
            <span className="text-[12px] text-[#858b9c]">Enterprise ID: {binding.corp_id}</span>
            <UIButton
              variant="outline"
              onClick={() => {
                setValues({ corp_id: binding.corp_id || '' });
                setEditing(true);
              }}
              className={OUTLINE_BUTTON_CLASS}
            >
              Reconfigure
            </UIButton>
          </div>
          {binding.wechat_kf_accounts?.map((account) => {
            const link = accountLinks[account.open_kfid];
            return <div key={account.open_kfid} className="flex flex-wrap items-center gap-2 rounded-[8px] bg-white p-2 text-[12px]">
              <span>{account.name || account.open_kfid}</span>
              <UIButton variant="outline" onClick={() => void generateContactUrl(account.open_kfid, true)} className="h-7 px-2 text-[11px]">Scan to Use</UIButton>
              <UIButton variant="outline" onClick={() => void generateContactUrl(account.open_kfid, false)} className="h-7 px-2 text-[11px]">Share Link</UIButton>
              {link && <><img src={link.qr} alt="Customer service QR code" className="size-[80px]" /><code className="break-all">{link.url}</code></>}
            </div>;
          })}
        </div>
      ) : (
        <>
          {callbackConfig && (
            <div className="flex flex-col gap-[6px] rounded-[8px] bg-[#fff8e8] p-[10px] text-[11px] text-[#6f4500]">
              <span>Enter the following Token and EncodingAESKey in WeChat Customer Service to create the API:</span>
              <code className="break-all">Token: {callbackConfig.token}</code>
              <code className="break-all">EncodingAESKey: {callbackConfig.aesKey}</code>
            </div>
          )}
          {callbackReady && !configured && (
            <span className="text-[11px] text-[#858b9c]">The callback is ready. Enter the Secret from WeChat Customer Service, then select an existing account or create a new one.</span>
          )}
          {fields.map((field) => (
            <label key={field.key} className="flex flex-col gap-[6px] text-[12px] text-[#464c5e]">
              {field.label}
              <Input
                type={field.secret ? 'password' : 'text'}
                value={values[field.key] || ''}
                placeholder={field.placeholder || ''}
                autoComplete="off"
                onChange={(event) =>
                  setValues((current) => ({ ...current, [field.key]: event.target.value }))
                }
                className="h-8 rounded-[10px] text-[12px]"
              />
            </label>
          ))}
          <div className="flex justify-end gap-[8px]">
            {configured && (
              <UIButton variant="outline" onClick={() => setEditing(false)} className={OUTLINE_BUTTON_CLASS}>
                Cancel
              </UIButton>
            )}
            <UIButton onClick={() => void save()} disabled={saving} className={PRIMARY_BUTTON_CLASS}>
              {saving ? 'Verifying' : 'Save and Verify'}
            </UIButton>
          </div>
        </>
      )}
    </div>
  );
}
