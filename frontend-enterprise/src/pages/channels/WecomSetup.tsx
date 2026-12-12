import { useState } from 'react';
import { notify } from '@/components/ui/app-toast';

import { Input } from '@/components/ui';
import { Button as UIButton } from '@/components/ui/button';

import { api, TENANT_ID } from '../../api/client';
import type { ChannelBindingRead, ChannelCredentialFieldRead, ChannelMetaRead } from '../../types';
import { StatusBadge } from '../scheduled-tasks/StatusBadge';

const PRIMARY_BUTTON_CLASS =
  'h-8 gap-1 rounded-[10px] bg-[#18181a] px-5 text-[12px] font-normal text-white hover:bg-[#303030]';
const OUTLINE_BUTTON_CLASS =
  'h-8 gap-1 rounded-[10px] border-[#e3e7f1] px-5 text-[12px] font-normal text-[#464c5e] hover:bg-[#f6f6f6] hover:text-[#18181a]';

const DEFAULT_FIELDS: ChannelCredentialFieldRead[] = [
  { key: 'bot_id', label: 'Bot ID' },
  { key: 'secret', label: 'Bot Secret', secret: true },
  { key: 'corp_id', label: 'Corp ID' },
];

export default function WecomSetup({
  binding,
  meta,
  onChanged,
}: {
  binding: ChannelBindingRead;
  meta?: ChannelMetaRead;
  onChanged: (updated: ChannelBindingRead) => void;
}) {
  const fields = meta?.credential_fields?.length ? meta.credential_fields : DEFAULT_FIELDS;
  // Read bot_id from the top-level DTO; config_json is private.
  const configuredBotId =
    (typeof binding.bot_id === 'string' && binding.bot_id) ||
    (typeof binding.config_json?.bot_id === 'string' ? binding.config_json.bot_id : '');
  const configuredCorpId =
    (typeof binding.corp_id === 'string' && binding.corp_id) ||
    (typeof binding.config_json?.corp_id === 'string' ? binding.config_json.corp_id : '');
  const [editing, setEditing] = useState(!configuredBotId);
  const [values, setValues] = useState<Record<string, string>>({});
  const [saving, setSaving] = useState(false);

  async function save() {
    const incomplete = fields.some(
      (field) => !field.optional && !String(values[field.key] || '').trim(),
    );
    if (incomplete) {
      notify.error('Please complete all credential fields');
      return;
    }
    setSaving(true);
    try {
      const payload: Record<string, string> = { tenant_id: TENANT_ID };
      fields.forEach((field) => {
        const value = String(values[field.key] || '').trim();
        if (value) payload[field.key] = value;
      });
      const updated = await api.post<ChannelBindingRead>(
        `/api/enterprise/channels/${binding.id}/wecom/credentials`,
        payload,
      );
      notify.success('Saved');
      setValues({});
      setEditing(false);
      onChanged(updated);
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Failed to save credentials');
    } finally {
      setSaving(false);
    }
  }

  if (configuredBotId && !editing) {
    return (
      <div className="flex flex-wrap items-center gap-[10px] rounded-[10px] bg-[#fafbfc] p-[16px]">
        <span className="text-[12px] text-[#464c5e]">Credentials configured</span>
        <span className="text-[12px] text-[#858b9c]">bot_id: {configuredBotId}</span>
        {configuredCorpId && (
          <span className="text-[12px] text-[#858b9c]">{`Corp ID: ${configuredCorpId}`}</span>
        )}
        <StatusBadge tone={binding.connected ? 'green' : 'gray'}>
          {binding.connected ? 'Connected' : 'Disconnected'}
        </StatusBadge>
        <UIButton
          variant="outline"
          onClick={() => {
            setValues({
              bot_id: configuredBotId,
              ...(configuredCorpId ? { corp_id: configuredCorpId } : {}),
            });
            setEditing(true);
          }}
          className={OUTLINE_BUTTON_CLASS}
        >
          Reconfigure
        </UIButton>
      </div>
    );
  }

  return (
    <div className="flex flex-col gap-[12px] rounded-[10px] bg-[#fafbfc] p-[16px]">
      <span className="text-[12px] leading-[1.6] text-[#858b9c]">
        Get credentials: WeCom admin console → Bot.
      </span>
      {fields.map((field) => (
        <label key={field.key} className="flex flex-col gap-[6px] text-[12px] text-[#464c5e]">
          {field.label}
          <Input
            type={field.secret ? 'password' : 'text'}
            value={values[field.key] || ''}
            placeholder={field.placeholder || ''}
            autoComplete="off"
            onChange={(event) =>
              setValues((prev) => ({ ...prev, [field.key]: event.target.value }))
            }
            className="h-8 rounded-[10px] text-[12px]"
          />
          {field.key === 'corp_id' && (
            <span className="text-[11px] leading-[1.5] text-[#a0a6b8]">
              Required for enterprise identity isolation. It cannot be changed on the existing binding once activated.
            </span>
          )}
        </label>
      ))}
      <div className="flex justify-end gap-[8px]">
        {configuredBotId && (
          <UIButton
            variant="outline"
            onClick={() => setEditing(false)}
            className={OUTLINE_BUTTON_CLASS}
          >
            Cancel
          </UIButton>
        )}
        <UIButton onClick={() => void save()} disabled={saving} className={PRIMARY_BUTTON_CLASS}>
          Save
        </UIButton>
      </div>
    </div>
  );
}
