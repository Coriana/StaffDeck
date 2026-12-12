import { useState } from 'react';
import { notify } from '@/components/ui/app-toast';

import { Input } from '@/components/ui';
import { Button as UIButton } from '@/components/ui/button';
import { api, TENANT_ID } from '../../api/client';
import type { ChannelBindingRead } from '../../types';
import { StatusBadge } from '../scheduled-tasks/StatusBadge';

const PRIMARY_BUTTON_CLASS =
  'h-8 gap-1 rounded-[10px] bg-[#18181a] px-5 text-[12px] font-normal text-white hover:bg-[#303030]';
const OUTLINE_BUTTON_CLASS =
  'h-8 gap-1 rounded-[10px] border-[#e3e7f1] px-5 text-[12px] font-normal text-[#464c5e] hover:bg-[#f6f6f6] hover:text-[#18181a]';

export default function DingTalkSetup({
  binding,
  onChanged,
}: {
  binding: ChannelBindingRead;
  onChanged: (updated: ChannelBindingRead) => void;
}) {
  const configuredClientId = binding.client_id || String(binding.config_json?.client_id || '');
  const [editing, setEditing] = useState(!configuredClientId);
  const [clientId, setClientId] = useState(configuredClientId);
  const [clientSecret, setClientSecret] = useState('');
  const [saving, setSaving] = useState(false);

  async function save() {
    if (!clientId.trim() || !clientSecret.trim()) {
      notify.error('Please complete all credential fields');
      return;
    }
    setSaving(true);
    try {
      const updated = await api.post<ChannelBindingRead>(
        `/api/enterprise/channels/${binding.id}/dingtalk/credentials`,
        { tenant_id: TENANT_ID, client_id: clientId.trim(), client_secret: clientSecret.trim() },
      );
      setClientSecret('');
      setEditing(false);
      onChanged(updated);
      notify.success('Saved');
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Failed to save credentials');
    } finally {
      setSaving(false);
    }
  }

  if (configuredClientId && !editing) {
    return (
      <div className="flex flex-wrap items-center gap-[10px] rounded-[10px] bg-[#fafbfc] p-[16px]">
        <span className="text-[12px] text-[#464c5e]">Credentials configured</span>
        <span className="text-[12px] text-[#858b9c]">Client ID: {configuredClientId}</span>
        <StatusBadge tone={binding.connected ? 'green' : 'gray'}>
          {binding.connected ? 'Connected' : 'Disconnected'}
        </StatusBadge>
        <UIButton
          variant="outline"
          onClick={() => { setClientSecret(''); setEditing(true); }}
          className={OUTLINE_BUTTON_CLASS}
        >
          Rotate Secret
        </UIButton>
      </div>
    );
  }

  return (
    <div className="flex flex-col gap-[12px] rounded-[10px] bg-[#fafbfc] p-[16px]">
      <span className="text-[12px] leading-[1.6] text-[#858b9c]">
        Credential path: DingTalk Open Platform → Internal Enterprise App → Bot → Stream mode.
      </span>
      <label className="flex flex-col gap-[6px] text-[12px] text-[#464c5e]">
        Client ID
        <Input value={clientId} disabled={Boolean(configuredClientId)} autoComplete="off" onChange={(e) => setClientId(e.target.value)} className="h-8 rounded-[10px] text-[12px]" />
      </label>
      <label className="flex flex-col gap-[6px] text-[12px] text-[#464c5e]">
        Client Secret
        <Input type="password" value={clientSecret} autoComplete="off" onChange={(e) => setClientSecret(e.target.value)} className="h-8 rounded-[10px] text-[12px]" />
      </label>
      <div className="flex justify-end gap-[8px]">
        {configuredClientId && <UIButton variant="outline" onClick={() => setEditing(false)} className={OUTLINE_BUTTON_CLASS}>Cancel</UIButton>}
        <UIButton onClick={() => void save()} disabled={saving} className={PRIMARY_BUTTON_CLASS}>Save</UIButton>
      </div>
    </div>
  );
}
