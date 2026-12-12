import { useEffect, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { notify } from '@/components/ui/app-toast';

import AppHeader from '@/components/AppHeader';
import { ConfirmDialog } from '@/components/ConfirmDialog';
import { DataTable, type DataTableColumn } from '@/components/DataTable';
import SearchableSelect from '@/components/SearchableSelect';
import {
  Checkbox,
  Dialog,
  DialogContent,
  DialogTitle,
  Input,
  RadioGroup,
  RadioGroupItem,
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
  Switch,
} from '@/components/ui';
import { Button as UIButton } from '@/components/ui/button';

import { api, TENANT_ID } from '../api/client';

const _CHANNEL_LABELS: Record<string, string> = { feishu: 'Feishu', dingtalk: 'DingTalk', wecom: 'WeCom', wechat: 'WeChat', web: 'web console' };
// Direct handoff notifications are supported by Feishu and WeCom. Other adapters reply in the current chat.
const HANDOFF_NOTIFY_CHANNELS = new Set(['feishu', 'wecom']);
import IconAdd from '../assets/icons/add.svg?react';
import IconAlignJustify from '../assets/icons/align-justify.svg?react';
import IconChat from '../assets/icons/chat.svg?react';
import IconChevronDown from '../assets/icons/chevron-down.svg?react';
import IconAccount from '../assets/icons/sys-accounts.svg?react';
import IconWarningFill from '../assets/icons/warning-fill.svg?react';
import type { EnterpriseAuthUser } from '../auth';
import { canManageEmployeeAgent, employeeDisplayName } from '../employee';
import { getClientTimeZone, parseBackendDateTime } from '@/lib/timezone';
import { cn } from '@/lib/utils';
import { copyTextToClipboard } from '@/lib/clipboard';
import type {
  AgentProfileRead,
  ChannelBindingRead,
  ChannelBindCodeRead,
  ChannelConversationMessageRead,
  ChannelConversationAttachment,
  ChannelConversationRead,
  ChannelDeliveryDay,
  ChannelDeliveryDayPage,
  ChannelDeliveryRead,
  ChannelIdentityBindingRead,
  ChannelMetaRead,
  PagedResponse,
  TeamRead,
} from '../types';
import { formatHandoffAssigneeValue, parseHandoffAssigneeValue } from '../lib/handoff-assignee';
import { feishuAppIdFromIdentityScope } from '../lib/identity-scope';
import WechatSetup from './channels/WechatSetup';
import WecomSetup from './channels/WecomSetup';
import FeishuSetup from './channels/FeishuSetup';
import DingTalkSetup from './channels/DingTalkSetup';
import WechatKfSetup from './channels/WechatKfSetup';
import BindingManagers from './channels/BindingManagers';
import {
  canDeleteBinding,
  canManageBinding,
  getChannelPresentation,
  ROLE_LABEL,
} from './channelPresentation';
import { StatusBadge } from './scheduled-tasks/StatusBadge';
import { formatTime, type BadgeTone } from './scheduled-tasks/shared';

const PRIMARY_BUTTON_CLASS =
  'h-8 gap-1 rounded-[10px] bg-[#18181a] px-5 text-[12px] font-normal text-white hover:bg-[#303030]';
const OUTLINE_BUTTON_CLASS =
  'h-8 gap-1 rounded-[10px] border-[#e3e7f1] px-5 text-[12px] font-normal text-[#464c5e] hover:bg-[#f6f6f6] hover:text-[#18181a]';

const BINDING_STATUS_BADGE: Record<string, { tone: BadgeTone; text: string }> = {
  pending: { tone: 'blue', text: 'Pending Scan' },
  active: { tone: 'green', text: 'Connected' },
  expired: { tone: 'red', text: 'Expired' },
  disabled: { tone: 'gray', text: 'Disabled' },
};

const DELIVERY_STATUS_BADGE: Record<string, { tone: BadgeTone; text: string }> = {
  delivered: { tone: 'green', text: 'Delivered' },
  failed: { tone: 'red', text: 'Delivery Failed' },
  pending: { tone: 'blue', text: 'Pending' },
  sending: { tone: 'orange', text: 'Delivering' },
};

const DELIVERY_KIND_LABEL: Record<string, string> = {
  reply: 'Reply',
  error_notice: 'Error Notice',
  reaction_add: 'Receipt reaction',
  reaction_remove: 'Receipt cleanup',
};

const CHANNEL_COMMANDS: Array<{ command: string; description: string }> = [
  { command: '/list', description: 'List dispatchable employees' },
  { command: '/switch <employee> or /<employee>', description: 'Switch current employee' },
  { command: '/current', description: 'Show current employee' },
  { command: '/help', description: 'Show command help' },
];

const BINDING_NAME_MAX_LENGTH = 50;

// Default to the channel name plus YYYYMMDDHHMM.
function defaultBindingName(channelLabel: string): string {
  const now = new Date();
  const pad = (value: number) => String(value).padStart(2, '0');
  const stamp = `${now.getFullYear()}${pad(now.getMonth() + 1)}${pad(now.getDate())}${pad(now.getHours())}${pad(now.getMinutes())}`;
  return `${channelLabel}${stamp}`;
}

function messageDisplay(
  msg: ChannelConversationMessageRead,
  conversation: ChannelConversationRead,
  userLabel: string,
): { label: string; content: string } {
  if (msg.role === 'user') {
    if (conversation.is_group) {
      const match = msg.content.match(/^\[Sender:\s*([^\]]+)\]\n?/);
      if (match) return { label: match[1], content: msg.content.slice(match[0].length) };
    }
    return { label: userLabel, content: msg.content };
  }
  if (msg.role === 'assistant') {
    return { label: conversation.agent_name || 'Employee', content: msg.content };
  }
  return { label: msg.role, content: msg.content };
}

function ChannelAttachmentView({
  attachment,
  bindingId,
  sessionId,
  messageId,
}: {
  attachment: ChannelConversationAttachment;
  bindingId: string;
  sessionId: string;
  messageId: string;
}) {
  const [url, setUrl] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const path = `/api/enterprise/channels/${bindingId}/conversations/${sessionId}/messages/${messageId}/attachments/${attachment.id}?tenant_id=${TENANT_ID}`;

  useEffect(() => {
    if (attachment.kind !== 'image') return;
    let disposed = false;
    let objectUrl: string | null = null;
    setLoading(true);
    void api.blob(path).then((blob) => {
      objectUrl = URL.createObjectURL(blob);
      if (!disposed) setUrl(objectUrl);
      else URL.revokeObjectURL(objectUrl);
    }).catch(() => {
      if (!disposed) setUrl(null);
    }).finally(() => {
      if (!disposed) setLoading(false);
    });
    return () => {
      disposed = true;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [attachment.id, attachment.kind, path]);

  if (attachment.kind === 'image') {
    return url ? (
      <img src={url} alt={attachment.filename} className="max-h-[220px] max-w-[320px] rounded-[8px] object-contain" />
    ) : <span className="text-[12px] text-[#858b9c]">{loading ? 'Loading image...' : 'Image unavailable'}</span>;
  }
  return (
    <button
      type="button"
      className="text-left text-[12px] text-[#3b63c8] underline"
      onClick={() => void api.blob(path).then((blob) => {
        const objectUrl = URL.createObjectURL(blob);
        const link = document.createElement('a');
        link.href = objectUrl;
        link.download = attachment.filename;
        link.style.display = 'none';
        document.body.appendChild(link);
        link.click();
        link.remove();
        window.setTimeout(() => URL.revokeObjectURL(objectUrl), 1_000);
      })}
    >
      {attachment.filename}
    </button>
  );
}

function isSessionRecovering(binding: ChannelBindingRead): boolean {
  return (
    !binding.connected &&
    binding.status !== 'expired' &&
    Boolean(binding.session_expired ?? binding.config_json?.session_expired)
  );
}

function attentionText(item: ChannelBindingRead): string {
  if (item.status === 'expired') {
    return item.channel === 'wechat'
      ? 'Token expired. Please scan the QR code again'
      : 'Disconnected. Check credentials or network';
  }
  if (isSessionRecovering(item)) return 'Session recovery in progress. Retrying automatically';
  return 'Disconnected. Check credentials or network';
}

function formatDay(value: string): string {
  const date = parseBackendDateTime(value);
  if (Number.isNaN(date.getTime())) return '-';
  return date.toLocaleDateString('en-US', { timeZone: getClientTimeZone() });
}

function groupByDay<T>(
  items: T[],
  getTime: (item: T) => string,
): Array<{ day: string; items: T[] }> {
  const groups: Array<{ day: string; items: T[] }> = [];
  items.forEach((item) => {
    const day = formatDay(getTime(item));
    const last = groups[groups.length - 1];
    if (last && last.day === day) {
      last.items.push(item);
    } else {
      groups.push({ day, items: [item] });
    }
  });
  return groups;
}

export default function ChannelsPage({
  currentUser,
  onLogout,
}: {
  currentUser?: EnterpriseAuthUser;
  onLogout?: () => void;
} = {}) {
  const [bindings, setBindings] = useState<ChannelBindingRead[]>([]);
  const [loading, setLoading] = useState(false);
  const [selectedId, setSelectedId] = useState('');
  const [deliveriesLoading, setDeliveriesLoading] = useState(false);
  const [deliveryDays, setDeliveryDays] = useState<ChannelDeliveryDay[]>([]);
  const [deliveryTotalDays, setDeliveryTotalDays] = useState(0);
  const [expandedDays, setExpandedDays] = useState<Set<string>>(new Set());
  const [conversations, setConversations] = useState<ChannelConversationRead[]>([]);
  const [conversationsTotal, setConversationsTotal] = useState(0);
  const [conversationsLoading, setConversationsLoading] = useState(false);
  const [activeConversation, setActiveConversation] = useState<ChannelConversationRead | null>(null);
  const [messages, setMessages] = useState<ChannelConversationMessageRead[]>([]);
  const [messagesLoading, setMessagesLoading] = useState(false);
  const [channelMetas, setChannelMetas] = useState<ChannelMetaRead[]>([]);
  const [metasLoaded, setMetasLoaded] = useState(false);
  const [createOpen, setCreateOpen] = useState(false);
  const [createStep, setCreateStep] = useState<'channel' | 'name' | 'agent'>('channel');
  const [createChannel, setCreateChannel] = useState('wechat');
  const [createName, setCreateName] = useState('');
  const [createTarget, setCreateTarget] = useState<'agent' | 'team'>('agent');
  const [createAgentId, setCreateAgentId] = useState('');
  const [createTeamId, setCreateTeamId] = useState('');
  const [teams, setTeams] = useState<TeamRead[]>([]);
  const [teamsLoading, setTeamsLoading] = useState(false);
  const [creating, setCreating] = useState(false);
  const [renameOpen, setRenameOpen] = useState(false);
  const [renameTargetId, setRenameTargetId] = useState('');
  const [renameValue, setRenameValue] = useState('');
  const [renaming, setRenaming] = useState(false);
  const [unbindOpen, setUnbindOpen] = useState(false);
  const [unbinding, setUnbinding] = useState(false);
  const [togglingStatus, setTogglingStatus] = useState(false);
  const [agentEditing, setAgentEditing] = useState(false);
  const [agentCandidates, setAgentCandidates] = useState<AgentProfileRead[]>([]);
  const [candidatesLoading, setCandidatesLoading] = useState(false);
  const [selectedAgentIds, setSelectedAgentIds] = useState<Set<string>>(new Set());
  const [defaultAgentId, setDefaultAgentId] = useState('');
  const [savingAgents, setSavingAgents] = useState(false);
  const [autoRouteSaving, setAutoRouteSaving] = useState(false);
  const [tenantUsers, setTenantUsers] = useState<Array<{ id: string; username: string; display_name?: string; source?: string; channel_identities?: Array<{ channel: string; display_name?: string; external_user_id?: string; external_account_scope?: string }> }>>([]);
  const [handoffAssigneeSaving, setHandoffAssigneeSaving] = useState(false);
  const [bindCode, setBindCode] = useState<ChannelBindCodeRead | null>(null);
  const [bindCodeOpen, setBindCodeOpen] = useState(false);
  const [bindCodeLoading, setBindCodeLoading] = useState(false);
  const [bindCodeRemain, setBindCodeRemain] = useState(0);
  const [bindCodeTargetName, setBindCodeTargetName] = useState('');
  const [bindCodeTargetUserId, setBindCodeTargetUserId] = useState<string | undefined>();
  const [identityInviteUserId, setIdentityInviteUserId] = useState('');
  const [identityBindings, setIdentityBindings] = useState<ChannelIdentityBindingRead[]>([]);
  const [unbindIdentityTarget, setUnbindIdentityTarget] =
    useState<ChannelIdentityBindingRead | null>(null);
  const [unbindingIdentity, setUnbindingIdentity] = useState(false);

  const binding = bindings.find((item) => item.id === selectedId) || null;
  const navigate = useNavigate();
  // A user can link multiple Feishu apps; each channel account has its own scope.
  const channelIdentities = identityBindings.filter(
    (item) =>
      item.channel === binding?.channel &&
      (item.external_account_scope || '') === (binding?.identity_scope_key || ''),
  );
  const bindingScope = binding?.identity_scope_key || '';
  // Only internal members count for invitation status.
  // Exclude automatically created customer identities and the current user.
  // The current user manages their own link above.
  const identityBoundInternalUserIds = new Set(
    tenantUsers
      .filter(
        (user) =>
          (!user.source || ['web', 'base_identity'].includes(user.source)) &&
          user.channel_identities?.some(
            (identity) =>
              identity.channel === binding?.channel &&
              (identity.external_account_scope || '') === bindingScope,
          ),
      )
      .map((user) => user.id),
  );
  const identityBoundUsers = tenantUsers.filter(
    (user) => identityBoundInternalUserIds.has(user.id) && user.id !== currentUser?.id,
  );
  const identityUnboundUsers = tenantUsers.filter(
    (user) =>
      (!user.source || ['web', 'base_identity'].includes(user.source)) &&
      user.id !== currentUser?.id &&
      !identityBoundInternalUserIds.has(user.id),
  );
  const bindCodeChannelName = binding
    ? channelName(binding.channel)
    : getChannelPresentation(createChannel).name;
  const selectedIdRef = useRef('');

  useEffect(() => {
    selectedIdRef.current = selectedId;
  }, [selectedId]);

  function ifStale(snapshot: string): boolean {
    return snapshot !== selectedIdRef.current;
  }

  async function loadTenantUsers() {
    try {
      const rows = await api.get<Array<{ id: string; username: string; display_name?: string; source?: string; channel_identities?: Array<{ channel: string; display_name?: string; external_user_id?: string; external_account_scope?: string }> }>>(
        `/api/auth/users?tenant_id=${TENANT_ID}&include_channel=true`,
      );
      setTenantUsers(rows);
    } catch {
      setTenantUsers([]);
    }
  }

  useEffect(() => {
    if (!bindCodeOpen || !bindCode) return undefined;
    const update = () => {
      const remain = Math.max(
        0,
        Math.floor((parseBackendDateTime(bindCode.expires_at).getTime() - Date.now()) / 1000),
      );
      setBindCodeRemain(remain);
    };
    update();
    const timer = window.setInterval(update, 1000);
    return () => window.clearInterval(timer);
  }, [bindCodeOpen, bindCode]);

  useEffect(() => {
    void load();
    void loadIdentityBindings();
    void loadChannelMetas();
    void loadTeams();
    void loadTenantUsers();
  }, []);

  useEffect(() => {
    setAgentEditing(false);
    setDeliveryDays([]);
    setDeliveryTotalDays(0);
    setExpandedDays(new Set());
    setConversations([]);
    setConversationsTotal(0);
    setActiveConversation(null);
    setMessages([]);
    if (selectedId) {
      void loadDeliveries(selectedId);
      void loadConversations(selectedId);
    }
  }, [selectedId]);

  async function load() {
    setLoading(true);
    try {
      const rows = await api.get<ChannelBindingRead[]>(
        `/api/enterprise/channels?tenant_id=${TENANT_ID}`,
      );
      setBindings(rows);
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Failed to load channel info');
    } finally {
      setLoading(false);
    }
  }

  async function loadIdentityBindings() {
    try {
      const rows = await api.get<ChannelIdentityBindingRead[]>(
        `/api/enterprise/channels/my-identity-bindings?tenant_id=${TENANT_ID}`,
      );
      setIdentityBindings(rows);
    } catch {
      setIdentityBindings([]);
    }
  }

  async function loadChannelMetas() {
    try {
      const rows = await api.get<ChannelMetaRead[]>(
        `/api/enterprise/channels/meta?tenant_id=${TENANT_ID}`,
      );
      setChannelMetas(rows);
    } catch {
      setChannelMetas([]);
    } finally {
      setMetasLoaded(true);
    }
  }

  async function confirmUnbindIdentity() {
    if (!unbindIdentityTarget) return;
    setUnbindingIdentity(true);
    try {
      await api.delete(
        `/api/enterprise/channels/my-identity-bindings/${unbindIdentityTarget.channel}?tenant_id=${TENANT_ID}&external_user_id=${encodeURIComponent(unbindIdentityTarget.external_user_id)}&external_account_scope=${encodeURIComponent(unbindIdentityTarget.external_account_scope || '')}`,
      );
      notify.success('Identity unbound');
      setUnbindIdentityTarget(null);
      await loadIdentityBindings();
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Failed to unbind');
    } finally {
      setUnbindingIdentity(false);
    }
  }

  function scopeLabel(identity: ChannelIdentityBindingRead): string {
    const scope = identity.external_account_scope || '';
    if (!scope) return channelName(identity.channel);
    if (binding?.corp_id && scope === binding.corp_id) return `Enterprise: ${scope}`;
    // Feishu scopes include length-prefixed app and tenant IDs.
    // Expose only the app ID.
    const feishuAppId = feishuAppIdFromIdentityScope(scope);
    if (feishuAppId) return `Feishu app: ${feishuAppId}`;
    return `Bot: ${scope}`;
  }

  async function loadDeliveries(bindingId: string, offset = 0) {
    const snapshot = selectedId;
    setDeliveriesLoading(true);
    try {
      const page = await api.get<ChannelDeliveryDayPage>(
        `/api/enterprise/channels/${bindingId}/deliveries/days?tenant_id=${TENANT_ID}&offset=${offset}&limit=7`,
      );
      if (ifStale(snapshot)) return;
      setDeliveryDays((current) => (offset === 0 ? page.days : [...current, ...page.days]));
      setDeliveryTotalDays(page.total_days);
      if (offset === 0 && page.days.length > 0) {
        setExpandedDays(new Set([page.days[0].date]));
      }
    } catch (error) {
      if (ifStale(snapshot)) return;
      notify.error(error instanceof Error ? error.message : 'Failed to load delivery logs');
    } finally {
      setDeliveriesLoading(false);
    }
  }

  function toggleDeliveryDay(date: string) {
    setExpandedDays((current) => {
      const next = new Set(current);
      if (next.has(date)) {
        next.delete(date);
      } else {
        next.add(date);
      }
      return next;
    });
  }

  async function loadConversations(bindingId: string, offset = 0) {
    const snapshot = selectedId;
    setConversationsLoading(true);
    try {
      const page = await api.get<PagedResponse<ChannelConversationRead>>(
        `/api/enterprise/channels/${bindingId}/conversations?tenant_id=${TENANT_ID}&offset=${offset}&limit=20`,
      );
      if (ifStale(snapshot)) return;
      setConversations((current) => (offset === 0 ? page.items : [...current, ...page.items]));
      setConversationsTotal(page.total);
    } catch (error) {
      if (ifStale(snapshot)) return;
      notify.error(error instanceof Error ? error.message : 'Failed to load conversations');
    } finally {
      setConversationsLoading(false);
    }
  }

  async function openConversation(item: ChannelConversationRead) {
    if (!binding) return;
    const snapshot = selectedId;
    setActiveConversation(item);
    setMessages([]);
    setMessagesLoading(true);
    try {
      const rows = await api.get<ChannelConversationMessageRead[]>(
        `/api/enterprise/channels/${binding.id}/conversations/${item.session_id}/messages?tenant_id=${TENANT_ID}`,
      );
      if (ifStale(snapshot)) return;
      setMessages(rows);
    } catch (error) {
      if (ifStale(snapshot)) return;
      notify.error(error instanceof Error ? error.message : 'Failed to load messages');
    } finally {
      setMessagesLoading(false);
    }
  }

  async function loadTeams() {
    setTeamsLoading(true);
    try {
      const rows = await api.get<TeamRead[]>(`/api/enterprise/teams?tenant_id=${TENANT_ID}`);
      setTeams(rows);
    } catch {
      // An unavailable team directory does not prevent channel management.
      setTeams([]);
    } finally {
      setTeamsLoading(false);
    }
  }

  function teamNameFor(item: ChannelBindingRead): string {
    if (!item.team_id) return '';
    return item.team_name || teams.find((team) => team.id === item.team_id)?.name || 'Teams';
  }

  function teamLeaderName(teamId: string): string {
    const team = teams.find((item) => item.id === teamId);
    return team?.members.find((member) => member.role === 'leader')?.agent_name || 'Not set';
  }

  async function loadAgentCandidates() {
    setCandidatesLoading(true);
    try {
      const rows = await api.get<AgentProfileRead[]>(
        `/api/enterprise/agents?tenant_id=${TENANT_ID}`,
      );
      setAgentCandidates(
        // The shared resource pool cannot act as a customer-facing employee.
        rows.filter((item) => !item.is_overall && canManageEmployeeAgent(item, currentUser)),
      );
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Failed to load employee list');
    } finally {
      setCandidatesLoading(false);
    }
  }

  function openCreate() {
    setCreateStep('channel');
    setCreateChannel(channelMetas[0]?.channel || 'wechat');
    setCreateName('');
    setCreateTarget('agent');
    setCreateAgentId('');
    setCreateTeamId('');
    setCreateOpen(true);
    void loadAgentCandidates();
    void loadTeams();
  }

  async function createBinding() {
    const agentId = createTarget === 'agent' ? createAgentId : '';
    const teamId = createTarget === 'team' ? createTeamId : '';
    if ((!agentId && !teamId) || creating) return;
    setCreating(true);
    try {
      const created = await api.post<ChannelBindingRead>('/api/enterprise/channels', {
        tenant_id: TENANT_ID,
        // Choose either agent_id or team_id.
        ...(agentId ? { agent_id: agentId } : { team_id: teamId }),
        channel: createChannel,
        name: createName.trim(),
      });
      notify.success('Channel connected');
      setCreateOpen(false);
      setCreateAgentId('');
      setCreateTeamId('');
      setCreateName('');
      await load();
      setSelectedId(created.id);
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Failed to create channel connection');
    } finally {
      setCreating(false);
    }
  }

  function openRename(item: ChannelBindingRead) {
    setRenameTargetId(item.id);
    setRenameValue(item.name?.trim() || channelName(item.channel));
    setRenameOpen(true);
  }

  async function confirmRename() {
    const target = bindings.find((item) => item.id === renameTargetId);
    if (!target || renaming) return;
    const name = renameValue.trim();
    if (!name) {
      notify.error('Connection name cannot be empty');
      return;
    }
    setRenaming(true);
    try {
      const updated = await api.put<ChannelBindingRead>(
        `/api/enterprise/channels/${target.id}?tenant_id=${TENANT_ID}`,
        { tenant_id: TENANT_ID, name },
      );
      setBindings((current) =>
        current.map((item) => (item.id === updated.id ? updated : item)),
      );
      setRenameOpen(false);
      notify.success('Renamed');
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Failed to rename');
    } finally {
      setRenaming(false);
    }
  }

  async function openBindCode(targetUserId?: string) {
    if (bindCodeLoading) return;
    setBindCodeLoading(true);
    try {
      const target = targetUserId
        ? tenantUsers.find((user) => user.id === targetUserId)
        : currentUser;
      const result = targetUserId && binding
        ? await api.post<ChannelBindCodeRead>(
            `/api/enterprise/channels/${binding.id}/identity-bind-code?tenant_id=${TENANT_ID}`,
            { user_id: targetUserId },
          )
        : await api.post<ChannelBindCodeRead>(
            `/api/enterprise/channels/bind-code?tenant_id=${TENANT_ID}`,
          );
      setBindCode(result);
      setBindCodeTargetName(target?.display_name || target?.username || 'Current User');
      setBindCodeTargetUserId(targetUserId);
      setBindCodeOpen(true);
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Failed to generate bind code');
    } finally {
      setBindCodeLoading(false);
    }
  }

  async function copyBindCommand() {
    if (!bindCode) return;
    try {
      await copyTextToClipboard(`/bind ${bindCode.code}`);
      notify.success('Copied');
    } catch {
      notify.error('Copy Failed');
    }
  }

  async function confirmUnbind() {
    if (!binding) return;
    setUnbinding(true);
    try {
      await api.delete(`/api/enterprise/channels/${binding.id}?tenant_id=${TENANT_ID}`);
      notify.success('Disconnected');
      setUnbindOpen(false);
      setAgentEditing(false);
      setSelectedId('');
      await load();
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Failed to disconnect');
    } finally {
      setUnbinding(false);
    }
  }

  async function toggleStatus() {
    if (!binding) return;
    setTogglingStatus(true);
    try {
      const updated = await api.post<ChannelBindingRead>(
        `/api/enterprise/channels/${binding.id}/toggle-status?tenant_id=${TENANT_ID}`,
      );
      setBindings((current) => current.map((item) => (item.id === updated.id ? updated : item)));
      notify.success(updated.status === 'active' ? 'Channel enabled' : 'Channel disabled');
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Failed to change status');
    } finally {
      setTogglingStatus(false);
    }
  }

  function openAgentEdit() {
    const mounted = binding?.agents || [];
    setSelectedAgentIds(new Set(mounted.map((item) => item.agent_id)));
    setDefaultAgentId(
      mounted.find((item) => item.is_default)?.agent_id || mounted[0]?.agent_id || '',
    );
    setAgentEditing(true);
    void loadAgentCandidates();
  }

  function toggleAgentSelect(agentIdToToggle: string, checked: boolean) {
    const next = new Set(selectedAgentIds);
    if (checked) {
      next.add(agentIdToToggle);
    } else {
      next.delete(agentIdToToggle);
    }
    setSelectedAgentIds(next);
    if (!next.has(defaultAgentId)) {
      setDefaultAgentId(next.values().next().value || '');
    }
  }

  async function saveAgents() {
    if (!binding || selectedAgentIds.size === 0 || savingAgents) return;
    setSavingAgents(true);
    try {
      const updated = await api.put<ChannelBindingRead>(
        `/api/enterprise/channels/${binding.id}?tenant_id=${TENANT_ID}`,
        {
          tenant_id: TENANT_ID,
          agents: [...selectedAgentIds].map((id) => ({
            agent_id: id,
            is_default: id === defaultAgentId,
          })),
        },
      );
      setBindings((current) =>
        current.map((item) => (item.id === updated.id ? updated : item)),
      );
      setAgentEditing(false);
      notify.success('Saved');
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Failed to save dispatchable employees');
    } finally {
      setSavingAgents(false);
    }
  }

  async function toggleAutoRoute(next: boolean) {
    if (!binding || autoRouteSaving) return;
    setAutoRouteSaving(true);
    try {
      const updated = await api.put<ChannelBindingRead>(
        `/api/enterprise/channels/${binding.id}?tenant_id=${TENANT_ID}`,
        { tenant_id: TENANT_ID, auto_route: next },
      );
      setBindings((current) =>
        current.map((item) => (item.id === updated.id ? updated : item)),
      );
      notify.success('Saved');
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Failed to update smart routing setting');
    } finally {
      setAutoRouteSaving(false);
    }
  }

  async function saveHandoffAssignee(value: string) {
    if (!binding || handoffAssigneeSaving) return;
    const { userId, channel } = parseHandoffAssigneeValue(value === '__none__' ? '' : value);
    setHandoffAssigneeSaving(true);
    try {
      const updated = await api.put<ChannelBindingRead>(
        `/api/enterprise/channels/${binding.id}?tenant_id=${TENANT_ID}`,
        {
          tenant_id: TENANT_ID,
          default_handoff_assignee_user_id: userId || null,
          default_handoff_assignee_channel: userId ? channel : null,
        },
      );
      setBindings((current) =>
        current.map((item) => (item.id === updated.id ? updated : item)),
      );
      notify.success('Saved');
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Failed to save the default human assignee');
    } finally {
      setHandoffAssigneeSaving(false);
    }
  }

  function metaFor(channel: string): ChannelMetaRead | undefined {
    return channelMetas.find((item) => item.channel === channel);
  }

  function channelName(channel: string): string {
    return getChannelPresentation(channel, metaFor(channel)?.name).name;
  }

  function bindingDisplayName(item: ChannelBindingRead): string {
    return item.name?.trim() || channelName(item.channel);
  }

  function channelTypeTag(item: ChannelBindingRead): string | null {
    const name = item.name?.trim();
    // Avoid repeating the channel type when there is no distinct label.
    if (!name || name === channelName(item.channel)) return null;
    return channelName(item.channel);
  }

  function setupKindFor(channel: string): string {
    return metaFor(channel)?.setup || (channel === 'wechat' ? 'qrcode' : 'credentials');
  }

  function bindingStatusFor(item: ChannelBindingRead): { tone: BadgeTone; text: string } {
    if (item.status === 'pending' && setupKindFor(item.channel) !== 'qrcode') {
      return { tone: 'blue', text: 'Pending configuration' };
    }
    return BINDING_STATUS_BADGE[item.status] || {
      tone: 'gray',
      text: item.status,
    };
  }

  const bindingStatus = binding ? bindingStatusFor(binding) : undefined;
  const attentionBindings = bindings.filter(
    (item) => item.status === 'expired' || (item.status === 'active' && !item.connected),
  );
  const activeChannel = binding
    ? getChannelPresentation(binding.channel, metaFor(binding.channel)?.name)
    : null;
  // Bot identifiers are top-level fields. Credentials are not returned.
  const botId = binding?.ilink_bot_id || binding?.bot_id || binding?.open_kfid || binding?.app_id || '';
  const mountedAgents = binding?.agents || [];
  const conversationGroups = groupByDay(conversations, (item) => item.updated_at);

  const deliveryColumns: DataTableColumn<ChannelDeliveryRead>[] = [
    { key: 'time', title: 'Time', width: 170, render: (row) => formatTime(row.created_at) },
    {
      key: 'kind',
      title: 'Type',
      width: 110,
      render: (row) => DELIVERY_KIND_LABEL[row.kind] || row.kind,
    },
    {
      key: 'status',
      title: 'Status',
      width: 110,
      render: (row) => {
        const preset = DELIVERY_STATUS_BADGE[row.status] || {
          tone: 'gray' as BadgeTone,
          text: row.status || 'None',
        };
        return <StatusBadge tone={preset.tone}>{preset.text}</StatusBadge>;
      },
    },
    { key: 'attempts', title: 'Retries', width: 90, render: (row) => `${row.attempts || 0}` },
    {
      key: 'error',
      title: 'Error',
      className: 'whitespace-normal',
      render: (row) => <span className="wrap-break-word">{row.last_error || 'None'}</span>,
    },
  ];

  const listView = (
    <div className="mt-[20px] flex flex-col gap-[16px]">
      {attentionBindings.length > 0 && (
        <div className="flex flex-col gap-[6px] rounded-[12px] border border-[#f3d28b] bg-[#fff8e8] px-[18px] py-[12px] text-[#6f4500]">
          {attentionBindings.map((item) => (
            <button
              key={item.id}
              type="button"
              onClick={() => setSelectedId(item.id)}
              className="flex items-center gap-[8px] text-left text-[13px] leading-[20px] transition-opacity hover:opacity-70"
            >
              <IconWarningFill className="size-[14px] shrink-0 text-[#f59e0b]" />
              <span>
                {bindingDisplayName(item)}: {attentionText(item)}
              </span>
            </button>
          ))}
        </div>
      )}
      <div className="flex items-center justify-end gap-[8px]">
        <UIButton
          onClick={openCreate}
          className="h-[34px] gap-[4px] rounded-[10px] bg-[#18181a] px-[20px] text-[12px] font-normal text-white hover:bg-[#303030]"
        >
          <IconAdd className="size-[14px]" />
          Connect Channel
        </UIButton>
      </div>
      {bindings.length === 0 && !loading ? (
        <div className="flex min-h-[200px] flex-col items-center justify-center gap-[12px] rounded-[14px] bg-[#f6f6f6] text-[13px] text-[#858b9c]">
          <span>No channel integrations yet. Once connected, users can switch between digital employees with slash commands.</span>
          <UIButton onClick={openCreate} className={PRIMARY_BUTTON_CLASS}>
            Connect Channel
          </UIButton>
        </div>
      ) : (
        <div className="grid gap-[12px]">
          {bindings.map((item) => {
            const status = bindingStatusFor(item);
            return (
              <article
                key={item.id}
                role="button"
                tabIndex={0}
                onClick={() => setSelectedId(item.id)}
                onKeyDown={(event) => {
                  if (event.key === 'Enter' || event.key === ' ') {
                    event.preventDefault();
                    setSelectedId(item.id);
                  }
                }}
                className="flex cursor-pointer flex-col gap-[10px] rounded-[14px] border border-[#eef0f4] bg-white p-[16px] transition-colors hover:border-[#cbd3e6]"
              >
                <div className="flex flex-wrap items-center gap-[10px]">
                  <IconChat className="size-[16px] shrink-0" />
                  <span className="text-[14px] font-semibold text-[#18181a]">
                    {bindingDisplayName(item)}
                  </span>
                  {channelTypeTag(item) && (
                    <span className="rounded-[6px] bg-[#f0f1f5] px-[6px] py-[2px] text-[11px] text-[#858b9c]">
                      {channelTypeTag(item)}
                    </span>
                  )}
                  <StatusBadge tone={status?.tone || 'gray'}>
                    {status?.text || item.status}
                  </StatusBadge>
                  {item.status === 'active' && (
                    <span className="text-[12px] text-[#858b9c]">
                      {item.connected ? 'Connected' : isSessionRecovering(item) ? 'Recovering' : 'Disconnected'}
                    </span>
                  )}
                  {canManageBinding(item) && (
                    <UIButton
                      variant="outline"
                      onClick={(event) => {
                        event.stopPropagation();
                        openRename(item);
                      }}
                      onKeyDown={(event) => event.stopPropagation()}
                      className="ml-auto h-[26px] gap-1 rounded-[8px] border-[#e3e7f1] px-[12px] text-[11px] font-normal text-[#464c5e] hover:bg-[#f6f6f6] hover:text-[#18181a]"
                    >
                      Rename
                    </UIButton>
                  )}
                </div>
                <div className="flex flex-wrap items-center gap-[10px] text-[12px] text-[#858b9c]">
                  <span>Creator: {item.created_by_name || '-'}</span>
                  <span>{formatTime(item.created_at)}</span>
                </div>
                <div className="flex flex-wrap items-center gap-[6px]">
                  <span className="text-[12px] text-[#858b9c]">
                    {item.team_id ? 'Bound Team' : 'Dispatchable Employees'}
                  </span>
                  {item.team_id ? (
                    <StatusBadge tone="blue">{`Team · ${teamNameFor(item)}`}</StatusBadge>
                  ) : (item.agents || []).length === 0 ? (
                    <span className="text-[12px] text-[#858b9c]">No dispatchable employees</span>
                  ) : (
                    (item.agents || []).map((agent) => (
                      <span
                        key={agent.agent_id}
                        className="inline-flex items-center gap-[6px] rounded-full bg-[#f2f3f7] px-[12px] py-[6px] text-[12px] text-[#18181a]"
                      >
                        {agent.name}
                        {agent.is_default && <StatusBadge tone="blue">Default</StatusBadge>}
                      </span>
                    ))
                  )}
                </div>
              </article>
            );
          })}
        </div>
      )}
    </div>
  );

  const detailView = !binding ? null : (
    <div className="mt-[20px] flex flex-col gap-[24px]">
      <div>
        <UIButton
          variant="outline"
          onClick={() => setSelectedId('')}
          className={OUTLINE_BUTTON_CLASS}
        >
          Back to List
        </UIButton>
      </div>

      <div className="flex flex-col gap-[16px] rounded-[14px] border border-[#eef0f4] p-[16px]">
        <div className="flex flex-wrap items-center justify-between gap-[12px]">
          <div className="flex min-w-0 items-center gap-[10px]">
            <IconChat className="size-[16px] shrink-0" />
            <span className="text-[14px] font-semibold text-[#18181a]">
              {bindingDisplayName(binding)}
            </span>
            {channelTypeTag(binding) && (
              <span className="rounded-[6px] bg-[#f0f1f5] px-[6px] py-[2px] text-[11px] text-[#858b9c]">
                {channelTypeTag(binding)}
              </span>
            )}
            <StatusBadge tone={bindingStatus?.tone || 'gray'}>
              {bindingStatus?.text || binding.status}
            </StatusBadge>
            {binding.status === 'active' && (
              <span className="text-[12px] text-[#858b9c]">
                {binding.connected ? 'Connected' : isSessionRecovering(binding) ? 'Recovering' : 'Disconnected'}
              </span>
            )}
            {botId && (
              <span className="truncate text-[12px] text-[#858b9c]">
                {activeChannel?.identifierLabel}: {botId}
              </span>
            )}
            <span className="truncate text-[12px] text-[#858b9c]">
              Creator: {binding.created_by_name || '-'}
            </span>
            {binding.my_role && (
              <span className="rounded-[6px] bg-[#f0f1f5] px-[6px] py-[2px] text-[11px] text-[#858b9c]">
                {ROLE_LABEL[binding.my_role] || binding.my_role}
              </span>
            )}
          </div>
          <div className="flex items-center gap-[8px]">
            {canManageBinding(binding) && (
              <UIButton
                variant="outline"
                onClick={() => openRename(binding)}
                className={OUTLINE_BUTTON_CLASS}
              >
                Rename
              </UIButton>
            )}
            {canManageBinding(binding) && (
              <UIButton
                variant="outline"
                onClick={() => void toggleStatus()}
                disabled={togglingStatus}
                className={OUTLINE_BUTTON_CLASS}
              >
                {binding.status === 'active' ? 'Disable' : 'Enable'}
              </UIButton>
            )}
            {canDeleteBinding(binding) && (
              <UIButton
                variant="outline"
                onClick={() => setUnbindOpen(true)}
                className={OUTLINE_BUTTON_CLASS}
              >
                Disconnect
              </UIButton>
            )}
          </div>
        </div>
        {binding.status === 'expired' && setupKindFor(binding.channel) !== 'qrcode' && (
          <span className="text-[12px] text-[#d20b0b]">Disconnected. Check credentials or network</span>
        )}
        {binding.channel === 'wechat_kf' ? (
          <WechatKfSetup
            key={binding.id}
            binding={binding}
            meta={metaFor(binding.channel)}
            onChanged={(updated) =>
              setBindings((current) =>
                current.map((item) => (item.id === updated.id ? updated : item)),
              )
            }
          />
        ) : binding.channel === 'feishu' ? (
          <FeishuSetup
            key={binding.id}
            binding={binding}
            onChanged={(updated) =>
              setBindings((current) =>
                current.map((item) => (item.id === updated.id ? updated : item)),
              )
            }
          />
        ) : binding.channel === 'dingtalk' ? (
          <DingTalkSetup
            key={binding.id}
            binding={binding}
            onChanged={(updated) =>
              setBindings((current) => current.map((item) => (item.id === updated.id ? updated : item)))
            }
          />
        ) : setupKindFor(binding.channel) === 'credentials' ? (
          <WecomSetup
            key={binding.id}
            binding={binding}
            meta={metaFor(binding.channel)}
            onChanged={(updated) =>
              setBindings((current) =>
                current.map((item) => (item.id === updated.id ? updated : item)),
              )
            }
          />
        ) : (
          <WechatSetup binding={binding} onChanged={() => void load()} />
        )}
        <div className="flex items-center justify-between gap-[12px] border-t border-[#eef0f4] pt-[16px]">
          <div className="flex min-w-0 flex-col gap-[4px]">
            <span className="text-[13px] font-semibold text-[#18181a]">Smart Routing</span>
            <span className="text-[12px] leading-[1.6] text-[#858b9c]">
              When on, user messages are routed to the right employee by intent. /switch still works manually; after a manual switch, auto-routing pauses for 10 minutes.
            </span>
          </div>
          <Switch
            checked={binding.auto_route ?? true}
            disabled={autoRouteSaving}
            onCheckedChange={(next) => void toggleAutoRoute(next)}
          />
        </div>
        <div className="flex items-center justify-between gap-[12px] border-t border-[#eef0f4] pt-[16px]">
          <div className="flex min-w-0 flex-col gap-[4px]">
            <span className="text-[13px] font-semibold text-[#18181a]">Default human assignee</span>
            <span className="text-[12px] leading-[1.6] text-[#858b9c]">
              Assign to this user when an SOP handoff node has no assignee; options with a channel label forward via that channel (Feishu and WeCom are currently supported). If unset, fall back to the employee owner or an administrator.
            </span>
          </div>
          <div className="flex items-center gap-[8px]">
            {binding.default_handoff_assignee_name && (
              <span className="text-[12px] text-[#858b9c]">
                Current: {binding.default_handoff_assignee_name}
                {` (${_CHANNEL_LABELS[binding.default_handoff_assignee_channel || 'web'] || _CHANNEL_LABELS.web})`}
              </span>
            )}
            <Select
              value={
                binding.default_handoff_assignee_user_id
                  ? formatHandoffAssigneeValue(
                    binding.default_handoff_assignee_user_id,
                    binding.default_handoff_assignee_channel,
                  )
                  : '__none__'
              }
              disabled={handoffAssigneeSaving}
              onValueChange={(value) => void saveHandoffAssignee(value)}
            >
              <SelectTrigger className="h-[32px] w-[160px] text-[12px]">
                <SelectValue placeholder="Select an assignee" />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="__none__">Not Configured</SelectItem>
                {tenantUsers.filter((user) => !user.source || ['web', 'base_identity'].includes(user.source)).flatMap((user) => {
                  const name = user.display_name || user.username || user.id;
                  // Offer direct notifications only for linked Feishu and WeCom accounts.
                  // The server enforces the same restriction.
                  const channelVariantAvailable = HANDOFF_NOTIFY_CHANNELS.has(binding.channel);
                  const scope = binding.identity_scope_key || '';
                  const matchingIdentity = user.channel_identities?.find(
                    (ci) => ci.channel === binding.channel && (ci.external_account_scope || '') === scope,
                  );
                  const items = [
                    <SelectItem key={user.id} value={user.id}>
                      {`${name} (${_CHANNEL_LABELS.web})`}
                    </SelectItem>,
                  ];
                  const channelVariantConfigured = (
                    binding.default_handoff_assignee_user_id === user.id
                    && binding.default_handoff_assignee_channel === binding.channel
                  );
                  if (channelVariantAvailable && (matchingIdentity || channelVariantConfigured)) {
                    const channelLabel = _CHANNEL_LABELS[binding.channel] || binding.channel;
                    items.push(
                      <SelectItem key={`${user.id}::${binding.channel}`} value={`${user.id}::${binding.channel}`}>
                        {`${name} (${channelLabel})`}
                      </SelectItem>,
                    );
                  }
                  return items;
                })}
              </SelectContent>
            </Select>
          </div>
        </div>
        {canDeleteBinding(binding) && (
          <BindingManagers
            bindingId={binding.id}
            users={tenantUsers}
            creatorUserId={binding.created_by_user_id}
          />
        )}
      </div>

      <section aria-label={activeChannel ? `${activeChannel.name} identity binding` : 'Identity Binding'}>
        <div className="mb-[16px] flex items-center gap-[6px] px-[12px] text-[#757f9c]">
          <IconAccount className="size-[14px] shrink-0" />
          <span className="text-[14px] font-normal leading-none">
            {activeChannel ? `${activeChannel.name} identity binding` : 'Identity Binding'}
          </span>
        </div>
        <div className="flex flex-col gap-[10px] rounded-[14px] border border-[#eef0f4] p-[16px]">
          {channelIdentities.length > 0 ? (
            channelIdentities.map((identity) => (
              <div
                key={`${identity.channel}_${identity.external_user_id}_${identity.external_account_scope || ''}`}
                className="flex flex-wrap items-center gap-[10px]"
              >
                <StatusBadge tone="green">
                  {`Bound: ${identity.display_name || identity.external_user_id}`}
                </StatusBadge>
                <span className="rounded-full bg-[#f2f3f7] px-[8px] py-[2px] text-[10px] text-[#858b9c]">
                  {scopeLabel(identity)}
                </span>
                <UIButton
                  variant="outline"
                  onClick={() => setUnbindIdentityTarget(identity)}
                  className={OUTLINE_BUTTON_CLASS}
                >
                  Unbind
                </UIButton>
              </div>
            ))
          ) : (
            <div className="flex flex-wrap items-center gap-[10px]">
              <UIButton
                variant="outline"
                onClick={() => void openBindCode()}
                disabled={bindCodeLoading}
                className={OUTLINE_BUTTON_CLASS}
              >
                {`Bind my ${channelName(binding.channel)}`}
              </UIButton>
            </div>
          )}
          {canManageBinding(binding) && binding.channel === 'feishu' && (
            <div className="mt-[4px] flex flex-col gap-[10px] border-t border-[#eef0f4] pt-[12px]">
              <div className="flex flex-col gap-[3px]">
                <span className="text-[12px] font-medium text-[#18181a]">Invite Members to Link Feishu Identities</span>
                <span className="text-[11px] leading-[1.6] text-[#858b9c]">
                  Each member must send a one-time linking command to this bot from their own Feishu account.
                </span>
              </div>
              {identityBoundUsers.length > 0 && (
                <div className="flex flex-wrap gap-[6px]">
                  {identityBoundUsers.map((user) => (
                    <StatusBadge key={user.id} tone="green">
                      {`${user.display_name || user.username} linked`}
                    </StatusBadge>
                  ))}
                </div>
              )}
              {identityUnboundUsers.length > 0 ? (
                <div className="flex flex-wrap items-center gap-[8px]">
                  <SearchableSelect
                    value={identityInviteUserId}
                    onValueChange={setIdentityInviteUserId}
                    options={identityUnboundUsers.map((user) => ({
                      value: user.id,
                      label: user.display_name || user.username || user.id,
                      keywords: [user.username],
                    }))}
                    placeholder="Select Internal Member"
                    searchPlaceholder="Search members"
                    emptyText="No matching members"
                  />
                  <UIButton
                    variant="outline"
                    disabled={!identityInviteUserId || bindCodeLoading}
                    onClick={() => void openBindCode(identityInviteUserId)}
                    className={OUTLINE_BUTTON_CLASS}
                  >
                    Generate Linking Command
                  </UIButton>
                </div>
              ) : (
                <span className="text-[11px] text-[#858b9c]">All internal members are linked to this Feishu app</span>
              )}
            </div>
          )}
        </div>
      </section>

      <section aria-label="Dispatchable Employees">
        <div className="mb-[16px] flex items-center justify-between gap-[6px] px-[12px] text-[#757f9c]">
          <div className="flex items-center gap-[6px]">
            <IconAccount className="size-[14px] shrink-0" />
            <span className="text-[14px] font-normal leading-none">Dispatchable Employees</span>
          </div>
          {!agentEditing && !binding.team_id && (
            <UIButton variant="outline" onClick={openAgentEdit} className={OUTLINE_BUTTON_CLASS}>
              Edit
            </UIButton>
          )}
        </div>
        <p className="mb-[16px] px-[12px] text-[12px] text-[#858b9c]">
          Once mounted, all users of this channel can talk to these employees.
        </p>
        {binding.team_id ? (
          <div className="flex flex-wrap items-center gap-[8px] rounded-[14px] border border-[#eef0f4] p-[16px]">
            <span className="text-[13px] text-[#18181a]">
              {`Team: ${teamNameFor(binding)} (Project Lead: ${teamLeaderName(binding.team_id)})`}
            </span>
          </div>
        ) : agentEditing ? (
          <div className="flex flex-col gap-[12px] rounded-[14px] border border-[#eef0f4] p-[16px]">
            {candidatesLoading ? (
              <span className="py-[12px] text-center text-[12px] text-[#858b9c]">Loading…</span>
            ) : agentCandidates.length === 0 ? (
              <span className="py-[12px] text-center text-[12px] text-[#858b9c]">No available employees</span>
            ) : (
              <RadioGroup
                value={defaultAgentId}
                onValueChange={setDefaultAgentId}
                className="grid gap-[10px]"
              >
                {agentCandidates.map((agent) => {
                  const checked = selectedAgentIds.has(agent.id);
                  return (
                    <div
                      key={agent.id}
                      className="flex items-center gap-[8px] text-[13px] text-[#18181a]"
                    >
                      <Checkbox
                        checked={checked}
                        onCheckedChange={(value) => toggleAgentSelect(agent.id, value === true)}
                      />
                      <span className="min-w-0 flex-1 truncate">{employeeDisplayName(agent)}</span>
                      <span className="flex shrink-0 items-center gap-[6px] text-[12px] text-[#858b9c]">
                        <RadioGroupItem value={agent.id} disabled={!checked} />
                        Default
                      </span>
                    </div>
                  );
                })}
              </RadioGroup>
            )}
            <div className="flex justify-end gap-[8px]">
              <UIButton
                variant="outline"
                onClick={() => setAgentEditing(false)}
                className={OUTLINE_BUTTON_CLASS}
              >
                Cancel
              </UIButton>
              <UIButton
                onClick={() => void saveAgents()}
                disabled={selectedAgentIds.size === 0 || savingAgents}
                className={PRIMARY_BUTTON_CLASS}
              >
                Save
              </UIButton>
            </div>
          </div>
        ) : (
          <div className="flex flex-wrap gap-[8px] rounded-[14px] border border-[#eef0f4] p-[16px]">
            {mountedAgents.length === 0 ? (
              <span className="text-[12px] text-[#858b9c]">No dispatchable employees</span>
            ) : (
              mountedAgents.map((item) => (
                <span
                  key={item.agent_id}
                  className="inline-flex items-center gap-[6px] rounded-full bg-[#f2f3f7] px-[12px] py-[6px] text-[12px] text-[#18181a]"
                >
                  {item.name}
                  {item.is_default && <StatusBadge tone="blue">Default</StatusBadge>}
                </span>
              ))
            )}
          </div>
        )}
      </section>

      <section aria-label={activeChannel ? `${activeChannel.name} command guide` : 'Command guide'}>
        <div className="mb-[16px] flex items-center gap-[6px] px-[12px] text-[#757f9c]">
          <IconChat className="size-[14px] shrink-0" />
          <span className="text-[14px] font-normal leading-none">
            {activeChannel ? `${activeChannel.name} command guide` : 'Command guide'}
          </span>
        </div>
        <div className="flex flex-col gap-[8px] rounded-[14px] border border-[#eef0f4] p-[16px]">
          {CHANNEL_COMMANDS.map((item) => (
            <div key={item.command} className="flex flex-wrap items-baseline gap-[8px] text-[12px]">
              <code className="rounded-[6px] bg-[#f2f3f7] px-[8px] py-[3px] text-[#18181a]">
                {item.command}
              </code>
              <span className="text-[#858b9c]">{item.description}</span>
            </div>
          ))}
        </div>
      </section>

      <section aria-label={activeChannel ? `${activeChannel.name} conversation history` : 'Conversation Record'}>
        <div className="mb-[16px] flex items-center gap-[6px] px-[12px] text-[#757f9c]">
          <IconChat className="size-[14px] shrink-0" />
          <span className="text-[14px] font-normal leading-none">
            {activeChannel ? `${activeChannel.name} conversation history` : 'Conversation Record'}
          </span>
        </div>
        {activeConversation ? (
          <div className="flex flex-col gap-[12px] rounded-[14px] border border-[#eef0f4] p-[16px]">
            <div className="flex items-center gap-[10px]">
              <UIButton
                variant="outline"
                onClick={() => setActiveConversation(null)}
                className={OUTLINE_BUTTON_CLASS}
              >
                Back to List
              </UIButton>
              <span className="truncate text-[14px] font-semibold text-[#18181a]">
                {activeConversation.display_name || activeConversation.external_conv_id}
              </span>
              {activeConversation.is_group && <StatusBadge tone="blue">Group</StatusBadge>}
            </div>
            {messagesLoading ? (
              <div className="py-[24px] text-center text-[12px] text-[#858b9c]">Loading…</div>
            ) : messages.length === 0 ? (
              <div className="py-[24px] text-center text-[12px] text-[#858b9c]">No messages</div>
            ) : (
              <div className="flex max-h-[480px] flex-col gap-[10px] overflow-y-auto pr-[4px]">
                {messages.map((msg) => {
                  const shown = messageDisplay(
                    msg,
                    activeConversation,
                    activeChannel?.userLabel || 'User',
                  );
                  return (
                    <div key={msg.id} className="flex flex-col gap-[4px]">
                      <span className="text-[11px] text-[#a0a6b8]">
                        {shown.label} · {formatTime(msg.created_at)}
                      </span>
                       <div className="wrap-break-word rounded-[10px] bg-[#f6f6f6] px-[12px] py-[8px] text-[13px] leading-[1.6] text-[#18181a]">
                         {shown.content}
                         {msg.attachments?.length ? (
                           <span className="mt-[8px] flex flex-col gap-[6px]">
                             {msg.attachments.map((attachment) => (
                               <ChannelAttachmentView
                                 key={attachment.id}
                                 attachment={attachment}
                                 bindingId={binding?.id || ''}
                                 sessionId={activeConversation.session_id}
                                 messageId={msg.id}
                               />
                             ))}
                           </span>
                         ) : null}
                       </div>
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        ) : conversationsLoading && conversations.length === 0 ? (
          <div className="rounded-[14px] border border-[#eef0f4] py-[24px] text-center text-[12px] text-[#858b9c]">
            Loading…
          </div>
        ) : conversations.length === 0 ? (
          <div className="flex min-h-[120px] items-center justify-center rounded-[14px] bg-[#f6f6f6] text-[13px] text-[#858b9c]">
            No conversations
          </div>
        ) : (
          <div className="flex flex-col gap-[16px]">
            {conversationGroups.map((group) => (
              <div key={group.day} className="flex flex-col gap-[10px]">
                <span className="px-[4px] text-[12px] font-medium text-[#a0a6b8]">
                  {group.day}
                </span>
                {group.items.map((item) => (
                  <article
                    key={item.session_id}
                    role="button"
                    tabIndex={0}
                    onClick={() => void openConversation(item)}
                    onKeyDown={(event) => {
                      if (event.key === 'Enter' || event.key === ' ') {
                        event.preventDefault();
                        void openConversation(item);
                      }
                    }}
                    className="flex cursor-pointer flex-col gap-[6px] rounded-[14px] border border-[#eef0f4] bg-white p-[16px] transition-colors hover:border-[#cbd3e6]"
                  >
                    <div className="flex items-center gap-[8px]">
                      <span className="truncate text-[13px] font-semibold text-[#18181a]">
                        {item.display_name || item.external_conv_id}
                      </span>
                      {item.is_group && <StatusBadge tone="blue">Group</StatusBadge>}
                      <span className="shrink-0 text-[12px] text-[#858b9c]">{item.agent_name}</span>
                      <span className="ml-auto shrink-0 text-[12px] text-[#858b9c]">
                        {formatTime(item.updated_at)}
                      </span>
                    </div>
                    <div className="flex items-center gap-[8px] text-[12px] text-[#858b9c]">
                      <span className="min-w-0 truncate">
                        {item.last_message_preview || 'No messages'}
                      </span>
                      <span className="ml-auto shrink-0">{`${item.message_count}`}</span>
                    </div>
                  </article>
                ))}
              </div>
            ))}
            {conversations.length < conversationsTotal && (
              <div className="flex justify-center">
                <UIButton
                  variant="outline"
                  disabled={conversationsLoading}
                  onClick={() =>
                    binding && void loadConversations(binding.id, conversations.length)
                  }
                  className={OUTLINE_BUTTON_CLASS}
                >
                  {`Load more (showing ${conversations.length} of ${conversationsTotal})`}
                </UIButton>
              </div>
            )}
          </div>
        )}
      </section>

      <section aria-label={activeChannel ? `${activeChannel.name} delivery logs` : 'Delivery Logs'}>
        <div className="mb-[16px] flex items-center gap-[6px] px-[12px] text-[#757f9c]">
          <IconAlignJustify className="size-[14px] shrink-0" />
          <span className="text-[14px] font-normal leading-none">
            {activeChannel ? `${activeChannel.name} delivery logs` : 'Delivery Logs'}
          </span>
        </div>
        {deliveryDays.length === 0 ? (
          <DataTable
            aria-label="Delivery Logs"
            columns={deliveryColumns}
            data={[]}
            rowKey={(row) => row.id}
            loading={deliveriesLoading}
            emptyText="No delivery records"
            size="compact"
            striped
            bordered
          />
        ) : (
          <div className="flex flex-col gap-[10px]">
            {deliveryDays.map((day) => {
              const expanded = expandedDays.has(day.date);
              return (
                <div
                  key={day.date}
                  className="overflow-hidden rounded-[14px] border border-[#eef0f4]"
                >
                  <button
                    type="button"
                    onClick={() => toggleDeliveryDay(day.date)}
                    className="flex w-full items-center gap-[8px] px-[16px] py-[12px] text-left transition-colors hover:bg-[#fafbfc]"
                  >
                    <IconChevronDown
                      className={cn(
                        'size-[14px] shrink-0 text-[#858b9c] transition-transform',
                        !expanded && '-rotate-90',
                      )}
                    />
                    <span className="text-[13px] font-medium text-[#18181a]">
                      {formatDay(`${day.date}T12:00:00`)}
                    </span>
                    <span className="text-[12px] text-[#858b9c]">{`${day.count}`}</span>
                  </button>
                  {expanded && (
                    <div className="border-t border-[#eef0f4]">
                      <DataTable
                        aria-label="Delivery Logs"
                        columns={deliveryColumns}
                        data={day.items}
                        rowKey={(row) => row.id}
                        size="compact"
                        striped
                        bordered
                      />
                    </div>
                  )}
                </div>
              );
            })}
            {deliveryDays.length < deliveryTotalDays && (
              <div className="flex justify-center">
                <UIButton
                  variant="outline"
                  disabled={deliveriesLoading}
                  onClick={() => binding && void loadDeliveries(binding.id, deliveryDays.length)}
                  className={OUTLINE_BUTTON_CLASS}
                >
                  {`Load more days (showing ${deliveryDays.length} of ${deliveryTotalDays})`}
                </UIButton>
              </div>
            )}
          </div>
        )}
      </section>
    </div>
  );

  return (
    <div className="min-h-full box-border px-[48px] pt-[32px] pb-[43px] max-[900px]:px-[16px]">
      <AppHeader onLogout={onLogout} userName={currentUser?.username} title="Channels" />
      {binding ? detailView : listView}

      <Dialog open={createOpen} onOpenChange={setCreateOpen}>
        <DialogContent
          aria-describedby={undefined}
          className="flex max-h-[calc(100dvh-4rem)] w-[calc(100%-2rem)] flex-col gap-[16px] overflow-hidden rounded-[14px] px-[20px] py-[16px] sm:max-w-[480px]"
        >
          <DialogTitle className="text-[14px] font-normal leading-none text-[#757f9c]">
            {createStep === 'channel'
              ? 'Select Channel'
              : createStep === 'name'
                ? 'Name the Connection'
                : 'Select Binding Target'}
          </DialogTitle>
          {createStep === 'agent' && createChannel === 'feishu' && (
            <p className="m-0 text-xs leading-relaxed text-muted-foreground">
              The Feishu bot sends incoming messages to the employee or team you select here.
            </p>
          )}
          <div className="min-h-0 flex-1 overflow-y-auto">
            {createStep === 'channel' ? (
              channelMetas.length === 0 ? (
                <div className="py-[24px] text-center text-[12px] text-[#858b9c]">
                  {metasLoaded ? 'No channels available' : 'Loading…'}
                </div>
              ) : (
                <div className="grid gap-[10px]">
                  {channelMetas.map((meta) => (
                    <article
                      key={meta.channel}
                      role="button"
                      tabIndex={0}
                      onClick={() => {
                        setCreateChannel(meta.channel);
                        setCreateName(
                          defaultBindingName(
                            getChannelPresentation(meta.channel, meta.name).name,
                          ),
                        );
                        setCreateStep('name');
                      }}
                      onKeyDown={(event) => {
                        if (event.key === 'Enter' || event.key === ' ') {
                          event.preventDefault();
                          setCreateChannel(meta.channel);
                          setCreateName(
                            defaultBindingName(
                              getChannelPresentation(meta.channel, meta.name).name,
                            ),
                          );
                          setCreateStep('name');
                        }
                      }}
                      className="flex cursor-pointer flex-col gap-[6px] rounded-[14px] border border-[#eef0f4] p-[16px] transition-colors hover:border-[#cbd3e6]"
                    >
                      <div className="flex items-center gap-[8px]">
                        <span className="text-[13px] font-semibold text-[#18181a]">
                          {meta.name}
                        </span>
                      </div>
                      <span className="text-[12px] text-[#858b9c]">
                        {getChannelPresentation(meta.channel, meta.name).blurb}
                      </span>
                    </article>
                  ))}
                </div>
              )
            ) : createStep === 'name' ? (
              <div className="flex flex-col gap-[12px]">
                <label className="flex flex-col gap-[6px] text-[12px] text-[#464c5e]">
                  Connection Name
                  <Input
                    type="text"
                    value={createName}
                    maxLength={BINDING_NAME_MAX_LENGTH}
                    autoComplete="off"
                    data-1p-ignore="true"
                    data-lpignore="true"
                    placeholder="Enter a connection name"
                    onChange={(event) => setCreateName(event.target.value)}
                    className="h-8 rounded-[10px] text-[12px]"
                  />
                </label>
                <span className="text-[11px] leading-[1.6] text-[#858b9c]">
                  Generated from the channel name and time by default. Edit as needed.
                </span>
              </div>
            ) : (
              <div className="flex flex-col gap-[12px]">
                <div className="flex rounded-[10px] bg-[#f2f3f7] p-[4px]">
                  {(
                    [
                      { key: 'agent', label: 'Digital Employee' },
                      { key: 'team', label: 'Teams' },
                    ] as const
                  ).map((option) => (
                    <button
                      key={option.key}
                      type="button"
                      onClick={() => setCreateTarget(option.key)}
                      className={cn(
                        'flex-1 rounded-[8px] py-[6px] text-[12px] transition-colors',
                        createTarget === option.key
                          ? 'bg-white font-medium text-[#18181a]'
                          : 'text-[#858b9c] hover:text-[#18181a]',
                      )}
                    >
                      {option.label}
                    </button>
                  ))}
                </div>
                {createTarget === 'agent' ? (
                  candidatesLoading ? (
                    <div className="py-[24px] text-center text-[12px] text-[#858b9c]">Loading…</div>
                  ) : agentCandidates.length === 0 ? (
                    <div className="py-[24px] text-center text-[12px] text-[#858b9c]">
                      No available employees
                    </div>
                  ) : (
                    <RadioGroup
                      value={createAgentId}
                      onValueChange={setCreateAgentId}
                      className="grid gap-[10px]"
                    >
                      {agentCandidates.map((agent) => (
                        <div
                          key={agent.id}
                          className="flex items-center gap-[8px] text-[13px] text-[#18181a]"
                        >
                          <RadioGroupItem value={agent.id} />
                          <span className="min-w-0 flex-1 truncate">
                            {employeeDisplayName(agent)}
                          </span>
                        </div>
                      ))}
                    </RadioGroup>
                  )
                ) : teamsLoading ? (
                  <div className="py-[24px] text-center text-[12px] text-[#858b9c]">Loading…</div>
                ) : teams.length === 0 ? (
                  <div className="flex flex-col items-center gap-[12px] py-[24px] text-[12px] text-[#858b9c]">
                    <span>No teams available</span>
                    <UIButton
                      variant="outline"
                      onClick={() => {
                        setCreateOpen(false);
                        navigate('/enterprise/teams');
                      }}
                      className={OUTLINE_BUTTON_CLASS}
                    >
                      Create a Team
                    </UIButton>
                  </div>
                ) : (
                  <RadioGroup
                    value={createTeamId}
                    onValueChange={setCreateTeamId}
                    className="grid gap-[10px]"
                  >
                    {teams.map((team) => (
                      <div
                        key={team.id}
                        className="flex items-center gap-[8px] text-[13px] text-[#18181a]"
                      >
                        <RadioGroupItem value={team.id} />
                        <span className="min-w-0 flex-1 truncate">{team.name}</span>
                        <span className="shrink-0 text-[12px] text-[#858b9c]">
                          {`Project Lead: ${team.members.find((member) => member.role === 'leader')?.agent_name || 'Not set'}`}
                        </span>
                        <span className="shrink-0 text-[12px] text-[#858b9c]">
                          {`${team.members.length} members`}
                        </span>
                      </div>
                    ))}
                  </RadioGroup>
                )}
              </div>
            )}
          </div>
          <div className="flex justify-end gap-[8px]">
            {createStep !== 'channel' && (
              <UIButton
                variant="outline"
                onClick={() => setCreateStep(createStep === 'agent' ? 'name' : 'channel')}
                className={OUTLINE_BUTTON_CLASS}
              >
                {createStep === 'agent' ? 'Back to Naming' : 'Back to Channels'}
              </UIButton>
            )}
            <UIButton
              variant="outline"
              onClick={() => setCreateOpen(false)}
              className={OUTLINE_BUTTON_CLASS}
            >
              Cancel
            </UIButton>
            {createStep === 'name' && (
              <UIButton
                onClick={() => setCreateStep('agent')}
                disabled={!createName.trim()}
                className={PRIMARY_BUTTON_CLASS}
              >
                Next
              </UIButton>
            )}
            {createStep === 'agent' && (
              <UIButton
                onClick={() => void createBinding()}
                disabled={
                  (createTarget === 'agent' ? !createAgentId : !createTeamId) || creating
                }
                className={PRIMARY_BUTTON_CLASS}
              >
                {`Create ${getChannelPresentation(createChannel, metaFor(createChannel)?.name).name} integration`}
              </UIButton>
            )}
          </div>
        </DialogContent>
      </Dialog>

      <Dialog open={renameOpen} onOpenChange={setRenameOpen}>
        <DialogContent
          aria-describedby={undefined}
          className="flex w-[calc(100%-2rem)] flex-col gap-[16px] overflow-hidden rounded-[14px] px-[20px] py-[16px] sm:max-w-[420px]"
        >
          <DialogTitle className="text-[14px] font-normal leading-none text-[#757f9c]">
            Rename Connection
          </DialogTitle>
          <label className="flex flex-col gap-[6px] text-[12px] text-[#464c5e]">
            Connection Name
            <Input
              type="text"
              value={renameValue}
              maxLength={BINDING_NAME_MAX_LENGTH}
              autoComplete="off"
              data-1p-ignore="true"
              data-lpignore="true"
              placeholder="Enter a connection name"
              onChange={(event) => setRenameValue(event.target.value)}
              className="h-8 rounded-[10px] text-[12px]"
            />
          </label>
          <div className="flex justify-end gap-[8px]">
            <UIButton
              variant="outline"
              onClick={() => setRenameOpen(false)}
              className={OUTLINE_BUTTON_CLASS}
            >
              Cancel
            </UIButton>
            <UIButton
              onClick={() => void confirmRename()}
              disabled={!renameValue.trim() || renaming}
              className={PRIMARY_BUTTON_CLASS}
            >
              Save
            </UIButton>
          </div>
        </DialogContent>
      </Dialog>

      <Dialog
        open={bindCodeOpen}
        onOpenChange={(open) => {
          setBindCodeOpen(open);
          if (!open) {
            void loadIdentityBindings();
            void loadTenantUsers();
            void load();
          }
        }}
      >
        <DialogContent
          aria-describedby={undefined}
          className="flex w-[calc(100%-2rem)] flex-col gap-[16px] overflow-hidden rounded-[14px] px-[20px] py-[16px] sm:max-w-[420px]"
        >
          <DialogTitle className="text-[14px] font-normal leading-none text-[#757f9c]">
            {`Link ${bindCodeTargetName ? ` ${bindCodeTargetName}'s` : ''} ${bindCodeChannelName} identity`}
          </DialogTitle>
          {bindCode && (
            <div className="flex flex-col items-center gap-[12px]">
              <span className="text-[36px] font-semibold tracking-[8px] text-[#18181a]">
                {bindCode.code}
              </span>
              <span className="text-[12px] text-[#858b9c]">
                {bindCodeRemain > 0
                  ? `Bind code expires in ${Math.floor(bindCodeRemain / 60)}m ${bindCodeRemain % 60}s`
                  : 'Bind code expired. Please generate a new one'}
              </span>
              <div className="flex items-center gap-[8px] rounded-[10px] bg-[#f6f6f6] px-[12px] py-[8px]">
                <code className="text-[13px] text-[#18181a]">{`/bind ${bindCode.code}`}</code>
                <UIButton
                  variant="outline"
                  onClick={() => void copyBindCommand()}
                  className={OUTLINE_BUTTON_CLASS}
                >
                  Copy
                </UIButton>
              </div>
              <span className="text-center text-[12px] leading-[1.6] text-[#858b9c]">
                {`Ask ${bindCodeTargetName || 'this member'} to send the command above to this bot from their own ${bindCodeChannelName} account.`}
              </span>
              {bindCodeRemain === 0 && (
                <UIButton
                  onClick={() => void openBindCode(bindCodeTargetUserId)}
                  disabled={bindCodeLoading}
                  className={PRIMARY_BUTTON_CLASS}
                >
                  Regenerate
                </UIButton>
              )}
            </div>
          )}
        </DialogContent>
      </Dialog>

      <ConfirmDialog
        open={unbindOpen}
        onOpenChange={setUnbindOpen}
        loading={unbinding}
        title={activeChannel ? `Disconnect the ${activeChannel.name} integration?` : 'Disconnect this channel integration?'}
        description={activeChannel?.disconnectDescription || 'Conversation history will be retained after disconnection. Are you sure you want to disconnect?'}
        confirmText="Disconnect"
        onConfirm={() => void confirmUnbind()}
      />

      <ConfirmDialog
        open={Boolean(unbindIdentityTarget)}
        onOpenChange={(open) => {
          if (!open) setUnbindIdentityTarget(null);
        }}
        loading={unbindingIdentity}
        title="Unbind identity?"
        description="After unbinding, conversations on this channel will be detached from your account, and history sessions and memories will be moved back to the channel account. Unbind?"
        confirmText="Unbind"
        onConfirm={() => void confirmUnbindIdentity()}
      />
    </div>
  );
}
