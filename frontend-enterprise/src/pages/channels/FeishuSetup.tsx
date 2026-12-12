import { useState } from 'react';
import { notify } from '@/components/ui/app-toast';

import { Input } from '@/components/ui';
import { Button as UIButton } from '@/components/ui/button';
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip';

import { api, TENANT_ID } from '../../api/client';
import { InfoCircleOutlined } from '../../icons';
import type { ChannelBindingRead } from '../../types';
import { StatusBadge } from '../scheduled-tasks/StatusBadge';

const PRIMARY_BUTTON_CLASS =
  'h-8 gap-1 rounded-[10px] bg-[#18181a] px-5 text-[12px] font-normal text-white hover:bg-[#303030]';
const OUTLINE_BUTTON_CLASS =
  'h-8 gap-1 rounded-[10px] border-[#e3e7f1] px-5 text-[12px] font-normal text-[#464c5e] hover:bg-[#f6f6f6] hover:text-[#18181a]';

const REQUIRED_PERMISSIONS = [
  'Get basic directory information (contact:contact.base:readonly)',
  'Get basic user information (contact:user.base:readonly)',
  'Get user IDs by phone number or email (contact:user.id:readonly)',
  'Get messages in groups where other bots and users mention the current bot (im:message.group_at_msg.include_bot:readonly)',
  'Get messages where users mention the bot in groups (im:message.group_at_msg:readonly)',
  'Get all messages in groups (sensitive permission) (im:message.group_msg)',
  'Get messages sent by users and bots in groups (im:message.group_msg.include_bot:read)',
  'Read direct messages sent by users to the bot (im:message.p2p_msg:readonly)',
  'Read message reactions (im:message.reactions:read)',
  'Add and remove message reactions (im:message.reactions:write_only)',
  'Get direct and group messages (im:message:readonly)',
  'Send messages as the application (im:message:send_as_bot)',
];

const REMOVABLE_PERMISSIONS = [
  'Tasks - Data scope for people selectable when creating or updating tasks and task lists',
  'Mail - Data scope for user mailbox administration',
  'Mail - Data scope for email content',
  'Feishu People (Enterprise) - Employee data scope',
  'Feishu People (Enterprise) - Pre-hire data scope',
  'Minutes - Basic meeting-minutes data scope',
];

function FeishuPermissionHint() {
  return (
    <div className="rounded-[10px] border border-[#e8edf5] bg-white p-[12px] text-[12px] text-[#464c5e]">
      <div className="flex items-start gap-[8px]">
        <div className="mt-[1px] flex h-4 w-4 items-center justify-center text-[#8b93a7]">
          <TooltipProvider delayDuration={120}>
            <Tooltip>
              <TooltipTrigger asChild>
                <button
                  type="button"
                  aria-label="View Feishu permission guidance"
                  className="flex h-4 w-4 items-center justify-center rounded-full text-[#8b93a7] transition-colors hover:text-[#18181a]"
                >
                  <InfoCircleOutlined className="h-4 w-4" />
                </button>
              </TooltipTrigger>
              <TooltipContent side="top" align="start" className="max-w-[340px]">
                This Feishu integration needs basic directory information, bot messaging, and reaction capabilities. Other permissions are generally unnecessary, especially permissions for tasks, mail, people, and meeting minutes.
              </TooltipContent>
            </Tooltip>
          </TooltipProvider>
        </div>
        <div className="min-w-0 flex-1 leading-[1.6] text-[#596174]">
          <span className="text-[#18181a]">We recommend keeping only the minimum permission set.</span> The permissions below are required for the initial version. Most others can be removed.
        </div>
      </div>
      <div className="mt-[10px] grid gap-[8px] md:grid-cols-2">
        <div>
          <div className="mb-[4px] text-[11px] font-medium text-[#8b93a7]">Required permissions</div>
          <div className="flex flex-wrap gap-[6px]">
            {REQUIRED_PERMISSIONS.map((item) => (
              <span key={item} className="rounded-full bg-[#eef4ff] px-[8px] py-[2px] text-[#3f5fb8]">
                {item}
              </span>
            ))}
          </div>
        </div>
        <div>
          <div className="mb-[4px] text-[11px] font-medium text-[#8b93a7]">Usually removable</div>
          <div className="flex flex-wrap gap-[6px]">
            {REMOVABLE_PERMISSIONS.map((item) => (
              <span key={item} className="rounded-full bg-[#f4f6fa] px-[8px] py-[2px] text-[#667085]">
                {item}
              </span>
            ))}
          </div>
        </div>
      </div>
    </div>
  );
}

export default function FeishuSetup({
  binding,
  onChanged,
}: {
  binding: ChannelBindingRead;
  onChanged: (updated: ChannelBindingRead) => void;
}) {
  const configuredAppId = binding.app_id || '';
  const [editing, setEditing] = useState(!configuredAppId);
  const [appId, setAppId] = useState(configuredAppId);
  const [appSecret, setAppSecret] = useState('');
  const [saving, setSaving] = useState(false);

  async function save() {
    if (!appId.trim() || !appSecret.trim()) {
      notify.error('Please complete all credential fields');
      return;
    }
    setSaving(true);
    try {
      const updated = await api.post<ChannelBindingRead>(
        `/api/enterprise/channels/${binding.id}/feishu/credentials`,
        {
          tenant_id: TENANT_ID,
          app_id: appId.trim(),
          app_secret: appSecret.trim(),
        },
      );
      setAppSecret('');
      setEditing(false);
      onChanged(updated);
      notify.success('Saved');
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Failed to save credentials');
    } finally {
      setSaving(false);
    }
  }

  if (configuredAppId && !editing) {
    return (
      <div className="flex flex-col gap-[10px] rounded-[10px] bg-[#fafbfc] p-[16px]">
        <div className="flex flex-wrap items-center gap-[10px]">
          <span className="text-[12px] text-[#464c5e]">Credentials configured</span>
          <span className="text-[12px] text-[#858b9c]">App ID: {configuredAppId}</span>
          {binding.bot_name && (
            <span className="text-[12px] text-[#858b9c]">Bot: {binding.bot_name}</span>
          )}
          {binding.provider_tenant_key && (
            <span className="text-[12px] text-[#858b9c]">
              Tenant: {binding.provider_tenant_key}
            </span>
          )}
          <StatusBadge tone={binding.connected ? 'green' : 'gray'}>
            {binding.connected ? 'Connected' : 'Disconnected'}
          </StatusBadge>
          <UIButton
            variant="outline"
            onClick={() => {
              setAppId(configuredAppId);
              setAppSecret('');
              setEditing(true);
            }}
            className={OUTLINE_BUTTON_CLASS}
          >
            Rotate Secret
          </UIButton>
        </div>
        <div className="rounded-[8px] bg-[#f4f6fa] px-[12px] py-[8px] text-[11px] leading-[1.6] text-[#667085]">
          The conversation streams live execution cards for SOP matching, steps, tools, and knowledge retrieval, then keeps the final state. Use the environment variable <code className="rounded bg-[#e8edf5] px-[3px] py-[1px] text-[#3f5fb8]">channel_feishu_trace_enabled</code> to disable it.
        </div>
      </div>
    );
  }

  return (
    <div className="flex flex-col gap-[12px] rounded-[10px] bg-[#fafbfc] p-[16px]">
      <FeishuPermissionHint />
      <label className="flex flex-col gap-[6px] text-[12px] text-[#464c5e]">
        App ID
        <Input
          type="text"
          value={appId}
          disabled={Boolean(configuredAppId)}
          autoComplete="off"
          data-1p-ignore="true"
          data-lpignore="true"
          onChange={(event) => setAppId(event.target.value)}
          className="h-8 rounded-[10px] text-[12px]"
        />
      </label>
      <label className="flex flex-col gap-[6px] text-[12px] text-[#464c5e]">
        App Secret
        <Input
          type="password"
          value={appSecret}
          autoComplete="off"
          name="feishu-app-secret-no-password-manager"
          data-1p-ignore="true"
          data-lpignore="true"
          onChange={(event) => setAppSecret(event.target.value)}
          className="h-8 rounded-[10px] text-[12px]"
        />
      </label>
      <div className="flex justify-end gap-[8px]">
        {configuredAppId && (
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
