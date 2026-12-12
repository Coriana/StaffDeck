import { McpOAuthControl } from '../components/McpOAuthControl';
import { ApiOutlined, CheckOutlined, ExperimentOutlined, ToolOutlined } from '../icons';
import type { ReactNode } from 'react';
import { useEffect, useMemo, useState } from 'react';
import { useNavigate, useParams, useSearchParams } from 'react-router-dom';
import { Activity, Copy, FlaskConical, RotateCcw, TerminalSquare, Users, XCircle } from 'lucide-react';

import { api, TENANT_ID } from '../api/client';
import { isEnterpriseAdmin, type EnterpriseAuthUser } from '../auth';
import AppHeader from '@/components/AppHeader';
import CapabilityScopeLoading from '@/components/CapabilityScopeLoading';
import {
  CapabilityScopeBadge,
  CapabilityScopeControl,
  normalizeCapabilityScope,
} from '@/components/CapabilityScopeControl';
import { ConfirmDialog } from '@/components/ConfirmDialog';
import { DataTable, type DataTableColumn } from '@/components/DataTable';
import { Paginator } from '@/components/Paginator';
import { ResourceImportDialog } from '@/components/ResourceImportDialog';
import { StatCard } from '@/components/StatCard';
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
  Checkbox,
  Input,
  Select as UISelect,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
  Switch,
  Textarea,
} from '@/components/ui';
import { Button as UIButton } from '@/components/ui/button';
import { notify } from '@/components/ui/app-toast';
import { cn, formatCount } from '@/lib/utils';
import { announceEnterpriseCapabilityCatalogChange } from '@/lib/capability-catalog-events';
import {
  MENU_CONTENT_CLASS,
  MENU_ITEM_CLASS,
  MENU_ITEM_DANGER_CLASS,
  MOBILE_CARD_CLASS,
  SELECT_TRIGGER_CLASS,
  formatDateTime,
} from '@/lib/enterprise-ui';
import CodeBlock from '../components/CodeBlock';
import IconAdd from '../assets/icons/add.svg?react';
import IconArrowRight from '../assets/icons/arrow-right.svg?react';
import IconBriefcase from '../assets/icons/cap-briefcase.svg?react';
import IconChevronDown from '../assets/icons/chevron-down.svg?react';
import IconClear from '../assets/icons/field-clear.svg?react';
import IconEdit from '../assets/icons/edit.svg?react';
import IconMore from '../assets/icons/more.svg?react';
import IconRefresh from '../assets/icons/refresh.svg?react';
import IconSearch from '../assets/icons/search.svg?react';
import IconTool from '../assets/icons/plaza-tool.svg?react';
import IconTrash from '../assets/icons/trash.svg?react';
import {
  canManageEmployeeAgent,
  openGalleryAgentId,
  openGalleryImportSourceOptions,
  resourceCreatorName,
  visibleEmployeeAgents,
} from '../employee';
import { useClientPagination } from '../hooks/useClientPagination';
import { useToolTest } from '../hooks/useToolTest';
import { persistSharedAgentScope, isTeamScope, readEmployeeScope } from '../lib/agent-scope-storage';
import { StatusBadge } from './scheduled-tasks/StatusBadge';
import type {
  AgentProfileRead,
  A2ATaskRunRead,
  CapabilityScope,
  CodexA2AAdapterRead,
  ToolRead,
  MCPServerRead,
  MCPServerConnection,
  MCPDiscoverResponse,
  MCPSyncResponse,
  MCPAppsMode,
  MCPTransport,
  MCPDiscoveredTool,
} from '../types';

type ToolPageProps = {
  currentUser?: EnterpriseAuthUser;
  onLogout?: () => void;
};

const ENTERPRISE_AGENT_STORAGE_KEY = 'ultrarag_enterprise_agent_scope';
const TOOL_PAGE_SIZE = 10;
export const TOOL_FORM_INITIAL_VALUES = {
  tool_type: 'http' as 'http' | 'a2a' | 'mcp',
  method: 'POST',
  enabled: true,
  bucket: 'Uncategorized',
  headers: '{}',
  auth: '{}',
  mcp_config: '{}',
  input_schema: '{}',
  output_schema: '{}',
  timeout_seconds: 8,
  execution_mode: 'sync' as 'sync' | 'detached',
  async_strategy: 'staffdeck_worker' as 'staffdeck_worker' | 'provider_task',
  status_url: '',
  poll_interval_seconds: 5,
  task_id_field: 'taskId',
  status_field: 'status',
  result_field: 'result',
  status_mapping: '{\n  "queued": "accepted",\n  "processing": "working",\n  "succeeded": "completed",\n  "failed": "failed"\n}',
  max_tracking_seconds: 86400,
  capability_scope: 'general' as CapabilityScope,
};

type ToolFormValues = typeof TOOL_FORM_INITIAL_VALUES & {
  name?: string;
  display_name?: string;
  description?: string;
  allowed_skills?: string;
  url?: string;
};

const TRANSPORT_OPTIONS: { value: MCPTransport; label: string; hint: string }[] = [
  { value: 'streamable_http', label: 'Streamable HTTP', hint: 'Connect to a remote MCP server over HTTP or HTTPS' },
  { value: 'sse', label: 'SSE', hint: 'Connect to a remote MCP server using server-sent events' },
  { value: 'stdio', label: 'Stdio (Local Command)', hint: 'Start a local process and communicate through standard input and output.' },
  { value: 'builtin', label: 'Built-in Demo', hint: 'Use the built-in builtin. demo MCP for demonstration only' },
];

export default function ToolsPage({ currentUser, onLogout }: ToolPageProps = {}) {
  const [rows, setRows] = useState<ToolRead[]>([]);
  const [agentId, setAgentId] = useState(readEmployeeScope);
  const [isOverallAgent, setIsOverallAgent] = useState(true);
  const [agentScopeLoaded, setAgentScopeLoaded] = useState(false);
  const [bucketFilter, setBucketFilter] = useState('__all__');
  const [searchText, setSearchText] = useState('');
  const [loading, setLoading] = useState(false);
  const [agents, setAgents] = useState<AgentProfileRead[]>([]);
  const [importOpen, setImportOpen] = useState(false);
  const [importMode, setImportMode] = useState<'plaza' | 'employee'>('plaza');
  const [importTargetAgentId, setImportTargetAgentId] = useState('');
  const [importSourceAgentId, setImportSourceAgentId] = useState('');
  const [importSourceTools, setImportSourceTools] = useState<ToolRead[]>([]);
  const [importSelectedToolIds, setImportSelectedToolIds] = useState<string[]>([]);
  const [importLoading, setImportLoading] = useState(false);
  const [deleteTarget, setDeleteTarget] = useState<ToolRead | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [servers, setServers] = useState<MCPServerRead[]>([]);
  const [serverDeleteTarget, setServerDeleteTarget] = useState<MCPServerRead | null>(null);
  const [deletingServer, setDeletingServer] = useState(false);
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();

  const pageTitle = isOverallAgent ? 'Tool Marketplace' : 'Tools';
  const listLabel = isOverallAgent ? 'Tool Marketplace List' : 'Employee Tools';
  const currentAgent = useMemo(() => agents.find((item) => item.id === agentId), [agents, agentId]);
  const canManageCurrentScope = currentAgent
    ? canManageEmployeeAgent(currentAgent, currentUser)
    : isEnterpriseAdmin(currentUser) && isOverallAgent;
  const canOpenCreateMenu = canManageCurrentScope;

  const agentQuery = agentId ? `&agent_id=${encodeURIComponent(agentId)}` : '';
  const load = () => {
    if (!agentScopeLoaded) {
      setRows([]);
      return Promise.resolve();
    }
    setLoading(true);
    return Promise.all([
      api.get<ToolRead[]>(`/api/enterprise/tools?tenant_id=${TENANT_ID}${agentQuery}`),
      api
        .get<MCPServerRead[]>(`/api/enterprise/mcp-servers?tenant_id=${TENANT_ID}`)
        .catch(() => [] as MCPServerRead[]),
    ])
      .then(([toolRows, serverRows]) => {
        setRows(toolRows);
        setServers(serverRows);
      })
      .catch((error) => notify.error(error instanceof Error ? error.message : 'Failed to load tools'))
      .finally(() => setLoading(false));
  };

  useEffect(() => {
    if (!agentScopeLoaded) return;
    void load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [agentQuery, agentScopeLoaded]);

  useEffect(() => {
    const loadAgentScope = async () => {
      try {
        const agents = await api.get<AgentProfileRead[]>(`/api/enterprise/agents?tenant_id=${TENANT_ID}`);
        setAgents(agents);
        const exactSelectedAgent = agents.find((agent) => agent.id === agentId) || null;
        const selectedAgent = exactSelectedAgent || agents.find((agent) => agent.is_overall) || null;
        if (agentId && !exactSelectedAgent) {
          setAgentId(selectedAgent?.id || '');
        }
        setIsOverallAgent(Boolean(selectedAgent?.is_overall));
        setAgentScopeLoaded(true);
      } catch {
        setIsOverallAgent(true);
        setAgentScopeLoaded(true);
      }
    };
    void loadAgentScope();
  }, [agentId]);

  useEffect(() => {
    const onScopeChange = (event: Event) => {
      const next = (event as CustomEvent<{ agentId?: string }>).detail?.agentId || '';
      setAgentId(next && !isTeamScope(next) ? next : readEmployeeScope());
    };
    window.addEventListener('ultrarag-enterprise-agent-scope-change', onScopeChange);
    return () => window.removeEventListener('ultrarag-enterprise-agent-scope-change', onScopeChange);
  }, []);

  useEffect(() => {
    if (searchParams.get('add') !== 'plaza') return;
    if (!agentScopeLoaded) return;
    const resourceId = searchParams.get('resourceId') || undefined;
    void openImportTools('plaza', resourceId);
    const next = new URLSearchParams(searchParams);
    next.delete('add');
    next.delete('resourceId');
    setSearchParams(next, { replace: true });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [agentScopeLoaded, isOverallAgent, searchParams, setSearchParams]);

  const visibleRows = useMemo(() => (isOverallAgent ? rows : rows.filter((row) => row.enabled)), [isOverallAgent, rows]);
  const bucketStats = useMemo(() => buildBucketStats(visibleRows), [visibleRows]);
  const bucketSelectOptions = useMemo(
    () => [
      { value: '__all__', label: 'All Categories' },
      ...bucketStats.map((item) => ({ value: item.bucket, label: `${item.bucket} (${item.total})` })),
    ],
    [bucketStats],
  );
  const filteredRows = useMemo(() => {
    const text = searchText.trim().toLowerCase();
    return visibleRows.filter((row) => {
      const bucketMatch = bucketFilter === '__all__' || (row.bucket || 'Uncategorized') === bucketFilter;
      if (!bucketMatch) return false;
      if (!text) return true;
      return [
        row.name,
        row.display_name || '',
        row.description || '',
        row.bucket || '',
        row.url,
        resourceCreatorName(row),
      ].some((value) => value.toLowerCase().includes(text));
    });
  }, [bucketFilter, searchText, visibleRows]);

  const pagination = useClientPagination(filteredRows, TOOL_PAGE_SIZE, `${searchText}|${bucketFilter}|${isOverallAgent}`);

  const stats = useMemo(
    () => ({
      total: visibleRows.length,
      enabled: visibleRows.filter((row) => row.enabled).length,
      buckets: bucketStats.length,
    }),
    [visibleRows, bucketStats],
  );

  // Count only the tools this employee imported from each tenant server.
  const agentServerToolCounts = useMemo(() => {
    const counts = new Map<string, number>();
    for (const row of rows) {
      if (!row.mcp_server_id) continue;
      counts.set(row.mcp_server_id, (counts.get(row.mcp_server_id) || 0) + 1);
    }
    return counts;
  }, [rows]);
  const visibleServers = useMemo(
    () => (isOverallAgent ? servers : servers.filter((row) => agentServerToolCounts.has(row.id))),
    [agentServerToolCounts, isOverallAgent, servers],
  );
  const serverToolCount = (row: MCPServerRead) =>
    isOverallAgent ? row.tool_count : agentServerToolCounts.get(row.id) || 0;

  async function confirmDelete() {
    const row = deleteTarget;
    if (!row) return;
    setDeleting(true);
    try {
      const agentSuffix = agentId ? `&agent_id=${encodeURIComponent(agentId)}` : '';
      await api.delete(`/api/enterprise/tools/${row.id}?tenant_id=${TENANT_ID}${agentSuffix}`);
      notify.success(isOverallAgent ? 'Deleted Tool' : 'Removed from Current Employee');
      announceEnterpriseCapabilityCatalogChange({
        resourceType: 'tool',
        agentId: agentId || undefined,
      });
      setDeleteTarget(null);
      await load();
    } catch (error) {
      notify.error(error instanceof Error ? error.message : isOverallAgent ? 'Delete Failed' : 'Remove Failed');
    } finally {
      setDeleting(false);
    }
  }

  function handleCreateAction(key: string) {
    if (key === 'blank') {
      navigate('/enterprise/tools/new');
      return;
    }
    if (key === 'mcp') {
      navigate('/enterprise/tools/mcp/new');
      return;
    }
    if (key === 'plaza') {
      void openImportTools('plaza');
      return;
    }
    if (key === 'employee') {
      void openImportTools('employee');
    }
  }

  async function confirmDeleteServer() {
    const row = serverDeleteTarget;
    if (!row || deletingServer) return;
    setDeletingServer(true);
    try {
      await api.delete(
        `/api/enterprise/mcp-servers/${row.id}?tenant_id=${TENANT_ID}${agentQuery}&remove_tools=true`,
      );
      notify.success(isOverallAgent ? 'Deleted' : 'Removed from Current Employee');
      announceEnterpriseCapabilityCatalogChange({
        resourceType: 'tool',
        agentId: agentId || undefined,
      });
      setServerDeleteTarget(null);
      void load();
    } catch (error) {
      notify.error(error instanceof Error ? error.message : isOverallAgent ? 'Delete Failed' : 'Remove Failed');
    } finally {
      setDeletingServer(false);
    }
  }

  async function openImportTools(mode: 'plaza' | 'employee' = 'plaza', selectedResourceId?: string) {
    try {
      const agentRows = agents.length
        ? agents
        : await api.get<AgentProfileRead[]>(`/api/enterprise/agents?tenant_id=${TENANT_ID}`);
      setAgents(agentRows);
      setImportMode(mode);
      const targetCandidates = importTargetCandidates(agentRows);
      const nextTargetAgentId =
        targetCandidates.find((item) => item.id === agentId)?.id
        || targetCandidates[0]?.id
        || '';
      if (!nextTargetAgentId) {
        notify.warning('Create or select a digital employee before copying a tool.');
        return;
      }
      setImportTargetAgentId(nextTargetAgentId);
      const firstSource = mode === 'plaza'
        ? openGalleryAgentId(agentRows)
        : visibleEmployeeAgents(agentRows, currentUser, { activeOnly: true, excludeAgentId: nextTargetAgentId })[0]?.id || '';
      setImportSourceAgentId(firstSource);
      setImportSelectedToolIds([]);
      setImportOpen(true);
      if (firstSource) {
        const sourceRows = await loadImportSourceTools(firstSource);
        if (selectedResourceId && sourceRows.some((item) => item.id === selectedResourceId)) {
          setImportSelectedToolIds([selectedResourceId]);
        }
      } else {
        setImportSourceTools([]);
      }
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Failed to load employee');
    }
  }

  async function loadImportSourceTools(sourceAgentId: string): Promise<ToolRead[]> {
    setImportSourceTools([]);
    setImportSelectedToolIds([]);
    if (!sourceAgentId) return [];
    try {
      const sourceRows = await api.get<ToolRead[]>(
        `/api/enterprise/tools?tenant_id=${TENANT_ID}&agent_id=${encodeURIComponent(sourceAgentId)}`,
      );
      const enabledRows = sourceRows.filter((item) => item.enabled);
      setImportSourceTools(enabledRows);
      return enabledRows;
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Failed to load source tool');
      return [];
    }
  }

  async function submitImportTools() {
    const targetAgentId = importTargetAgentId || (!isOverallAgent ? agentId : '');
    if (!targetAgentId) {
      notify.warning('Select the target digital employee');
      return;
    }
    if (!importSourceAgentId) {
      notify.warning(importMode === 'plaza' ? 'Select the Marketplace' : 'Select an employee to copy from');
      return;
    }
    if (importSelectedToolIds.length === 0) {
      notify.warning('Select a tool to copy');
      return;
    }
    setImportLoading(true);
    try {
      const result = await api.post<{ imported: Array<Record<string, unknown>>; missing: Array<Record<string, unknown>> }>(
        `/api/enterprise/agents/${targetAgentId}/resources/import`,
        {
          tenant_id: TENANT_ID,
          source_agent_id: importSourceAgentId,
          resource_type: 'tool',
          resource_ids: importSelectedToolIds,
        },
      );
      const importedCount = result.imported?.length || 0;
      const missingCount = result.missing?.length || 0;
      notify.success(`Copied ${formatCount(importedCount, 'tool')}${missingCount ? `; ${missingCount} not copied` : ''}.`);
      announceEnterpriseCapabilityCatalogChange({
        resourceType: 'tool',
        agentId: agentId || undefined,
      });
      setImportOpen(false);
      if (targetAgentId !== agentId) {
        persistSharedAgentScope(targetAgentId);
        window.dispatchEvent(new CustomEvent('ultrarag-enterprise-agent-scope-change', { detail: { agentId: targetAgentId } }));
        setAgentId(targetAgentId);
      } else {
        await load();
      }
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Failed to copy tools');
    } finally {
      setImportLoading(false);
    }
  }

  function importTargetCandidates(agentRows: AgentProfileRead[] = agents): AgentProfileRead[] {
    return agentRows.filter((item) => (
      !item.is_overall
      && item.status === 'active'
      && canManageEmployeeAgent(item, currentUser)
    ));
  }

  function handleImportTargetChange(nextTargetAgentId: string) {
    setImportTargetAgentId(nextTargetAgentId);
    if (importMode !== 'employee' || importSourceAgentId !== nextTargetAgentId) return;
    const nextSource = visibleEmployeeAgents(agents, currentUser, {
      activeOnly: true,
      excludeAgentId: nextTargetAgentId,
    })[0]?.id || '';
    setImportSourceAgentId(nextSource);
    void loadImportSourceTools(nextSource);
  }

  function renderActions(row: ToolRead) {
    const isMcpChild = row.tool_type === 'mcp' && Boolean(row.mcp_server_id);
    return (
      <DropdownMenu>
        <DropdownMenuTrigger
          aria-label="Tool Actions"
          className="ml-auto grid size-7 place-items-center rounded-[8px] text-[#1a71ff] transition-colors outline-none hover:bg-black/5 hover:text-[#4a8dff] focus-visible:bg-black/5"
        >
          <IconMore className="size-3.5" />
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end" className={MENU_CONTENT_CLASS}>
          {canManageCurrentScope && !isMcpChild && (
            <DropdownMenuItem className={MENU_ITEM_CLASS} onSelect={() => navigate(`/enterprise/tools/${row.id}/edit`)}>
              <IconEdit />
              Edit
            </DropdownMenuItem>
          )}
          <DropdownMenuItem className={MENU_ITEM_CLASS} onSelect={() => navigate(`/enterprise/tools/${row.id}/test`)}>
            <FlaskConical />
            Test
          </DropdownMenuItem>
          {canManageCurrentScope && !isMcpChild && (
            <>
              <DropdownMenuSeparator className="my-[2px] bg-[#eef0f4]" />
              <DropdownMenuItem
                variant="destructive"
                className={MENU_ITEM_DANGER_CLASS}
                onSelect={() => setDeleteTarget(row)}
              >
                <IconTrash />
                {isOverallAgent ? 'Delete' : 'Remove'}
              </DropdownMenuItem>
            </>
          )}
        </DropdownMenuContent>
      </DropdownMenu>
    );
  }

  const columns: DataTableColumn<ToolRead>[] = [
    {
      key: 'name',
      title: 'Tool Name',
      width: 200,
      className: 'text-[#18181a]',
      render: (row) => (
        <div className="flex min-w-0 flex-col gap-[2px]">
          <span className="truncate font-medium leading-[18px] text-[#18181a]" title={row.display_name || row.name}>
            {row.display_name || row.name}
          </span>
          <span className="truncate text-[#858b9c]" title={row.name}>
            {row.name}
          </span>
        </div>
      ),
    },
    {
      key: 'bucket',
      title: 'Category',
      width: 130,
      render: (row) => <StatusBadge tone="gray">{row.bucket || 'Uncategorized'}</StatusBadge>,
    },
    {
      key: 'type',
      title: 'Type',
      width: 90,
      render: (row) => (
        <StatusBadge tone={row.tool_type === 'mcp' || row.tool_type === 'a2a' ? 'blue' : 'gray'}>{row.tool_type === 'mcp' ? 'MCP' : row.tool_type === 'a2a' ? 'A2A' : 'HTTP'}</StatusBadge>
      ),
    },
    {
      key: 'capability_scope',
      title: 'Capability Scope',
      width: 105,
      render: (row) => <CapabilityScopeBadge value={row.capability_scope} />,
    },
    {
      key: 'creator',
      title: 'Creator',
      width: 120,
      render: (row) => (
        <span className="block truncate text-[#858b9c]" title={resourceCreatorName(row)}>
          {resourceCreatorName(row) || '-'}
        </span>
      ),
    },
    { key: 'method', title: 'Method', width: 96, render: (row) => row.method },
    {
      key: 'url',
      title: 'URL',
      className: 'whitespace-normal',
      render: (row) => <span className="line-clamp-1 wrap-break-word text-[#858b9c]">{row.url}</span>,
    },
    {
      key: 'enabled',
      title: 'Status',
      width: 90,
      render: (row) => (
        <StatusBadge tone={row.enabled ? 'green' : 'gray'}>{row.enabled ? 'Enabled' : 'Disabled'}</StatusBadge>
      ),
    },
    {
      key: 'actions',
      title: 'Actions',
      width: 70,
      align: 'right',
      render: (row) => renderActions(row),
    },
  ];

  const serverColumns: DataTableColumn<MCPServerRead>[] = [
    {
      key: 'name',
      title: 'Name',
      width: 240,
      render: (row) => (
        <div className="flex min-w-0 flex-col gap-[4px]">
          <span className="flex w-full min-w-0 items-center gap-[6px]">
            <span className="min-w-0 flex-1 truncate font-medium leading-[18px] text-[#18181a]" title={row.display_name || row.name}>
              {row.display_name || row.name}
            </span>
            <span className="shrink-0">
              <StatusBadge tone="blue">Tool Set</StatusBadge>
            </span>
          </span>
          <span className="truncate text-[#858b9c]" title={row.name}>
            {row.name}
          </span>
        </div>
      ),
    },
    {
      key: 'transport',
      title: 'Connection Method',
      width: 140,
      render: (row) => <StatusBadge tone="gray">{transportLabel(row.connection.transport)}</StatusBadge>,
    },
    {
      key: 'apps_mode',
      title: 'MCP Apps',
      width: 112,
      render: (row) => (
        <StatusBadge tone={row.apps_mode === 'auto' ? 'blue' : 'gray'}>
          {row.apps_mode === 'auto'
            ? row.apps_negotiated ? 'Negotiated' : 'Pending negotiation'
            : 'Disabled'}
        </StatusBadge>
      ),
    },
    {
      key: 'capability_scope',
      title: 'Capability Scope',
      width: 105,
      render: (row) => <CapabilityScopeBadge value={row.capability_scope} />,
    },
    {
      key: 'endpoint',
      title: 'Endpoint',
      className: 'whitespace-normal',
      render: (row) => (
        <span className="line-clamp-1 wrap-break-word text-[#858b9c]">{serverEndpoint(row.connection)}</span>
      ),
    },
    {
      key: 'oauth',
      title: 'Personal OAuth authorization',
      width: 220,
      render: (row) => ['streamable_http', 'sse'].includes(row.connection.transport)
        ? <McpOAuthControl serverId={row.id} /> : null,
    },
    {
      key: 'tool_count',
      title: 'Tool Count',
      width: 110,
      render: (row) => <span className="text-[#858b9c]">{formatCount(serverToolCount(row), 'tool')}</span>,
    },
    {
      key: 'enabled',
      title: 'Status',
      width: 90,
      render: (row) => (
        <StatusBadge tone={row.enabled ? 'green' : 'gray'}>{row.enabled ? 'Enabled' : 'Disabled'}</StatusBadge>
      ),
    },
    {
      key: 'actions',
      title: 'Actions',
      width: 160,
      align: 'right',
      render: (row) => (
        <div className="flex items-center justify-end gap-[8px]">
          <UIButton
            variant="outline"
            size="sm"
            onClick={() => navigate(`/enterprise/tools/mcp/${row.id}/edit`)}
            disabled={!canManageCurrentScope}
            className={RETURN_BUTTON_CLASS}
          >
            <IconRefresh className="size-[14px] shrink-0" />
            Discover/Sync
          </UIButton>
          {canManageCurrentScope && (
            <UIButton
              variant="outline"
              size="sm"
              onClick={() => setServerDeleteTarget(row)}
              className={cn(RETURN_BUTTON_CLASS, 'text-[#e5484d] hover:text-[#e5484d]')}
            >
              {isOverallAgent ? 'Delete' : 'Remove'}
            </UIButton>
          )}
        </div>
      ),
    },
  ];

  const renderMobileCard = (row: ToolRead) => (
    <article className={MOBILE_CARD_CLASS} key={row.id}>
      <div className="flex min-w-0 items-start justify-between gap-[10px]">
        <div className="min-w-0">
          <strong className="block truncate text-[14px] font-semibold text-[#18181a]">
            {row.display_name || row.name}
          </strong>
          <span className="mt-[2px] block truncate text-[12px] text-[#858b9c]">{row.name}</span>
          <span className="mt-[2px] block truncate text-[12px] text-[#858b9c]">Creator: {resourceCreatorName(row) || '-'}</span>
        </div>
        {renderActions(row)}
      </div>
      <div className="mt-[8px] flex flex-wrap items-center gap-[6px]">
        <StatusBadge tone="gray">{row.bucket || 'Uncategorized'}</StatusBadge>
        <StatusBadge tone={row.tool_type === 'mcp' || row.tool_type === 'a2a' ? 'blue' : 'gray'}>{row.tool_type === 'mcp' ? 'MCP' : row.tool_type === 'a2a' ? 'A2A' : 'HTTP'}</StatusBadge>
        <CapabilityScopeBadge value={row.capability_scope} />
        <StatusBadge tone={row.enabled ? 'green' : 'gray'}>{row.enabled ? 'Enabled' : 'Disabled'}</StatusBadge>
      </div>
      <p className="mt-[8px] line-clamp-1 wrap-break-word text-[12px] text-[#858b9c]">
        {row.method} · {row.url}
      </p>
    </article>
  );

  const listEmptyText = isOverallAgent
    ? canManageCurrentScope ? 'No tools yet. Click "Add" to create one.' : 'No tools'
    : 'No tools for the current employee.';

  if (!agentScopeLoaded) return <CapabilityScopeLoading />;

  return (
    <div className="min-h-full box-border px-[48px] pt-[32px] pb-[43px] max-[900px]:px-[16px]">
      <AppHeader onLogout={onLogout} userName={currentUser?.username} title={pageTitle} />

      <div className="mt-[20px] mb-[16px] flex items-center justify-end gap-[12px]">
        <UIButton
          variant="outline"
          onClick={() => void load()}
          disabled={loading}
          className="h-[34px] gap-[4px] rounded-[10px] border-[0.5px] border-[#e3e7f1] bg-white px-[20px] text-[12px] font-normal text-[#757f9c] hover:border-[#cbd3e6] hover:bg-white hover:text-[#18181a]"
        >
          <IconRefresh className={cn('size-[14px]', loading && 'animate-spin')} />
          Refresh
        </UIButton>
        {canOpenCreateMenu && (
          <DropdownMenu>
            <DropdownMenuTrigger data-guide-target="tools-create" className="flex h-[34px] items-center gap-[4px] rounded-[10px] bg-[#18181a] px-[20px] text-[12px] font-normal text-white outline-none transition-colors hover:bg-[#303030]">
              <IconAdd className="size-[14px]" />
              Add
              <IconChevronDown className="size-[12px]" />
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end" className={MENU_CONTENT_CLASS}>
              {canManageCurrentScope && (
                <DropdownMenuItem className={MENU_ITEM_CLASS} onSelect={() => handleCreateAction('blank')}>
                  <IconAdd />
                  New Blank Tool
                </DropdownMenuItem>
              )}
              {!isOverallAgent && (
                <DropdownMenuItem className={MENU_ITEM_CLASS} onSelect={() => handleCreateAction('plaza')}>
                  <Copy />
                  Copy from Marketplace
                </DropdownMenuItem>
              )}
              {!isOverallAgent && (
                <DropdownMenuItem className={MENU_ITEM_CLASS} onSelect={() => handleCreateAction('employee')}>
                  <FlaskConical />
                  Copy from Digital Employee
                </DropdownMenuItem>
              )}
            </DropdownMenuContent>
          </DropdownMenu>
        )}
      </div>

      <div className="flex flex-col gap-[24px] rounded-[20px_20px_0_0] bg-white p-[18px_18px_24px_18px] shadow-[0_-4px_16px_0_rgba(0,0,0,0.05)]">
        <div className="flex flex-wrap items-stretch gap-[20px]" aria-label="Tool Statistics">
          <StatCard label="Total Tools" value={stats.total} className="basis-[220px]" />
          <StatCard label="Enabled" value={stats.enabled} tone="green" className="basis-[220px]" />
          <StatCard label="Categories" value={stats.buckets} className="basis-[220px]" />
        </div>

        {visibleServers.length > 0 && (
          <div className="flex flex-col gap-[18px]">
            <div className="flex items-center gap-[6px] px-[12px] text-[#757f9c]">
              <ApiOutlined className="size-[14px] shrink-0" />
              <span className="text-[14px] font-normal leading-none">MCP Server (Tool Set)</span>
            </div>
            <div className="hidden md:block">
              <DataTable
                aria-label="MCP Server List"
                columns={serverColumns}
                data={visibleServers}
                rowKey={(row) => row.id}
                loading={loading}
                emptyText="No MCP server"
              />
            </div>
            <div className="grid gap-[10px] md:hidden">
              {visibleServers.map((row) => (
                <article className={MOBILE_CARD_CLASS} key={row.id}>
                  <div className="flex min-w-0 items-start justify-between gap-[10px]">
                    <div className="min-w-0">
                      <strong className="block truncate text-[14px] font-semibold text-[#18181a]">
                        {row.display_name || row.name}
                      </strong>
                      <span className="mt-[2px] block truncate text-[12px] text-[#858b9c]">{row.name}</span>
                    </div>
                    <span className="shrink-0">
                      <StatusBadge tone="blue">Tool Set</StatusBadge>
                    </span>
                  </div>
                  <div className="mt-[8px] flex flex-wrap items-center gap-[6px]">
                    <StatusBadge tone="gray">{transportLabel(row.connection.transport)}</StatusBadge>
                    <CapabilityScopeBadge value={row.capability_scope} />
                    <StatusBadge tone={row.enabled ? 'green' : 'gray'}>{row.enabled ? 'Enabled' : 'Disabled'}</StatusBadge>
                    <StatusBadge tone="gray">{formatCount(serverToolCount(row), 'tool')}</StatusBadge>
                  </div>
                  <p className="mt-[8px] line-clamp-1 wrap-break-word text-[12px] text-[#858b9c]">
                    {serverEndpoint(row.connection)}
                  </p>
                  <div className="mt-[10px] flex items-center gap-[8px]">
                    <UIButton
                      variant="outline"
                      size="sm"
                      onClick={() => navigate(`/enterprise/tools/mcp/${row.id}/edit`)}
                      className={RETURN_BUTTON_CLASS}
                    >
                      <IconRefresh className="size-[14px] shrink-0" />
                      Discover/Sync
                    </UIButton>
                    {canManageCurrentScope && (
                      <UIButton
                        variant="outline"
                        size="sm"
                        onClick={() => setServerDeleteTarget(row)}
                        className={cn(RETURN_BUTTON_CLASS, 'text-[#e5484d] hover:text-[#e5484d]')}
                      >
                        {isOverallAgent ? 'Delete' : 'Remove'}
                      </UIButton>
                    )}
                  </div>
                </article>
              ))}
            </div>
          </div>
        )}

        <div className="flex flex-col gap-[18px]">
          <div className="flex items-center gap-[6px] px-[12px] text-[#757f9c]">
            <IconBriefcase className="size-[14px] shrink-0" />
            <span className="text-[14px] font-normal leading-none">{listLabel}</span>
          </div>

          <div className="flex flex-wrap items-center gap-[16px]">
            <label className="flex h-[34px] w-[300px] items-center gap-[8px] overflow-hidden rounded-[10px] border-[0.5px] border-[#e3e7f1] bg-white px-[12px] transition-colors focus-within:border-[#18181a] max-[900px]:w-full">
              <IconSearch className="size-[14px] shrink-0 text-[#858b9c]" />
              <input
                autoComplete="off"
                data-1p-ignore="true"
                data-lpignore="true"
                data-bwignore="true"
                value={searchText}
                placeholder="Search by name, description, URL or category"
                onChange={(event) => setSearchText(event.target.value)}
                className="h-full min-w-0 flex-1 bg-transparent text-[12px] text-[#17191f] outline-none placeholder:text-[#c0c6d4]"
              />
              {searchText && (
                <button
                  type="button"
                  aria-label="Clear Search"
                  onClick={() => setSearchText('')}
                  className="grid size-[16px] shrink-0 place-items-center text-[#c0c6d4] hover:text-[#858b9c]"
                >
                  <IconClear className="size-[14px]" />
                </button>
              )}
            </label>
            <UISelect value={bucketFilter} onValueChange={setBucketFilter}>
              <SelectTrigger className={cn(SELECT_TRIGGER_CLASS, 'w-[180px]')} aria-label="Filter by category">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {bucketSelectOptions.map((item) => (
                  <SelectItem key={item.value} value={item.value}>
                    {item.label}
                  </SelectItem>
                ))}
              </SelectContent>
            </UISelect>
          </div>

          <div className="grid gap-[10px] md:hidden">
            {filteredRows.length ? (
              pagination.pagedItems.map(renderMobileCard)
            ) : (
              <div className="py-[40px] text-center text-[13px] text-[#858b9c]">{listEmptyText}</div>
            )}
          </div>

          <div className="hidden md:block">
            <DataTable
              aria-label="Tool List"
              columns={columns}
              data={pagination.pagedItems}
              rowKey={(row) => row.id}
              loading={loading}
              emptyText={listEmptyText}
            />
          </div>

          {filteredRows.length > 0 && (
            <Paginator
              aria-label="Tool Pagination"
              className="mt-0 mb-[6px]"
              page={pagination.page}
              pageCount={pagination.pageCount}
              onChange={pagination.setPage}
            />
          )}
        </div>
      </div>

      <ResourceImportDialog
        open={importOpen}
        loading={importLoading}
        icon={<IconTool className="size-[14px] shrink-0" />}
        title={importMode === 'plaza' ? 'Copy tools from Marketplace' : 'Copy tools from a digital employee'}
        targetLabel="Copy to"
        targetPlaceholder="Select Target Employee"
        targets={importTargetCandidates().map((item) => ({ value: item.id, label: item.name }))}
        targetId={importTargetAgentId}
        sourcePlaceholder={importMode === 'plaza' ? 'Select Marketplace' : 'Select Copy Source'}
        sources={importMode === 'plaza'
          ? openGalleryImportSourceOptions(agents, 'Marketplace')
          : visibleEmployeeAgents(agents, currentUser, { activeOnly: true, excludeAgentId: importTargetAgentId })
            .map((item) => ({ value: item.id, label: item.name }))}
        sourceId={importSourceAgentId}
        itemsLabel="Select Tools"
        items={importSourceTools.map((item) => ({
          id: item.id,
          label: (
            <>
              {item.display_name || item.name}
              <span className="text-[#858b9c]"> · {item.name}</span>
            </>
          ),
        }))}
        selectedIds={importSelectedToolIds}
        emptyText="No tools are available to copy."
        note={
          importMode === 'plaza'
            ? 'Copy a tool from the Marketplace and assign it to the current employee.'
            : 'Copy a tool from another employee. Only tools you can copy are listed.'
        }
        onTargetChange={handleImportTargetChange}
        onSourceChange={(value) => {
          setImportSourceAgentId(value);
          void loadImportSourceTools(value);
        }}
        onSelectedChange={setImportSelectedToolIds}
        onClose={() => setImportOpen(false)}
        onSubmit={() => void submitImportTools()}
      />

      <ConfirmDialog
        open={Boolean(deleteTarget)}
        onOpenChange={(open) => !open && setDeleteTarget(null)}
        loading={deleting}
        title={deleteTarget ? `${isOverallAgent ? 'Delete' : 'Remove'} tool “${deleteTarget.display_name || deleteTarget.name}”?` : ''}
        description={
          isOverallAgent
            ? 'After deletion, skills that reference this tool can no longer call it. This action cannot be undone.'
            : 'Removing this tool from the current employee does not delete the original tool from the Tool Marketplace.'
        }
        confirmText={isOverallAgent ? 'Delete' : 'Remove'}
        onConfirm={() => void confirmDelete()}
      />

      <ConfirmDialog
        open={Boolean(serverDeleteTarget)}
        onOpenChange={(open) => {
          if (!open) setServerDeleteTarget(null);
        }}
        loading={deletingServer}
        title={
          serverDeleteTarget
            ? `${isOverallAgent ? 'Delete' : 'Remove'} MCP server “${serverDeleteTarget.display_name || serverDeleteTarget.name}”?`
            : ''
        }
        description={
          isOverallAgent
            ? `Its ${serverDeleteTarget ? serverToolCount(serverDeleteTarget) : 0} imported tools will also be deleted. This action cannot be undone.`
            : `This removes ${serverDeleteTarget ? serverToolCount(serverDeleteTarget) : 0} tools from the current employee. The toolset itself and other employees are not affected.`
        }
        confirmText={isOverallAgent ? 'Delete' : 'Remove'}
        onConfirm={() => void confirmDeleteServer()}
      />
    </div>
  );
}

export function ToolNewPage(props: ToolPageProps = {}) {
  return <ToolEditorPage mode="new" {...props} />;
}

export function ToolEditPage(props: ToolPageProps = {}) {
  return <ToolEditorPage mode="edit" {...props} />;
}

export function McpServerNewPage(props: ToolPageProps = {}) {
  return <McpServerEditorPage mode="new" {...props} />;
}

export function McpServerEditPage(props: ToolPageProps = {}) {
  return <McpServerEditorPage mode="edit" {...props} />;
}

/**
 * Switch between creating an HTTP tool and an MCP server.
 * Each option opens its own creation page.
 */
function ToolTypeSwitcher({ active, onProtocolChange }: { active: 'http' | 'a2a' | 'mcp'; onProtocolChange?: (protocol: 'http' | 'a2a') => void }) {
  const navigate = useNavigate();
  const options: { value: 'http' | 'a2a' | 'mcp'; label: string; hint: string; to: string }[] = [
    { value: 'http', label: 'HTTP Tool', hint: 'Configure an HTTP endpoint as a tool', to: '/enterprise/tools/new' },
    { value: 'a2a', label: 'A2A Agent', hint: 'Call a remote agent through A2A SendMessage', to: '/enterprise/tools/new' },
    { value: 'mcp', label: 'MCP Server', hint: 'Connect to an MCP server to discover and sync its tools', to: '/enterprise/tools/mcp/new' },
  ];
  return (
    <div className="mb-[16px] flex flex-col gap-[8px]">
      <span className={FIELD_LABEL_CLASS}>Tool Type</span>
      <div className="flex flex-wrap gap-[10px]">
        {options.map((option) => {
          const isActive = option.value === active;
          return (
            <button
              key={option.value}
              type="button"
              onClick={() => {
                if (option.value === 'mcp') navigate(option.to);
                else if (onProtocolChange) onProtocolChange(option.value);
                else navigate(`${option.to}?type=${option.value}`);
              }}
              className={cn(
                'relative flex min-w-[200px] flex-1 items-start gap-[10px] rounded-[12px] border px-[16px] py-[12px] text-left transition-all',
                isActive
                  ? 'border-[#18181a] bg-[#18181a] shadow-[0_4px_12px_0_rgba(24,24,26,0.18)]'
                  : 'border-[#e3e7f1] bg-white hover:border-[#cbd3e6] hover:bg-[#fafbfc]',
              )}
              aria-pressed={isActive}
            >
              <span
                className={cn(
                  'flex size-[28px] shrink-0 items-center justify-center rounded-[8px]',
                  isActive ? 'bg-white/15 text-white' : 'bg-[#f2f3f7] text-[#757f9c]',
                )}
              >
                {option.value === 'mcp' ? <ApiOutlined className="size-[15px] shrink-0" /> : <IconTool className="size-[15px] shrink-0" />}
              </span>
              <span className="flex min-w-0 flex-1 flex-col gap-[2px]">
                <span className={cn('text-[13px] font-semibold', isActive ? 'text-white' : 'text-[#18181a]')}>
                  {option.label}
                </span>
                <span className={cn('text-[12px] leading-[1.5]', isActive ? 'text-white/70' : 'text-[#858b9c]')}>
                  {option.hint}
                </span>
              </span>
              {isActive && (
                <span className="absolute top-[10px] right-[10px] flex size-[16px] shrink-0 items-center justify-center rounded-full bg-white text-[#18181a]">
                  <CheckOutlined className="size-[10px] shrink-0" />
                </span>
              )}
            </button>
          );
        })}
      </div>
    </div>
  );
}

function ToolEditorPage({ mode, currentUser, onLogout }: { mode: 'new' | 'edit' } & ToolPageProps) {
  const [values, setValues] = useState<ToolFormValues>({ ...TOOL_FORM_INITIAL_VALUES });
  const [tool, setTool] = useState<ToolRead | null>(null);
  const [loading, setLoading] = useState(false);
  const [bucketOptions, setBucketOptions] = useState<{ value: string; label: string }[]>([{ value: 'Uncategorized', label: 'Uncategorized' }]);
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const { toolId } = useParams();
  const isEdit = mode === 'edit';
  const requestedToolType = searchParams.get('type') === 'a2a' ? 'a2a' : 'http';

  const setField = <K extends keyof ToolFormValues>(name: K, value: ToolFormValues[K]) =>
    setValues((prev) => ({ ...prev, [name]: value }));

  useEffect(() => {
    void loadBucketOptions().then(setBucketOptions);
  }, []);

  useEffect(() => {
    if (!isEdit) {
      setValues({ ...TOOL_FORM_INITIAL_VALUES, tool_type: requestedToolType });
      setTool(null);
      return;
    }
    if (!toolId) return;
    setLoading(true);
    const agentQuery = currentAgentQuery();
    api
      .get<ToolRead>(`/api/enterprise/tools/${toolId}?tenant_id=${TENANT_ID}${agentQuery}`)
      .then((row) => {
        setTool(row);
        setValues(toolToFormValues(row));
      })
      .catch((error) => notify.error(error instanceof Error ? error.message : 'Failed to load tools'))
      .finally(() => setLoading(false));
  }, [isEdit, requestedToolType, toolId]);

  async function save() {
    if (!String(values.name || '').trim()) {
      notify.error('Enter Tool Name');
      return;
    }
    if (!String(values.url || '').trim()) {
      notify.error('Enter URL');
      return;
    }
    const payload = buildToolPayload(values);
    if (!payload) return;
    setLoading(true);
    try {
      const agentQuery = currentAgentQuery();
      const saved = isEdit && toolId
        ? await api.put<ToolRead>(`/api/enterprise/tools/${toolId}${agentQuery ? `?${agentQuery.slice(1)}` : ''}`, payload)
        : await api.post<ToolRead>(`/api/enterprise/tools${agentQuery ? `?${agentQuery.slice(1)}` : ''}`, payload);
      notify.success('Saved');
      announceEnterpriseCapabilityCatalogChange({
        resourceType: 'tool',
        agentId: readEmployeeScope() || undefined,
      });
      setTool(saved);
      setValues(toolToFormValues(saved));
      if (!isEdit) {
        navigate(`/enterprise/tools/${saved.id}/edit`, { replace: true });
      }
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Failed to Save');
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="min-h-full box-border px-[48px] pt-[32px] pb-[43px] max-[900px]:px-[16px]" aria-busy={loading}>
      <AppHeader
        onLogout={onLogout}
        userName={currentUser?.username}
        title={isEdit ? 'Edit Tools' : 'New Tool'}
        description={
          isEdit
            ? 'Edit the tool definition and validate the current configuration or saved version on the right.'
            : 'Choose a tool type and configure it. Use Test Connection to check the request and response before saving.'
        }
      />
      <div className="mt-[20px] mb-[16px] flex flex-wrap justify-end gap-[16px]">
        <UIButton variant="outline" onClick={() => navigate('/enterprise/tools')} className={RETURN_BUTTON_CLASS}>
          <IconArrowRight className="size-3.5 rotate-180" />
          Back to Tools
        </UIButton>
        {isEdit && tool && (
          <UIButton
            variant="outline"
            onClick={() => navigate(`/enterprise/tools/${tool.id}/test`)}
            className={RETURN_BUTTON_CLASS}
          >
            <ExperimentOutlined />
            Open Test Page
          </UIButton>
        )}
        <UIButton disabled={loading} onClick={() => void save()} className={PRIMARY_BUTTON_CLASS}>
          Save
        </UIButton>
      </div>
      {!isEdit && <ToolTypeSwitcher active={values.tool_type} onProtocolChange={(protocol) => setValues((previous) => ({ ...previous, tool_type: protocol, method: 'POST' }))} />}
      <div className="grid grid-cols-1 items-start gap-[20px] xl:grid-cols-2">
        <SectionCard title="Tool Definition" loading={loading && isEdit && !tool}>
          <ToolFormFields values={values} setField={setField} bucketOptions={bucketOptions} lockName={isEdit} />
        </SectionCard>
        <div className="flex w-full flex-col gap-[20px]">
          <ToolProbeCard values={values} />
          {isEdit && tool && <SavedToolTestCard tool={tool} />}
        </div>
      </div>
    </div>
  );
}

const CARD_CLASS =
  'rounded-[14px] border border-[#eceef1] bg-white';
const CARD_TITLE_CLASS = 'text-[14px] font-medium text-[#18181a]';
const FIELD_LABEL_CLASS = 'text-[13px] font-medium text-[#18181a]';
const SUBSECTION_TITLE_CLASS = 'text-[13px] font-medium text-[#18181a]';
const HINT_CLASS = 'text-[12px] leading-[1.55] text-[#858b9c]';
const MONO_INPUT_CLASS = 'font-mono text-[12px] leading-[1.65]';
const RETURN_BUTTON_CLASS =
  'h-8 gap-1 rounded-[10px] border-[0.5px] border-[#e3e7f1] bg-white px-5 text-[12px] font-normal text-[#757f9c] hover:border-[#cbd3e6] hover:bg-white hover:text-[#18181a]';
const PRIMARY_BUTTON_CLASS =
  'h-8 gap-1 rounded-[10px] bg-[#18181a] px-5 text-[12px] font-normal text-white hover:bg-[#303030]';

function SectionCard({
  title,
  extra,
  loading,
  children,
  className,
  bodyClassName,
}: {
  title?: ReactNode;
  extra?: ReactNode;
  loading?: boolean;
  children?: ReactNode;
  className?: string;
  bodyClassName?: string;
}) {
  return (
    <section className={cn(CARD_CLASS, 'overflow-hidden', className)}>
      {(title || extra) && (
        <div className="flex min-h-[54px] items-center justify-between gap-[12px] border-b border-[#eceef1] px-[20px] py-[10px]">
          <div className={cn('min-w-0', CARD_TITLE_CLASS)}>{title}</div>
          {extra ? <div className="shrink-0">{extra}</div> : null}
        </div>
      )}
      <div className={cn('p-[20px]', bodyClassName)}>
        {loading ? (
          <div className="py-[24px] text-center text-[13px] text-[#858b9c]">Loading…</div>
        ) : (
          children
        )}
      </div>
    </section>
  );
}

function Field({
  label,
  htmlFor,
  hint,
  className,
  children,
}: {
  label: string;
  htmlFor?: string;
  hint?: ReactNode;
  className?: string;
  children: ReactNode;
}) {
  return (
    <div className={cn('flex flex-col gap-[6px]', className)}>
      <label htmlFor={htmlFor} className={FIELD_LABEL_CLASS}>
        {label}
      </label>
      {children}
      {hint ? <span className={HINT_CLASS}>{hint}</span> : null}
    </div>
  );
}

export function ToolTestPage({ currentUser, onLogout }: ToolPageProps = {}) {
  const [tool, setTool] = useState<ToolRead | null>(null);
  const [loading, setLoading] = useState(false);
  const navigate = useNavigate();
  const { toolId } = useParams();

  useEffect(() => {
    if (!toolId) return;
    setLoading(true);
    const agentQuery = currentAgentQuery();
    api
      .get<ToolRead>(`/api/enterprise/tools/${toolId}?tenant_id=${TENANT_ID}${agentQuery}`)
      .then(setTool)
      .catch((error) => notify.error(error instanceof Error ? error.message : 'Failed to load tools'))
      .finally(() => setLoading(false));
  }, [toolId]);

  return (
    <div className="min-h-full box-border px-[48px] pt-[32px] pb-[43px] max-[900px]:px-[16px]" aria-busy={loading}>
      <AppHeader
        onLogout={onLogout}
        userName={currentUser?.username}
        title="Tool Test"
        description="Call the saved tool with test parameters to verify what the employee will receive during later calls."
      />
      <div className="mt-[20px] mb-[16px] flex flex-wrap justify-end gap-[16px]">
        <UIButton variant="outline" onClick={() => navigate('/enterprise/tools')} className={RETURN_BUTTON_CLASS}>
          <IconArrowRight className="size-3.5 rotate-180" />
          Back to Tools
        </UIButton>
        {tool && (
          <UIButton
            variant="outline"
            onClick={() => navigate(`/enterprise/tools/${tool.id}/edit`)}
            className={RETURN_BUTTON_CLASS}
          >
            <IconEdit className="size-3.5" />
            Edit Tools
          </UIButton>
        )}
      </div>
      <div className="grid grid-cols-1 items-start gap-[20px] xl:grid-cols-[minmax(0,1fr)_minmax(360px,440px)]">
        <SectionCard title="Tool Information" loading={loading && !tool} bodyClassName="flex flex-col gap-[16px]">
          {tool && (
            <>
              <div className="grid grid-cols-[58px_minmax(0,1fr)] items-start gap-[16px] rounded-[14px] border border-[#eceef1] bg-[#fafbfc] p-[16px]">
                <div className="grid size-[58px] place-items-center rounded-[16px] border border-[#eceef1] bg-white text-[24px] text-[#18181a]">
                  <ToolOutlined />
                </div>
                <div className="min-w-0">
                  <span className="text-[12px] font-semibold text-[#1a71ff]">{tool.bucket || 'Uncategorized'}</span>
                  <h4 className="my-[4px] text-[18px] font-semibold wrap-break-word text-[#18181a]">
                    {tool.display_name || tool.name}
                  </h4>
                  <p className="mb-[10px] text-[13px] leading-[1.65] wrap-break-word text-[#858b9c]">
                    {tool.description || 'No description'}
                  </p>
                  <div className="flex flex-wrap items-center gap-[6px]">
                    <StatusBadge tone={tool.tool_type === 'mcp' || tool.tool_type === 'a2a' ? 'blue' : 'gray'}>{toolTypeLabel(tool)}</StatusBadge>
                    <CapabilityScopeBadge value={tool.capability_scope} />
                    <StatusBadge tone={tool.enabled ? 'green' : 'gray'}>{tool.enabled ? 'Enabled' : 'Disabled'}</StatusBadge>
                    <StatusBadge tone="gray">{tool.method}</StatusBadge>
                  </div>
                </div>
              </div>

              {tool.tool_type === 'mcp' && tool.mcp_server_id && (
                <McpOAuthControl
                  key={tool.mcp_server_id}
                  serverId={tool.mcp_server_id}
                  agentId={readEmployeeScope() || undefined}
                />
              )}

              <div className="grid grid-cols-2 gap-[10px] md:grid-cols-4">
                {[
                  { label: 'Tool ID', value: tool.name },
                  { label: 'Input Field', value: schemaPropertyCount(tool.input_schema) },
                  { label: 'Output Field', value: schemaPropertyCount(tool.output_schema) },
                  { label: 'Last Updated', value: formatDateTime(tool.updated_at) },
                ].map((item) => (
                  <div
                    key={item.label}
                    className="flex min-h-[78px] flex-col gap-[8px] rounded-[12px] border border-[#eceef1] bg-white px-[14px] py-[13px]"
                  >
                    <span className="text-[12px] font-semibold text-[#858b9c]">{item.label}</span>
                    <strong
                      className="min-w-0 truncate text-[14px] leading-[1.35] text-[#18181a]"
                      title={String(item.value)}
                    >
                      {item.value}
                    </strong>
                  </div>
                ))}
              </div>

              <div className="flex flex-col gap-[8px] rounded-[12px] border border-[#eceef1] bg-[#fafbfc] px-[16px] py-[14px]">
                <span className="text-[12px] font-semibold text-[#858b9c]">Endpoint</span>
                <code className="block font-mono text-[13px] leading-[1.6] wrap-break-word text-[#18181a]">
                  {tool.method} {tool.url}
                </code>
              </div>

              <div className="grid grid-cols-1 gap-[12px] md:grid-cols-2">
                <div className="flex flex-col gap-[10px]">
                  <span className={SUBSECTION_TITLE_CLASS}>Input Schema</span>
                  <CodeBlock className="max-h-[340px] whitespace-pre-wrap wrap-break-word" code={formatJson(tool.input_schema)} language="json" />
                </div>
                <div className="flex flex-col gap-[10px]">
                  <span className={SUBSECTION_TITLE_CLASS}>Output Schema</span>
                  <CodeBlock className="max-h-[340px] whitespace-pre-wrap wrap-break-word" code={formatJson(tool.output_schema)} language="json" />
                </div>
              </div>
            </>
          )}
        </SectionCard>
        {tool && <SavedToolTestCard tool={tool} standalone />}
      </div>
      {tool?.tool_type === 'a2a' && <A2ARunsPanel tool={tool} />}
    </div>
  );
}

const A2A_TERMINAL_STATES = new Set(['completed', 'failed', 'canceled', 'cancelled', 'rejected']);

function A2ARunsPanel({ tool }: { tool: ToolRead }) {
  const [runs, setRuns] = useState<A2ATaskRunRead[]>([]);
  const [adapter, setAdapter] = useState<CodexA2AAdapterRead | null>(null);
  const [loading, setLoading] = useState(true);
  const [expanded, setExpanded] = useState<string | null>(null);
  const agentQuery = currentAgentQuery();

  const load = async () => {
    setLoading(true);
    try {
      const [nextRuns, nextAdapter] = await Promise.all([
        api.get<A2ATaskRunRead[]>(`/api/enterprise/tools/${tool.id}/a2a-runs?tenant_id=${TENANT_ID}${agentQuery}&limit=20`),
        api.get<CodexA2AAdapterRead>(`/api/enterprise/tools/a2a/codex-adapter?tenant_id=${TENANT_ID}${agentQuery}`),
      ]);
      setRuns(nextRuns);
      setAdapter(nextAdapter);
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Failed to load A2A task history');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
    // Tool identity is the stable boundary for this panel.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tool.id]);

  async function cancel(run: A2ATaskRunRead) {
    try {
      await api.post(`/api/enterprise/tools/${tool.id}/a2a-runs/${run.id}:cancel?tenant_id=${TENANT_ID}${agentQuery}`, {});
      notify.success('Cancellation requested');
      await load();
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Failed to cancel the A2A task');
    }
  }

  const codexEndpoint = adapter ? new URL(adapter.endpoint_url, window.location.origin).toString() : '';
  const isCodexConnection = Boolean(codexEndpoint && tool.url.replace(/\/$/, '') === codexEndpoint.replace(/\/$/, ''));

  return (
    <SectionCard
      className="mt-[20px]"
      title={<span className="flex items-center gap-[8px]"><Activity className="size-[16px]" />Persistent A2A Tasks</span>}
      extra={<UIButton variant="ghost" size="sm" onClick={() => void load()} disabled={loading}><RotateCcw className={cn('size-[14px]', loading && 'animate-spin')} />Refresh</UIButton>}
      loading={loading && runs.length === 0}
      bodyClassName="flex flex-col gap-[14px]"
    >
      <div className={cn('grid gap-[12px] rounded-[14px] border p-[16px] md:grid-cols-[minmax(0,1fr)_auto]', isCodexConnection ? 'border-emerald-200 bg-emerald-50/60' : 'border-sky-200 bg-sky-50/50')}>
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-[8px]">
            <TerminalSquare className="size-[16px]" />
            <strong className="text-[13px] text-[#2f3442]">{isCodexConnection ? 'Codex CLI Adapter' : 'Standard A2A Agent'}</strong>
            {isCodexConnection && <StatusBadge tone={adapter?.enabled ? 'green' : 'red'}>{adapter?.enabled ? 'Connected' : 'Disabled'}</StatusBadge>}
          </div>
          <p className="mt-[7px] font-mono text-[11px] leading-[17px] break-all text-[#687083]">{tool.url}</p>
          {isCodexConnection && adapter && <p className="mt-[4px] text-[11px] text-[#687083]">Command {adapter.command} · Maximum {adapter.timeout_seconds}s · {adapter.token_configured ? 'Credential configured' : 'No credential'}</p>}
        </div>
        <div className="flex items-center gap-[8px] text-[11px] text-[#687083]"><span className="size-[7px] rounded-full bg-emerald-400" />Tasks, events, and artifacts are persisted</div>
      </div>

      {runs.length === 0 ? (
        <div className="rounded-[14px] border border-dashed border-[#dfe3ea] px-[20px] py-[28px] text-center text-[12px] text-[#858b9c]">No A2A calls yet. Long-running task state will appear here after a test or production call.</div>
      ) : runs.map((run) => {
        const open = expanded === run.id;
        const terminal = A2A_TERMINAL_STATES.has(run.status);
        return (
          <div key={run.id} className="overflow-hidden rounded-[14px] border border-[#e4e7ec] bg-white shadow-[0_1px_2px_rgba(16,24,40,0.03)]">
            <button type="button" className="flex w-full items-center gap-[12px] px-[16px] py-[14px] text-left hover:bg-[#fafbfc]" onClick={() => setExpanded(open ? null : run.id)}>
              <span className={cn('size-[9px] shrink-0 rounded-full', run.status === 'completed' ? 'bg-emerald-400' : run.status === 'failed' ? 'bg-red-400' : terminal ? 'bg-slate-400' : 'animate-pulse bg-sky-400')} />
              <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-center gap-x-[10px] gap-y-[4px]"><strong className="text-[13px] text-[#2f3442]">{a2aStatusLabel(run.status)}</strong><span className="font-mono text-[11px] text-[#858b9c]">{run.remote_task_id || run.id}</span></div>
                <p className="mt-[3px] text-[11px] text-[#858b9c]">Updated {formatDateTime(run.updated_at)} · {run.events.length}  events · {run.artifacts.length}  artifacts{run.recovery_attempts ? ` · ${run.recovery_attempts} recovery attempts` : ''}</p>
              </div>
              {!terminal && <UIButton variant="outline" size="sm" onClick={(event) => { event.stopPropagation(); void cancel(run); }}><XCircle className="size-[13px]" />Cancel</UIButton>}
              <IconChevronDown className={cn('size-[14px] text-[#858b9c] transition-transform', open && 'rotate-180')} />
            </button>
            {open && <div className="grid gap-[14px] border-t border-[#eceef1] bg-[#fafbfc] p-[16px] lg:grid-cols-2">
              <div><span className={SUBSECTION_TITLE_CLASS}>Event Timeline</span><div className="mt-[10px] flex max-h-[280px] flex-col gap-[8px] overflow-auto pr-[4px]">{run.events.map((event) => <div key={`${run.id}-${event.sequence}`} className="grid grid-cols-[34px_minmax(0,1fr)] gap-[8px] text-[11px]"><span className="font-mono text-[#9aa0af]">#{event.sequence}</span><div><strong className="text-[#464c5e]">{event.event_type}</strong><span className="ml-[8px] text-[#9aa0af]">{formatDateTime(event.created_at)}</span></div></div>)}</div></div>
              <div className="flex flex-col gap-[10px]"><span className={SUBSECTION_TITLE_CLASS}>Persisted State</span><CodeBlock className="max-h-[280px] whitespace-pre-wrap wrap-break-word" code={formatJson({ task_id: run.remote_task_id, context_id: run.context_id, codex_session_id: run.codex_session_id, status: run.status, cancel_requested: run.cancel_requested, artifacts: run.artifacts, error: run.error })} language="json" /></div>
            </div>}
          </div>
        );
      })}
    </SectionCard>
  );
}

function a2aStatusLabel(status: string): string {
  return ({ submitted: 'Submitted', working: 'Running', running: 'Running', completed: 'Completed', failed: 'Failed', canceled: 'Cancelled', cancelled: 'Cancelled', rejected: 'Rejected', 'input-required': 'Awaiting Input' } as Record<string, string>)[status] || status;
}

type McpFormValues = {
  name: string;
  display_name: string;
  description: string;
  bucket: string;
  transport: MCPTransport;
  url: string;
  headers: string;
  command: string;
  args: string;
  env: string;
  cwd: string;
  apps_mode: MCPAppsMode;
  capability_scope: CapabilityScope;
  enabled: boolean;
};

const MCP_FORM_INITIAL_VALUES: McpFormValues = {
  name: '',
  display_name: '',
  description: '',
  bucket: 'MCP Tool',
  transport: 'streamable_http',
  url: '',
  headers: '{}',
  command: '',
  args: '',
  env: '{}',
  cwd: '',
  apps_mode: 'disabled',
  capability_scope: 'general',
  enabled: true,
};

type DiscoveredRow = MCPDiscoverResponse['tools'][number] & { selected: boolean };

function McpServerEditorPage({ mode, currentUser, onLogout }: { mode: 'new' | 'edit' } & ToolPageProps) {
  const [values, setValues] = useState<McpFormValues>({ ...MCP_FORM_INITIAL_VALUES });
  const [server, setServer] = useState<MCPServerRead | null>(null);
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [discovering, setDiscovering] = useState(false);
  const [syncing, setSyncing] = useState(false);
  const [discovered, setDiscovered] = useState<DiscoveredRow[]>([]);
  const navigate = useNavigate();
  const { serverId } = useParams();
  const isEdit = mode === 'edit';

  const setField = <K extends keyof McpFormValues>(name: K, value: McpFormValues[K]) =>
    setValues((prev) => ({ ...prev, [name]: value }));

  useEffect(() => {
    if (!isEdit) {
      setValues({ ...MCP_FORM_INITIAL_VALUES });
      setServer(null);
      setDiscovered([]);
      return;
    }
    if (!serverId) return;
    setLoading(true);
    api
      .get<MCPServerRead>(`/api/enterprise/mcp-servers/${serverId}?tenant_id=${TENANT_ID}`)
      .then((row) => {
        setServer(row);
        setValues(serverToFormValues(row));
      })
      .catch((error) => notify.error(error instanceof Error ? error.message : 'Failed to load MCP server'))
      .finally(() => setLoading(false));
  }, [isEdit, serverId]);

  const transportOption = TRANSPORT_OPTIONS.find((item) => item.value === values.transport);
  const isRemote = values.transport === 'streamable_http' || values.transport === 'sse';
  const isStdio = values.transport === 'stdio';

  function buildConnection(): MCPServerConnection | null {
    let headers: Record<string, string>;
    let env: Record<string, string>;
    try {
      headers = parseJson<Record<string, string>>(values.headers, {});
      env = parseJson<Record<string, string>>(values.env, {});
    } catch {
      notify.error('Headers or Env is not valid JSON.');
      return null;
    }
    const args = parseMcpArgs(values.args);
    if (isStdio) {
      return {
        transport: values.transport,
        url: null,
        headers,
        command: String(values.command || '').trim() || null,
        args,
        env,
        cwd: String(values.cwd || '').trim() || null,
      };
    }
    return {
      transport: values.transport,
      url: String(values.url || '').trim() || null,
      headers,
      command: null,
      args,
      env,
      cwd: null,
    };
  }

  function buildPayload(): { payload: Record<string, unknown>; connection: MCPServerConnection } | null {
    const connection = buildConnection();
    if (!connection) return null;
    return {
      connection,
      payload: {
        tenant_id: TENANT_ID,
        name: String(values.name || '').trim(),
        display_name: values.display_name,
        description: values.description,
        bucket: values.bucket || 'MCP Tool',
        connection,
        apps_mode: values.apps_mode,
        capability_scope: values.capability_scope,
        enabled: values.enabled,
      },
    };
  }

  async function save() {
    if (!String(values.name || '').trim()) {
      notify.error('Enter MCP Server Name');
      return;
    }
    const built = buildPayload();
    if (!built) return;
    setSaving(true);
    try {
      const saved = isEdit && serverId
        ? await api.put<MCPServerRead>(`/api/enterprise/mcp-servers/${serverId}`, built.payload)
        : await api.post<MCPServerRead>('/api/enterprise/mcp-servers', built.payload);
      notify.success('Saved');
      announceEnterpriseCapabilityCatalogChange({
        resourceType: 'tool',
        agentId: readEmployeeScope() || undefined,
      });
      setServer(saved);
      setValues(serverToFormValues(saved));
      if (!isEdit) {
        navigate(`/enterprise/tools/mcp/${saved.id}/edit`, { replace: true });
      }
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Failed to Save');
    } finally {
      setSaving(false);
    }
  }

  async function discover() {
    const built = buildPayload();
    if (!built) return;
    setDiscovering(true);
    try {
      const agentQuery = currentAgentQuery();
      const response = server
        ? await api.post<MCPDiscoverResponse>(`/api/enterprise/mcp-servers/${server.id}/discover${agentQuery ? `?${agentQuery.slice(1)}` : ''}`, {
            tenant_id: TENANT_ID,
            connection: built.connection,
            apps_mode: values.apps_mode,
          })
        : await api.post<MCPDiscoverResponse>('/api/enterprise/mcp-servers/discover', {
            tenant_id: TENANT_ID,
            connection: built.connection,
            apps_mode: values.apps_mode,
          });
      if (!response.success) {
        notify.error(response.error?.message || 'Could not discover tools.');
        return;
      }
      setDiscovered(response.tools.map((tool) => ({ ...tool, selected: !tool.imported })));
      notify.success(`Found ${formatCount(response.tools.length, 'tool')}.`);
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Could not discover tools.');
    } finally {
      setDiscovering(false);
    }
  }

  async function sync() {
    if (!server) {
      notify.warning('Save the MCP server before syncing tools.');
      return;
    }
    const selectedNames = discovered.filter((tool) => tool.selected).map((tool) => tool.name);
    if (discovered.length > 0 && selectedNames.length === 0) {
      notify.warning('Select at least one tool to import');
      return;
    }
    setSyncing(true);
    try {
      const agentQuery = currentAgentQuery();
      const response = await api.post<MCPSyncResponse>(
        `/api/enterprise/mcp-servers/${server.id}/sync${agentQuery ? `?${agentQuery.slice(1)}` : ''}`,
        {
          tenant_id: TENANT_ID,
          tool_names: discovered.length ? selectedNames : null,
        },
      );
      if (!response.success) {
        notify.error(response.error?.message || 'Sync Failed');
        return;
      }
      notify.success(`Sync Complete: Add ${response.imported.length}, Update ${response.updated.length}`);
      announceEnterpriseCapabilityCatalogChange({
        resourceType: 'tool',
        agentId: readEmployeeScope() || undefined,
      });
      try {
        const refreshed = await api.get<MCPServerRead>(
          `/api/enterprise/mcp-servers/${server.id}?tenant_id=${TENANT_ID}`,
        );
        setServer(refreshed);
      } catch {
        // ignore refresh failure
      }
      await discover();
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Sync Failed');
    } finally {
      setSyncing(false);
    }
  }

  const discoveredColumns: DataTableColumn<DiscoveredRow>[] = [
    {
      key: 'selected',
      title: '',
      width: 40,
      render: (row) => (
        <Checkbox
          checked={row.selected}
          onCheckedChange={(next) =>
            setDiscovered((prev) =>
              prev.map((item) => (item.name === row.name ? { ...item, selected: next === true } : item)),
            )
          }
          aria-label={`Select ${row.name}`}
        />
      ),
    },
    {
      key: 'name',
      title: 'Tools',
      width: 220,
      className: 'whitespace-normal',
      render: (row) => (
        <span className="block wrap-break-word font-medium text-[#18181a]" title={row.name}>
          {row.name}
        </span>
      ),
    },
    {
      key: 'description',
      title: 'Description',
      className: 'whitespace-normal',
      render: (row) => (
        <span className="block wrap-break-word text-[#858b9c]">{row.description || 'No description'}</span>
      ),
    },
    {
      key: 'app',
      title: 'MCP App',
      width: 116,
      render: (row) => row.app ? (
        <StatusBadge tone="blue">{row.app.visibility.includes('model') ? 'Model + App' : 'App only'}</StatusBadge>
      ) : (
        <span className="text-[#a1a6b3]">—</span>
      ),
    },
    {
      key: 'imported',
      title: 'Status',
      width: 96,
      render: (row) => (
        <StatusBadge tone={row.imported ? 'green' : 'gray'}>{row.imported ? 'Imported' : 'Not Imported'}</StatusBadge>
      ),
    },
  ];

  return (
    <div className="min-h-full box-border px-[48px] pt-[32px] pb-[43px] max-[900px]:px-[16px]" aria-busy={loading}>
      <AppHeader
        onLogout={onLogout}
        userName={currentUser?.username}
        title={isEdit ? 'Edit MCP Server' : 'New Tool'}
        description="Connect to an MCP server to discover its tools and keep them in sync."
      />
      <div className="mt-[20px] mb-[16px] flex flex-wrap justify-end gap-[16px]">
        <UIButton variant="outline" onClick={() => navigate('/enterprise/tools')} className={RETURN_BUTTON_CLASS}>
          <IconArrowRight className="size-3.5 rotate-180" />
          Back to Tools
        </UIButton>
        <UIButton disabled={saving} onClick={() => void save()} className={PRIMARY_BUTTON_CLASS}>
          Save
        </UIButton>
      </div>
      {!isEdit && <ToolTypeSwitcher active="mcp" />}
      {server && isRemote && <SectionCard title="Personal OAuth authorization">
        <McpOAuthControl serverId={server.id} />
      </SectionCard>}
      <div className="grid grid-cols-1 items-start gap-[20px] xl:grid-cols-2">
        <SectionCard title="Connection Settings" loading={loading && isEdit && !server}>
          <div className="flex flex-col gap-[16px]">
            <div className="grid grid-cols-1 gap-[16px] sm:grid-cols-2">
              <Field
                label="Name"
                htmlFor="mcp-name"
                hint={isEdit ? 'You cannot change the server ID after saving.' : 'Use a unique ID of up to 15 letters, numbers or underscores.'}
              >
                <Input
                  id="mcp-name"
                  placeholder="my_mcp_server"
                  disabled={isEdit}
                  value={values.name}
                  onChange={(event) => setField('name', sanitizeMcpName(event.target.value))}
                />
              </Field>
              <Field label="Display Name" htmlFor="mcp-display-name">
                <Input
                  id="mcp-display-name"
                  placeholder="My Tool Sets"
                  value={values.display_name}
                  onChange={(event) => setField('display_name', event.target.value)}
                />
              </Field>
            </div>

            <Field label="Description" htmlFor="mcp-description">
              <Textarea
                id="mcp-description"
                rows={2}
                placeholder="Briefly describe this tool set’s purpose"
                value={values.description}
                onChange={(event) => setField('description', event.target.value)}
              />
            </Field>

            <Field label="Category" htmlFor="mcp-bucket">
              <Input
                id="mcp-bucket"
                placeholder="MCP Tool"
                value={values.bucket}
                onChange={(event) => setField('bucket', event.target.value)}
              />
            </Field>

            <CapabilityScopeControl
              value={values.capability_scope}
              onChange={(value) => setField('capability_scope', value)}
              resourceType="tool"
            />

            <div
              className={cn(
                'rounded-[14px] border px-[16px] py-[14px] transition-colors',
                values.apps_mode === 'auto'
                  ? 'border-[#b9ded4] bg-[#f1faf7]'
                  : 'border-[#e5e7eb] bg-[#fafbfc]',
              )}
            >
              <div className="flex items-center justify-between gap-[18px]">
                <div className="flex min-w-0 flex-col gap-[4px]">
                  <div className="flex flex-wrap items-center gap-[8px]">
                    <span className={FIELD_LABEL_CLASS}>MCP Apps extension protocol</span>
                    <StatusBadge tone={values.apps_mode === 'auto' ? 'green' : 'gray'}>
                      {values.apps_mode === 'auto' ? 'Enabled' : 'Not enabled'}
                    </StatusBadge>
                  </div>
                  <span className={HINT_CLASS}>
                    Uses io.modelcontextprotocol/ui to display interactive MCP Apps. Each resource can be up to 10 MiB. If an app fails to load, the text result is still available.
                  </span>
                </div>
                <div className="flex shrink-0 items-center gap-[10px]">
                  <span className="text-[12px] font-medium text-[#667085]">
                    {values.apps_mode === 'auto' ? 'On' : 'Off'}
                  </span>
                  <Switch
                    aria-label="Enable the MCP Apps extension protocol"
                    checked={values.apps_mode === 'auto'}
                    onCheckedChange={(next) => setField('apps_mode', next ? 'auto' : 'disabled')}
                  />
                </div>
              </div>
            </div>

            <Field label="Connection Method" hint={transportOption?.hint}>
              <UISelect
                value={values.transport}
                onValueChange={(value) => setField('transport', value as MCPTransport)}
              >
                <SelectTrigger className={cn(SELECT_TRIGGER_CLASS, 'w-full')}>
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {TRANSPORT_OPTIONS.map((item) => (
                    <SelectItem key={item.value} value={item.value}>
                      {item.label}
                    </SelectItem>
                  ))}
                </SelectContent>
              </UISelect>
            </Field>

            {isRemote && (
              <>
                <Field label="URL" htmlFor="mcp-url">
                  <Input
                    id="mcp-url"
                    placeholder="https://example.com/mcp"
                    value={values.url}
                    onChange={(event) => setField('url', event.target.value)}
                  />
                </Field>
                <Field label="Headers JSON" htmlFor="mcp-headers">
                  <Textarea
                    id="mcp-headers"
                    rows={4}
                    className={MONO_INPUT_CLASS}
                    value={values.headers}
                    onChange={(event) => setField('headers', event.target.value)}
                  />
                </Field>
              </>
            )}

            {isStdio && (
              <>
                <Field label="Command" htmlFor="mcp-command">
                  <Input
                    id="mcp-command"
                    placeholder="python"
                    value={values.command}
                    onChange={(event) => setField('command', event.target.value)}
                  />
                </Field>
                <Field label="Args" htmlFor="mcp-args" hint="Each line one Parameters.">
                  <Textarea
                    id="mcp-args"
                    rows={4}
                    className={MONO_INPUT_CLASS}
                    placeholder={'-m\nmy_mcp.server\n--port\n8000'}
                    value={values.args}
                    onChange={(event) => setField('args', event.target.value)}
                  />
                </Field>
                <Field label="Env JSON" htmlFor="mcp-env">
                  <Textarea
                    id="mcp-env"
                    rows={4}
                    className={MONO_INPUT_CLASS}
                    value={values.env}
                    onChange={(event) => setField('env', event.target.value)}
                  />
                </Field>
                <Field
                  label="Working Directory (cwd)"
                  htmlFor="mcp-cwd"
                  hint="Relative paths in Args are resolved from this directory. Absolute paths are recommended."
                >
                  <Input
                    id="mcp-cwd"
                    placeholder={'C:\\mcp\\server or /opt/mcp/server'}
                    value={values.cwd}
                    onChange={(event) => setField('cwd', event.target.value)}
                  />
                </Field>
              </>
            )}

            <div className="flex items-center justify-between rounded-[12px] border border-[#eceef1] bg-[#fafbfc] px-[14px] py-[12px]">
              <div className="flex flex-col gap-[2px]">
                <span className={FIELD_LABEL_CLASS}>Enable Tool Set</span>
                <span className={HINT_CLASS}>When disabled, its tools cannot be called by employees.</span>
              </div>
              <Switch checked={values.enabled} onCheckedChange={(next) => setField('enabled', next)} />
            </div>
          </div>
        </SectionCard>

        <SectionCard
          title="Available Tools"
          bodyClassName="flex flex-col gap-[14px]"
          extra={(
            <div className="flex items-center gap-[8px]">
              <UIButton variant="outline" disabled={discovering} onClick={() => void discover()} className={RETURN_BUTTON_CLASS}>
                <IconRefresh className="size-[14px] shrink-0" />
                Discover Tools
              </UIButton>
              <UIButton disabled={!server || syncing} onClick={() => void sync()} className={PRIMARY_BUTTON_CLASS}>
                Import / Sync
              </UIButton>
            </div>
          )}
        >
          <p className={HINT_CLASS}>
            {server
              ? 'Choose Discover Tools, select the tools you need, then choose Import / Sync.'
              : 'Save the MCP server before importing or syncing tools.'}
          </p>
          {discovered.length ? (
            <DataTable
              aria-label="Discovered tools"
              columns={discoveredColumns}
              data={discovered}
              rowKey={(row) => row.name}
              loading={discovering}
              emptyText="No Tools Found"
            />
          ) : (
            <div className="grid min-h-[180px] place-items-center rounded-[12px] border border-dashed border-[#eceef1] p-[20px] text-center text-[13px] text-[#858b9c]">
              Choose Discover Tools to see the tools this server provides.
            </div>
          )}
        </SectionCard>
      </div>
    </div>
  );
}

function ToolFormFields({
  values,
  setField,
  bucketOptions,
  lockName = false,
}: {
  values: ToolFormValues;
  setField: <K extends keyof ToolFormValues>(name: K, value: ToolFormValues[K]) => void;
  bucketOptions: { value: string; label: string }[];
  lockName?: boolean;
}) {
  return (
    <div className="flex flex-col gap-[16px]">
      <div className="grid grid-cols-1 gap-[16px] sm:grid-cols-2">
        <Field label="Tool Name" htmlFor="tool-name">
          <div className="relative">
            <ToolOutlined className="pointer-events-none absolute left-[10px] top-1/2 -translate-y-1/2 text-[#858b9c]" />
            <Input
              id="tool-name"
              className="pl-[30px]"
              placeholder="order_query"
              value={values.name || ''}
              disabled={lockName}
              onChange={(event) => {
                if (lockName) return;
                setField('name', event.target.value);
              }}
            />
          </div>
        </Field>
        <Field label="Display Name" htmlFor="tool-display-name">
          <Input
            id="tool-display-name"
            placeholder="Order Lookup"
            value={values.display_name || ''}
            onChange={(event) => setField('display_name', event.target.value)}
          />
        </Field>
      </div>

      <div className="grid grid-cols-1 gap-[16px] sm:grid-cols-2">
        <Field label="Category" htmlFor="tool-bucket">
          <Input
            id="tool-bucket"
            list="tool-bucket-options"
            placeholder="Select or enter a category"
            value={values.bucket || ''}
            onChange={(event) => setField('bucket', event.target.value)}
          />
          <datalist id="tool-bucket-options">
            {bucketOptions.map((item) => (
              <option key={item.value} value={item.value} />
            ))}
          </datalist>
        </Field>
      </div>

      <Field label="Description" htmlFor="tool-description">
        <Textarea
          id="tool-description"
          rows={2}
          placeholder="Briefly describe this tool’s purpose"
          value={values.description || ''}
          onChange={(event) => setField('description', event.target.value)}
        />
      </Field>

      <div
        className={cn(
          'grid grid-cols-1 gap-[16px]',
          values.tool_type === 'http' && 'sm:grid-cols-[140px_minmax(0,1fr)]',
        )}
      >
        {values.tool_type === 'http' && <Field label="HTTP Method">
          <UISelect value={values.method} onValueChange={(value) => setField('method', value)}>
            <SelectTrigger className={cn(SELECT_TRIGGER_CLASS, 'w-full')}>
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {['GET', 'POST', 'PUT', 'PATCH', 'DELETE'].map((value) => (
                <SelectItem key={value} value={value}>{value}</SelectItem>
              ))}
            </SelectContent>
          </UISelect>
        </Field>}
        <Field label={values.tool_type === 'a2a' ? 'A2A Endpoint URL' : 'URL'} htmlFor="tool-url">
          <Input
            id="tool-url"
            placeholder={values.tool_type === 'a2a' ? 'https://agent.example.com/a2a' : '/api/mock/order/query'}
            value={values.url || ''}
            onChange={(event) => setField('url', event.target.value)}
          />
        </Field>
      </div>

      {values.tool_type === 'a2a' && <A2AConnectionFields values={values} setField={setField} />}

      {values.tool_type === 'http' && (
        <div className="flex flex-col gap-[14px] rounded-[8px] border border-[#eceef1] bg-[#fafbfc] p-[16px]">
          <Field label="Execution mode">
            <UISelect
              value={values.execution_mode}
              onValueChange={(value) => setField('execution_mode', value as 'sync' | 'detached')}
            >
              <SelectTrigger className={cn(SELECT_TRIGGER_CLASS, 'w-full')}>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="sync">Wait for result</SelectItem>
                <SelectItem value="detached">Submit and track asynchronously</SelectItem>
              </SelectContent>
            </UISelect>
          </Field>
          {values.execution_mode === 'detached' && (
            <div className="grid grid-cols-1 gap-[14px] sm:grid-cols-2">
              <Field label="Async Strategy">
                <UISelect
                  value={values.async_strategy}
                  onValueChange={(value) => setField('async_strategy', value as 'staffdeck_worker' | 'provider_task')}
                >
                  <SelectTrigger className={cn(SELECT_TRIGGER_CLASS, 'w-full')}>
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="staffdeck_worker">StaffDeck-managed background execution</SelectItem>
                    <SelectItem value="provider_task">Provider-managed Async Task</SelectItem>
                  </SelectContent>
                </UISelect>
              </Field>

              {values.async_strategy === 'staffdeck_worker' ? (
                <div className="sm:col-span-2 rounded-[8px] border border-[#e3e7f1] bg-white px-[12px] py-[10px]">
                  <p className={FIELD_LABEL_CLASS}>StaffDeck-managed Async Execution</p>
                  <p className={HINT_CLASS}>StaffDeck generates a task ID, runs the regular synchronous HTTP request in the background, and saves the final result. The provider does not need to return a taskId.</p>
                </div>
              ) : (
                <>
                  <Field
                    label="Status URL"
                    htmlFor="tool-status-url"
                    hint="Use {taskId} as the provider task ID placeholder."
                    className="sm:col-span-2"
                  >
                    <Input
                      id="tool-status-url"
                      placeholder="https://provider.example/tasks/{taskId}"
                      value={values.status_url}
                      onChange={(event) => setField('status_url', event.target.value)}
                    />
                  </Field>
                  <Field label="Task ID Field" htmlFor="tool-task-id-field">
                    <Input
                      id="tool-task-id-field"
                      value={values.task_id_field}
                      onChange={(event) => setField('task_id_field', event.target.value)}
                    />
                  </Field>
                  <Field label="Status Field" htmlFor="tool-status-field">
                    <Input
                      id="tool-status-field"
                      value={values.status_field}
                      onChange={(event) => setField('status_field', event.target.value)}
                    />
                  </Field>
                  <Field label="Result Field" htmlFor="tool-result-field">
                    <Input
                      id="tool-result-field"
                      value={values.result_field}
                      onChange={(event) => setField('result_field', event.target.value)}
                    />
                  </Field>
                  <Field label="Polling interval (seconds)" htmlFor="tool-poll-interval">
                    <Input
                      id="tool-poll-interval"
                      type="number"
                      min={1}
                      max={3600}
                      step={1}
                      value={values.poll_interval_seconds}
                      onChange={(event) => setField('poll_interval_seconds', Number(event.target.value) || 5)}
                    />
                  </Field>
                  <Field label="Status Mapping JSON" htmlFor="tool-status-mapping" className="sm:col-span-2">
                    <Textarea
                      id="tool-status-mapping"
                      rows={5}
                      className={MONO_INPUT_CLASS}
                      value={values.status_mapping}
                      onChange={(event) => setField('status_mapping', event.target.value)}
                    />
                  </Field>
                  <Field label="Maximum Tracking Time (seconds)" htmlFor="tool-max-tracking-seconds">
                    <Input
                      id="tool-max-tracking-seconds"
                      type="number"
                      min={1}
                      max={2592000}
                      step={1}
                      value={values.max_tracking_seconds}
                      onChange={(event) => setField('max_tracking_seconds', Number(event.target.value) || 86400)}
                    />
                  </Field>
                  <p className={cn(HINT_CLASS, 'sm:col-span-2')}>After the provider returns a taskId, StaffDeck polls its status. When an external callback URL is configured, StaffDeck can also receive callbacks authenticated with a per-task token.</p>
                </>
              )}
              <p className={cn(HINT_CLASS, 'sm:col-span-2')}>The current turn ends immediately after submission. Regular conversations query by task ID, while SOPs continue from their durable checkpoint after the task finishes.</p>
            </div>
          )}
        </div>
      )}

      <Field
        label="Timeout (seconds)"
        htmlFor="tool-timeout-seconds"
        hint="Enter a value from 1 to 3,600. For long-running A2A tasks, this includes time spent waiting for updates or polling for results."
      >
        <Input
          id="tool-timeout-seconds"
          type="number"
          min={1}
          max={3600}
          step={1}
          value={values.timeout_seconds}
          onChange={(event) => {
            const next = Number(event.target.value);
            setField('timeout_seconds', Number.isFinite(next) ? next : 8);
          }}
        />
      </Field>

      <div className="grid grid-cols-1 gap-[16px] sm:grid-cols-2">
        <Field label="Headers JSON" htmlFor="tool-headers">
          <Textarea
            id="tool-headers"
            rows={4}
            className={MONO_INPUT_CLASS}
            value={values.headers}
            onChange={(event) => setField('headers', event.target.value)}
          />
        </Field>
        <Field label="Auth JSON" htmlFor="tool-auth">
          <Textarea
            id="tool-auth"
            rows={4}
            className={MONO_INPUT_CLASS}
            value={values.auth}
            onChange={(event) => setField('auth', event.target.value)}
          />
        </Field>
      </div>

      <div className="grid grid-cols-1 gap-[16px] sm:grid-cols-2">
        <Field label="Input Schema" htmlFor="tool-input-schema">
          <Textarea
            id="tool-input-schema"
            rows={5}
            className={MONO_INPUT_CLASS}
            value={values.input_schema}
            onChange={(event) => setField('input_schema', event.target.value)}
          />
        </Field>
        <Field label="Output Schema" htmlFor="tool-output-schema">
          <Textarea
            id="tool-output-schema"
            rows={5}
            className={MONO_INPUT_CLASS}
            value={values.output_schema}
            onChange={(event) => setField('output_schema', event.target.value)}
          />
        </Field>
      </div>

      <Field label="Allowed Skills" htmlFor="tool-allowed-skills" hint="Leave blank to allow all skills. Separate multiple skills with commas.">
        <Input
          id="tool-allowed-skills"
          placeholder="skill_id_1,skill_id_2"
          value={values.allowed_skills || ''}
          onChange={(event) => setField('allowed_skills', event.target.value)}
        />
      </Field>

      <CapabilityScopeControl
        value={normalizeCapabilityScope(values.capability_scope)}
        onChange={(value) => setField('capability_scope', value)}
        resourceType="tool"
      />

      <div className="flex items-center justify-between rounded-[12px] border border-[#eceef1] bg-[#fafbfc] px-[14px] py-[12px]">
        <div className="flex flex-col gap-[2px]">
          <span className={FIELD_LABEL_CLASS}>Enable Tool</span>
          <span className={HINT_CLASS}>When disabled, employees cannot call this tool.</span>
        </div>
        <Switch checked={values.enabled} onCheckedChange={(next) => setField('enabled', next)} />
      </div>
    </div>
  );
}

function A2AConnectionFields({
  values,
  setField,
}: {
  values: ToolFormValues;
  setField: <K extends keyof ToolFormValues>(name: K, value: ToolFormValues[K]) => void;
}) {
  const [adapter, setAdapter] = useState<CodexA2AAdapterRead | null>(null);
  const config = safeJsonObject(values.mcp_config);
  const updateConfig = (patch: Record<string, unknown>) => {
    setField('mcp_config', JSON.stringify({ ...config, ...patch }, null, 2));
  };

  useEffect(() => {
    api.get<CodexA2AAdapterRead>(`/api/enterprise/tools/a2a/codex-adapter?tenant_id=${TENANT_ID}${currentAgentQuery()}`)
      .then(setAdapter)
      .catch(() => setAdapter(null));
  }, []);

  const useCodex = () => {
    if (!adapter) return;
    setField('url', new URL(adapter.endpoint_url, window.location.origin).toString());
    updateConfig({
      agent_card_url: new URL(adapter.agent_card_url, window.location.origin).toString(),
      discover_agent_card: true,
      require_agent_card: true,
      streaming: true,
      subscribe: true,
      a2a_version: '1.0',
      accepted_output_modes: ['text/plain', 'application/json', 'application/octet-stream'],
    });
    setField('timeout_seconds', Math.min(3600, Math.max(1, adapter.timeout_seconds)));
  };

  return (
    <div className="flex flex-col gap-[14px] rounded-[14px] border border-sky-200 bg-sky-50/40 p-[16px]">
      <div className="flex flex-wrap items-start justify-between gap-[12px]">
        <div><p className="text-[13px] font-semibold text-[#2f3442]">A2A Long-running Task Connection</p><p className="mt-[4px] text-[11px] leading-[17px] text-[#687083]">Automatically discovers the Agent Card, prefers streaming subscriptions, and falls back to polling after disconnects. StaffDeck persists tasks, events, and artifacts.</p></div>
        {adapter && <UIButton type="button" variant="outline" size="sm" onClick={useCodex} disabled={!adapter.enabled}><TerminalSquare className="size-[14px]" />{adapter.enabled ? 'Connect Local Codex' : 'Codex Adapter is disabled'}</UIButton>}
      </div>
      <div className="grid gap-[12px] md:grid-cols-2">
        <SwitchRowCompact label="Discover Agent Card" hint="Read /.well-known/agent-card.json" checked={config.discover_agent_card !== false} onChange={(checked) => updateConfig({ discover_agent_card: checked })} />
        <SwitchRowCompact label="Require Agent Card" hint="Stop when discovery fails" checked={config.require_agent_card === true} onChange={(checked) => updateConfig({ require_agent_card: checked })} />
        <SwitchRowCompact label="Streaming Messages" hint="Prefer SendStreamingMessage" checked={config.streaming !== false} onChange={(checked) => updateConfig({ streaming: checked })} />
        <SwitchRowCompact label="Subscribe to Remote Tasks" hint="Use SubscribeToTask for working tasks" checked={config.subscribe !== false} onChange={(checked) => updateConfig({ subscribe: checked })} />
      </div>
      <div className="grid gap-[12px] md:grid-cols-2">
        <Field label="Agent Card URL (optional)" htmlFor="tool-a2a-card-url"><Input id="tool-a2a-card-url" value={String(config.agent_card_url || '')} placeholder="https://agent.example.com/.well-known/agent-card.json" onChange={(event) => updateConfig({ agent_card_url: event.target.value })} /></Field>
        <Field label="Polling interval (seconds)" htmlFor="tool-a2a-poll"><Input id="tool-a2a-poll" type="number" min={0.1} max={30} step={0.1} value={Number(config.poll_interval_seconds || 0.5)} onChange={(event) => updateConfig({ poll_interval_seconds: Number(event.target.value) || 0.5 })} /></Field>
      </div>
      <Field label="Advanced Configuration JSON" htmlFor="tool-a2a-config" hint="Keep protocol extension fields here. Structured options are synchronized into this JSON.">
        <Textarea id="tool-a2a-config" rows={7} className={MONO_INPUT_CLASS} value={values.mcp_config} onChange={(event) => setField('mcp_config', event.target.value)} placeholder={'{\n  "a2a_version": "1.0",\n  "subscribe": true\n}'} />
      </Field>
    </div>
  );
}

function SwitchRowCompact({ label, hint, checked, onChange }: { label: string; hint: string; checked: boolean; onChange: (checked: boolean) => void }) {
  return <label className="flex min-h-[58px] items-center justify-between gap-[12px] rounded-[12px] border border-white bg-white/80 px-[13px] py-[10px]"><span><span className="block text-[12px] font-medium text-[#464c5e]">{label}</span><span className="mt-[2px] block text-[10px] leading-[15px] text-[#858b9c]">{hint}</span></span><Switch checked={checked} onCheckedChange={onChange} /></label>;
}

function ToolProbeCard({ values }: { values: ToolFormValues }) {
  const [sampleJson, setSampleJson] = useState('{}');
  const [result, setResult] = useState('');
  const [loading, setLoading] = useState(false);
  const method = values.method || 'POST';
  const isGetMethod = method === 'GET';

  async function probe() {
    if (!String(values.name || '').trim()) {
      notify.error('Enter Tool Name');
      return;
    }
    if (!String(values.url || '').trim()) {
      notify.error('Enter URL');
      return;
    }
    const payload = buildToolPayload(values);
    if (!payload) return;
    let sampleArguments: Record<string, unknown>;
    try {
      sampleArguments = parseJson(sampleJson, {});
    } catch {
      notify.error('Test parameters are not valid JSON');
      return;
    }
    if (
      payload.tool_type === 'http'
      && payload.method !== 'GET'
      && payload.url.includes('?')
      && Object.keys(sampleArguments).length === 0
    ) {
      notify.error('If the URL already contains query parameters, switch HTTP Method to GET. POST sends test parameters as a JSON body.');
      return;
    }
    setLoading(true);
    try {
      const response = await api.post('/api/enterprise/tools/probe', {
        tenant_id: TENANT_ID,
        name: payload.name,
        display_name: payload.display_name,
        description: payload.description,
        bucket: payload.bucket,
        tool_type: payload.tool_type,
        method: payload.method,
        url: payload.url,
        headers: payload.headers,
        auth: payload.auth,
        mcp_config: payload.mcp_config,
        input_schema: payload.input_schema,
        output_schema: payload.output_schema,
        sample_arguments: sampleArguments,
      });
      setResult(JSON.stringify(response, null, 2));
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Connection test failed.');
    } finally {
      setLoading(false);
    }
  }

  return (
    <SectionCard
      title="Test Connection"
      bodyClassName="flex flex-col gap-[14px]"
      extra={(
        <UIButton variant="outline" disabled={loading} onClick={() => void probe()} className={RETURN_BUTTON_CLASS}>
          <ExperimentOutlined />
          Run test
        </UIButton>
      )}
    >
      <p className={HINT_CLASS}>Test the current settings without saving them.</p>
      <div className="flex flex-col gap-[8px]">
        <span className={SUBSECTION_TITLE_CLASS}>
          {isGetMethod ? 'Query parameters (JSON)' : 'Request body (JSON)'}
        </span>
        <p className={HINT_CLASS}>
          {isGetMethod
            ? 'GET appends these fields to the URL as query parameters. Enter unencoded values, for example Asia/Shanghai for timezone.'
            : 'For non-GET requests, this JSON is sent as the request body. URL query strings alone do not become a request body.'}
        </p>
        <Textarea
          rows={5}
          className={MONO_INPUT_CLASS}
          value={sampleJson}
          onChange={(event) => setSampleJson(event.target.value)}
        />
      </div>
      <div className="flex flex-col gap-[8px]">
        <span className={SUBSECTION_TITLE_CLASS}>Test Result</span>
        <Textarea rows={8} readOnly className={MONO_INPUT_CLASS} value={result} />
      </div>
    </SectionCard>
  );
}

function SavedToolTestCard({ tool, standalone = false }: { tool: ToolRead; standalone?: boolean }) {
  const [testJson, setTestJson] = useState(() => JSON.stringify(exampleFromSchema(tool.input_schema), null, 2));
  const testRun = useToolTest(tool.id);
  const testResult = testRun.result === null ? '' : JSON.stringify(testRun.result, null, 2);
  const loading = testRun.busy;

  useEffect(() => {
    setTestJson(JSON.stringify(exampleFromSchema(tool.input_schema), null, 2));
  }, [tool.id, tool.input_schema]);

  async function test() {
    let argumentsJson: Record<string, unknown>;
    try {
      argumentsJson = parseJson(testJson, {});
    } catch {
      notify.error('Test parameters are not valid JSON');
      return;
    }
    try {
      const agentQuery = currentAgentQuery();
      await testRun.submit(`/api/enterprise/tools/${tool.id}/test${agentQuery ? `?${agentQuery.slice(1)}` : ''}`, argumentsJson);
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Call Failed');
    }
  }

  return (
    <SectionCard
      className={standalone ? undefined : 'xl:sticky xl:top-[18px]'}
      bodyClassName="flex flex-col gap-[16px]"
      title={(
        <span className="inline-flex items-center gap-[8px]">
          <ExperimentOutlined />
          {standalone ? 'Call Test' : 'Saved Tool Test'}
        </span>
      )}
      extra={(
        <UIButton disabled={loading} onClick={() => void test()} className={PRIMARY_BUTTON_CLASS}>
          <ExperimentOutlined />
          Call
        </UIButton>
      )}
    >
      <div className="flex items-start justify-between gap-[12px] rounded-[12px] border border-[#eceef1] bg-[#fafbfc] px-[14px] py-[12px]">
        <span className="min-w-0 flex-1 wrap-break-word text-[13px] leading-[1.65] text-[#858b9c]">
          Call Saved "{tool.display_name || tool.name}", used to verify the tool response that is actually available to the employee.
        </span>
        <span className="shrink-0">
          <StatusBadge tone="gray">{toolTypeLabel(tool)}</StatusBadge>
        </span>
      </div>
      <div className="flex flex-col gap-[10px]">
        <span className={SUBSECTION_TITLE_CLASS}>Test Parameters</span>
        <Textarea
          rows={8}
          className={MONO_INPUT_CLASS}
          value={testJson}
          onChange={(event) => setTestJson(event.target.value)}
        />
      </div>
      <div className="flex flex-col gap-[10px]">
        <div className="flex items-center justify-between gap-[10px]">
          <span className={SUBSECTION_TITLE_CLASS}>Call Result</span>
          <StatusBadge tone={testRun.status === 'completed' ? 'green' : 'gray'}>
            {testRun.status === 'tracking_blocked' ? 'Tracking paused. Check permissions or modules; do not resubmit.' : loading ? 'Task in progress' : testRun.status === 'completed' ? 'Completed' : testRun.status ? 'Task ended; check the result' : 'Waiting for call'}
          </StatusBadge>
        </div>
        {testRun.queryError && <p role="status" className="text-[13px] text-amber-700">Status is temporarily unavailable. Retrying the query without resubmitting: {testRun.queryError}</p>}
        {testResult ? (
          <CodeBlock className="max-h-[340px] whitespace-pre-wrap wrap-break-word" code={testResult} language="json" />
        ) : (
          <div className="grid min-h-[180px] place-items-center rounded-[12px] border border-dashed border-[#eceef1] p-[20px] text-center text-[13px] text-[#858b9c]">
            After calling the tool, its response, errors, and raw data appear here.
          </div>
        )}
      </div>
    </SectionCard>
  );
}

async function loadBucketOptions() {
  const rows = await api.get<ToolRead[]>(`/api/enterprise/tools?tenant_id=${TENANT_ID}${currentAgentQuery()}`);
  return Array.from(new Set(['Uncategorized', ...rows.map((row) => row.bucket || 'Uncategorized')]))
    .map((value) => ({ value, label: value }));
}

function currentAgentQuery() {
  const agentId = readEmployeeScope();
  return agentId ? `&agent_id=${encodeURIComponent(agentId)}` : '';
}

function toolToFormValues(row: ToolRead): ToolFormValues {
  return {
    ...TOOL_FORM_INITIAL_VALUES,
    ...row,
    bucket: row.bucket || 'Uncategorized',
    tool_type: row.tool_type === 'mcp' || row.tool_type === 'a2a' ? row.tool_type : 'http',
    headers: JSON.stringify(row.headers || {}, null, 2),
    auth: JSON.stringify(row.auth || {}, null, 2),
    mcp_config: JSON.stringify(row.mcp_config || {}, null, 2),
    input_schema: JSON.stringify(row.input_schema || {}, null, 2),
    output_schema: JSON.stringify(row.output_schema || {}, null, 2),
    allowed_skills: (row.allowed_skills || []).join(','),
    timeout_seconds: row.execution_policy?.timeout_seconds ?? 8,
    execution_mode: row.execution_policy?.execution_mode ?? 'sync',
    async_strategy: row.execution_policy?.async_strategy ?? 'staffdeck_worker',
    status_url: row.execution_policy?.status_url || '',
    poll_interval_seconds: row.execution_policy?.poll_interval_seconds ?? 5,
    task_id_field: row.execution_policy?.task_id_field || 'taskId',
    status_field: row.execution_policy?.status_field || 'status',
    result_field: row.execution_policy?.result_field || 'result',
    status_mapping: JSON.stringify(row.execution_policy?.status_mapping || {}, null, 2),
    max_tracking_seconds: row.execution_policy?.max_tracking_seconds ?? 86400,
    capability_scope: normalizeCapabilityScope(row.capability_scope),
  };
}

export function buildToolPayload(values: ToolFormValues) {
  try {
    if (
      values.tool_type === 'http'
      && values.execution_mode === 'detached'
      && values.async_strategy === 'provider_task'
      && !String(values.status_url || '').trim()
    ) {
      notify.error('Provider-managed async tasks require a status URL.');
      return null;
    }
    return {
      tenant_id: TENANT_ID,
      name: String(values.name || '').trim(),
      display_name: values.display_name,
      description: values.description,
      bucket: values.bucket || 'Uncategorized',
      tool_type: values.tool_type || 'http',
      method: values.method,
      url: String(values.url || '').trim(),
      headers: parseJson(values.headers, {}),
      auth: parseJson(values.auth, {}),
      mcp_config: values.tool_type === 'mcp' || values.tool_type === 'a2a' ? parseJson(values.mcp_config, {}) : {},
      execution_policy: {
        timeout_seconds: Math.max(1, Math.min(3600, Number(values.timeout_seconds) || 8)),
        execution_mode: values.tool_type === 'http' ? values.execution_mode : 'sync',
        async_strategy: values.tool_type === 'http' && values.execution_mode === 'detached'
          ? values.async_strategy
          : 'staffdeck_worker',
        status_url: values.tool_type === 'http'
          && values.execution_mode === 'detached'
          && values.async_strategy === 'provider_task'
          ? String(values.status_url || '').trim() || null
          : null,
        poll_interval_seconds: Math.max(1, Math.min(3600, Number(values.poll_interval_seconds) || 5)),
        task_id_field: String(values.task_id_field || 'taskId').trim(),
        status_field: String(values.status_field || 'status').trim(),
        result_field: String(values.result_field || 'result').trim(),
        status_mapping: parseJson(values.status_mapping, {}),
        max_tracking_seconds: Math.max(1, Math.min(2592000, Number(values.max_tracking_seconds) || 86400)),
      },
      input_schema: parseJson(values.input_schema, {}),
      output_schema: parseJson(values.output_schema, {}),
      allowed_skills: String(values.allowed_skills || '').split(',').map((item) => item.trim()).filter(Boolean),
      capability_scope: normalizeCapabilityScope(values.capability_scope),
      enabled: values.enabled,
    };
  } catch {
    notify.error('Invalid JSON configuration. Check Headers, Auth, Schema, and protocol settings.');
    return null;
  }
}

function buildBucketStats(rows: ToolRead[]) {
  const map = new Map<string, { bucket: string; total: number; enabled: number; disabled: number }>();
  rows.forEach((row) => {
    const bucket = row.bucket || 'Uncategorized';
    const item = map.get(bucket) || { bucket, total: 0, enabled: 0, disabled: 0 };
    item.total += 1;
    if (row.enabled) item.enabled += 1;
    else item.disabled += 1;
    map.set(bucket, item);
  });
  return Array.from(map.values()).sort((a, b) => b.total - a.total || a.bucket.localeCompare(b.bucket, 'en-US'));
}

function parseJson<T>(value: string, fallback: T): T {
  if (!value) return fallback;
  return JSON.parse(value) as T;
}

function safeJsonObject(value: string): Record<string, unknown> {
  try {
    const parsed = JSON.parse(value || '{}');
    return parsed && typeof parsed === 'object' && !Array.isArray(parsed)
      ? parsed as Record<string, unknown>
      : {};
  } catch {
    return {};
  }
}

function formatJson(value: unknown): string {
  return JSON.stringify(value || {}, null, 2);
}

function schemaPropertyCount(schema: Record<string, unknown>): string {
  const properties = schema.properties && typeof schema.properties === 'object'
    ? schema.properties as Record<string, unknown>
    : {};
  return `${Object.keys(properties).length}`;
}

function toolTypeLabel(tool: ToolRead): string {
  return tool.tool_type === 'mcp' ? 'MCP Service' : tool.tool_type === 'a2a' ? 'A2A Agent' : 'HTTP Endpoint';
}

function serverToFormValues(row: MCPServerRead): McpFormValues {
  const connection = row.connection;
  return {
    name: row.name,
    display_name: row.display_name || '',
    description: row.description || '',
    bucket: row.bucket || 'MCP Tool',
    transport: connection.transport,
    url: connection.url || '',
    headers: JSON.stringify(connection.headers || {}, null, 2),
    command: connection.command || '',
    args: (connection.args || []).join('\n'),
    env: JSON.stringify(connection.env || {}, null, 2),
    cwd: connection.cwd || '',
    apps_mode: row.apps_mode || 'disabled',
    capability_scope: normalizeCapabilityScope(row.capability_scope),
    enabled: row.enabled,
  };
}

export function parseMcpArgs(value: string): string[] {
  return String(value || '')
    .split(/\r?\n/)
    .map((item) => item.trim())
    .filter(Boolean);
}

function transportLabel(transport: MCPTransport | string): string {
  return TRANSPORT_OPTIONS.find((item) => item.value === transport)?.label || String(transport);
}

function sanitizeMcpName(raw: string): string {
  const normalized = raw
    .replace(/[^a-zA-Z0-9_]+/g, '_')
    .replace(/_+/g, '_')
    .replace(/^_+/, '');
  return normalized.slice(0, 15);
}

function serverEndpoint(connection: MCPServerConnection): string {
  if (connection.transport === 'stdio') return connection.command || '—';
  if (connection.transport === 'builtin') return 'builtin.demo';
  return connection.url || '—';
}

function exampleFromSchema(schema: Record<string, unknown>): Record<string, unknown> {
  const properties = schema.properties && typeof schema.properties === 'object'
    ? schema.properties as Record<string, Record<string, unknown>>
    : {};
  return Object.fromEntries(
    Object.entries(properties).map(([key, value]) => [key, exampleValue(key, value)]),
  );
}

function exampleValue(key: string, schema: Record<string, unknown>): unknown {
  if (schema.default !== undefined) return schema.default;
  if (schema.example !== undefined) return schema.example;
  if (Array.isArray(schema.enum) && schema.enum.length > 0) return schema.enum[0];
  if (schema.type === 'integer') return 1;
  if (schema.type === 'number') return 1;
  if (schema.type === 'boolean') return true;
  if (schema.type === 'array') return [];
  if (schema.type === 'object') return {};
  return `sample_${key}`;
}
