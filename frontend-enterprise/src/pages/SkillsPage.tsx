import { useEffect, useMemo, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { Ban, CircleCheck, Copy, Eye, RotateCcw, Upload, Users } from 'lucide-react';

import AppHeader from '@/components/AppHeader';
import { ConfirmDialog } from '@/components/ConfirmDialog';
import { DataTable, type DataTableColumn } from '@/components/DataTable';
import { Paginator } from '@/components/Paginator';
import {
  Dialog,
  DialogContent,
  DialogTitle,
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui';
import { Button as UIButton } from '@/components/ui/button';
import { notify } from '@/components/ui/app-toast';
import { cn, formatCount } from '@/lib/utils';
import {
  MENU_CONTENT_CLASS,
  MENU_ITEM_CLASS,
  MENU_ITEM_DANGER_CLASS,
  MOBILE_CARD_CLASS,
  SELECT_TRIGGER_CLASS,
} from '@/lib/enterprise-ui';
import { DetailField } from '@/components/DetailField';
import { ResourceImportDialog } from '@/components/ResourceImportDialog';

import { api, TENANT_ID } from '../api/client';
import IconAdd from '../assets/icons/add.svg?react';
import IconChevronDown from '../assets/icons/chevron-down.svg?react';
import IconClear from '../assets/icons/field-clear.svg?react';
import IconClipboard from '../assets/icons/cap-clipboard.svg?react';
import IconEdit from '../assets/icons/edit.svg?react';
import IconHistory from '../assets/icons/profile-history.svg?react';
import IconMore from '../assets/icons/more.svg?react';
import IconRefresh from '../assets/icons/refresh.svg?react';
import IconSearch from '../assets/icons/search.svg?react';
import IconSkill from '../assets/icons/plaza-skill.svg?react';
import IconTrash from '../assets/icons/trash.svg?react';
import { isEnterpriseAdmin, type EnterpriseAuthUser } from '../auth';
import {
  canManageEmployeeAgent,
  openGalleryAgentId,
  openGalleryImportSourceOptions,
  resourceCreatorName,
  visibleEmployeeAgents,
} from '../employee';
import { useClientPagination } from '../hooks/useClientPagination';
import { isTeamScope, readEmployeeScope } from '../lib/agent-scope-storage';
import { StatusBadge } from './scheduled-tasks/StatusBadge';
import type { BadgeTone } from './scheduled-tasks/shared';
import type { AgentProfileRead, SkillRead, SkillVersionRead } from '../types';

const SKILL_PAGE_SIZE = 10;
const RANKING_PAGE_SIZE = 10;

const STATUS_BADGE: Record<SkillRead['status'], { tone: BadgeTone; text: string }> = {
  draft: { tone: 'blue', text: 'Draft' },
  published: { tone: 'green', text: 'Enabled' },
  archived: { tone: 'gray', text: 'Disabled' },
};

type RankingMode = 'calls' | 'positive' | 'negative';
type RankingScope = 'current' | 'total';
type RankedSkill = SkillRead & { rank: number };
type RankingModalState = { mode: RankingMode; scope: RankingScope };
type SkillStatusFilter = 'all' | SkillRead['status'];
type BranchFilter = 'all' | 'synced' | 'diverged' | 'inactive';
type NumericSkillMetric =
  | 'call_count'
  | 'positive_feedback_count'
  | 'negative_feedback_count'
  | 'positive_rate'
  | 'negative_rate'
  | 'total_call_count'
  | 'total_positive_feedback_count'
  | 'total_negative_feedback_count'
  | 'total_positive_rate'
  | 'total_negative_rate'
  | 'recent_call_count'
  | 'recent_positive_feedback_count'
  | 'recent_negative_feedback_count'
  | 'recent_positive_rate'
  | 'recent_negative_rate';

export default function SkillsPage({
  currentUser,
  onLogout,
}: {
  currentUser?: EnterpriseAuthUser;
  onLogout?: () => void;
} = {}) {
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const [rows, setRows] = useState<SkillRead[]>([]);
  const [versionRows, setVersionRows] = useState<SkillVersionRead[]>([]);
  const [versionSkill, setVersionSkill] = useState<SkillRead | null>(null);
  const [detailVersion, setDetailVersion] = useState<SkillVersionRead | null>(null);
  const [rankingModal, setRankingModal] = useState<RankingModalState | null>(null);
  const [positiveScope, setPositiveScope] = useState<RankingScope>('current');
  const [negativeScope, setNegativeScope] = useState<RankingScope>('current');
  const [versionModalOpen, setVersionModalOpen] = useState(false);
  const [loading, setLoading] = useState(false);
  const [agentId, setAgentId] = useState(readEmployeeScope);
  const [isOverallAgent, setIsOverallAgent] = useState(() => {
    const stored = readEmployeeScope();
    return !stored || stored.includes('overall');
  });
  const [searchText, setSearchText] = useState('');
  const [statusFilter, setStatusFilter] = useState<SkillStatusFilter>('all');
  const [branchFilter, setBranchFilter] = useState<BranchFilter>('all');
  const [agents, setAgents] = useState<AgentProfileRead[]>([]);
  const currentAgent = useMemo(() => agents.find((item) => item.id === agentId), [agents, agentId]);
  const canManageCurrentScope = currentAgent
    ? canManageEmployeeAgent(currentAgent, currentUser)
    : isEnterpriseAdmin(currentUser) && isOverallAgent;
  const [importOpen, setImportOpen] = useState(false);
  const [importMode, setImportMode] = useState<'plaza' | 'employee'>('plaza');
  const [importSourceAgentId, setImportSourceAgentId] = useState('');
  const [importSourceSkills, setImportSourceSkills] = useState<SkillRead[]>([]);
  const [importSelectedSkillIds, setImportSelectedSkillIds] = useState<string[]>([]);
  const [importLoading, setImportLoading] = useState(false);
  const [deleteTarget, setDeleteTarget] = useState<SkillRead | null>(null);
  const [rollbackTarget, setRollbackTarget] = useState<SkillVersionRead | null>(null);
  const [promoteTarget, setPromoteTarget] = useState<SkillRead | null>(null);
  const [confirmLoading, setConfirmLoading] = useState(false);

  const load = async () => {
    setLoading(true);
    try {
      const suffix = agentId ? `&agent_id=${encodeURIComponent(agentId)}` : '';
      const result = await api.get<SkillRead[]>(`/api/enterprise/skills?tenant_id=${TENANT_ID}${suffix}`);
      setRows(result);
      const agentRows = await api.get<AgentProfileRead[]>(`/api/enterprise/agents?tenant_id=${TENANT_ID}`);
      setAgents(agentRows);
      setIsOverallAgent(Boolean(agentRows.find((item) => item.id === agentId)?.is_overall ?? true));
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Load Failed');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [agentId]);

  useEffect(() => {
    if (searchParams.get('add') !== 'plaza') return;
    if (agents.length === 0) return;
    const resourceId = searchParams.get('resourceId') || undefined;
    if (isOverallAgent) {
      notify.warning('Select a digital employee before copying an SOP from the Marketplace.');
    } else {
      void openImport('plaza', resourceId);
    }
    const next = new URLSearchParams(searchParams);
    next.delete('add');
    next.delete('resourceId');
    setSearchParams(next, { replace: true });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [agents.length, isOverallAgent, searchParams, setSearchParams]);

  useEffect(() => {
    const onScopeChange = (event: Event) => {
      const next = (event as CustomEvent<{ agentId?: string }>).detail?.agentId || '';
      setAgentId(next && !isTeamScope(next) ? next : readEmployeeScope());
    };
    window.addEventListener('ultrarag-enterprise-agent-scope-change', onScopeChange);
    return () => window.removeEventListener('ultrarag-enterprise-agent-scope-change', onScopeChange);
  }, []);

  const filteredRows = useMemo(() => {
    const keyword = searchText.trim().toLowerCase();
    return rows.filter((row) => {
      const matchesKeyword =
        !keyword ||
        [
          row.name,
          row.skill_id,
          row.business_domain || '',
          row.description || '',
          row.version,
          resourceCreatorName(row),
        ].some((value) => value.toLowerCase().includes(keyword));
      const matchesStatus = statusFilter === 'all' || row.status === statusFilter;
      const branchState = row.branch_status === 'inactive' ? 'inactive' : row.branch_sync_state || 'synced';
      const matchesBranch = isOverallAgent || branchFilter === 'all' || branchState === branchFilter;
      return matchesKeyword && matchesStatus && matchesBranch;
    });
  }, [branchFilter, isOverallAgent, rows, searchText, statusFilter]);

  const pagination = useClientPagination(filteredRows, SKILL_PAGE_SIZE, `${searchText}|${statusFilter}|${branchFilter}`);

  const rankingRows = useMemo(
    () => ({
      calls: rankByMetric(rows, 'total_call_count'),
      positiveCurrent: rankByMetric(rows, 'positive_rate', 'positive_feedback_count', 'call_count'),
      positiveTotal: rankByMetric(rows, 'total_positive_rate', 'total_positive_feedback_count', 'total_call_count'),
      negativeCurrent: rankByMetric(rows, 'negative_rate', 'negative_feedback_count', 'call_count'),
      negativeTotal: rankByMetric(rows, 'total_negative_rate', 'total_negative_feedback_count', 'total_call_count'),
    }),
    [rows],
  );

  const positiveRankingRows = positiveScope === 'current' ? rankingRows.positiveCurrent : rankingRows.positiveTotal;
  const negativeRankingRows = negativeScope === 'current' ? rankingRows.negativeCurrent : rankingRows.negativeTotal;
  const rankingModalRows = rankingModal ? rankingRowsFor(rankingRows, rankingModal.mode, rankingModal.scope) : [];
  const rankingPagination = useClientPagination(rankingModalRows, RANKING_PAGE_SIZE, rankingModal);

  const columns: DataTableColumn<SkillRead>[] = [
    {
      key: 'name',
      title: 'SOP Name',
      width: 170,
      className: 'text-[#18181a]',
      render: (row) => (
        <span className="block truncate" title={row.name}>
          {row.name}
        </span>
      ),
    },
    {
      key: 'skill_id',
      title: 'SOP ID',
      width: 170,
      render: (row) => (
        <span className="block truncate" title={row.skill_id}>
          {row.skill_id}
        </span>
      ),
    },
    {
      key: 'business_domain',
      title: 'Business Domain',
      width: 120,
      render: (row) => <span className="block truncate">{row.business_domain || '-'}</span>,
    },
    { key: 'version', title: 'Version', width: 80, render: (row) => row.version },
    {
      key: 'branch',
      title: 'Local Version',
      width: 110,
      render: (row) => renderBranchBadge(row, isOverallAgent),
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
    {
      key: 'status',
      title: 'Status',
      width: 100,
      render: (row) => {
        const preset = STATUS_BADGE[row.status] || { tone: 'gray' as BadgeTone, text: row.status };
        return <StatusBadge tone={preset.tone}>{preset.text}</StatusBadge>;
      },
    },
    { key: 'call_count', title: 'Runs', width: 90, render: (row) => row.call_count || 0 },
    { key: 'positive_rate', title: 'Positive Rate', width: 90, render: (row) => percent(row.positive_rate) },
    { key: 'negative_rate', title: 'Negative Rate', width: 90, render: (row) => percent(row.negative_rate) },
    {
      key: 'actions',
      title: 'Actions',
      width: 70,
      align: 'right',
      sticky: 'right',
      render: (row) => renderActions(row),
    },
  ];

  function renderActions(row: SkillRead) {
    if (isOverallAgent && !canManageCurrentScope) {
      return (
        <DropdownMenu>
          <DropdownMenuTrigger
            aria-label="SOP Actions"
            className="ml-auto grid size-7 place-items-center rounded-[8px] text-[#1a71ff] transition-colors outline-none hover:bg-black/5 hover:text-[#4a8dff] focus-visible:bg-black/5"
          >
            <IconMore className="size-3.5" />
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end" className={MENU_CONTENT_CLASS}>
            <DropdownMenuItem className={MENU_ITEM_CLASS} onSelect={() => void openVersions(row)}>
              <IconHistory />
              Version Management
            </DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
      );
    }
    return (
      <DropdownMenu>
        <DropdownMenuTrigger
          aria-label="SOP Actions"
          className="ml-auto grid size-7 place-items-center rounded-[8px] text-[#1a71ff] transition-colors outline-none hover:bg-black/5 hover:text-[#4a8dff] focus-visible:bg-black/5"
        >
          <IconMore className="size-3.5" />
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end" className={MENU_CONTENT_CLASS}>
          <DropdownMenuItem className={MENU_ITEM_CLASS} onSelect={() => openEdit(row)}>
            <IconEdit />
            {isOverallAgent ? 'Edit' : 'Edit Local Version'}
          </DropdownMenuItem>
          <DropdownMenuItem className={MENU_ITEM_CLASS} onSelect={() => void openVersions(row)}>
            <IconHistory />
            Version Management
          </DropdownMenuItem>
          {isOverallAgent && row.status !== 'draft' && (
            <DropdownMenuItem className={MENU_ITEM_CLASS} onSelect={() => void markDraft(row)}>
              <IconEdit />
              Convert to Draft
            </DropdownMenuItem>
          )}
          {row.status === 'published' ? (
            <DropdownMenuItem className={MENU_ITEM_CLASS} onSelect={() => void archive(row)}>
              <Ban />
              {isOverallAgent ? 'Disable' : 'Disable Local Version'}
            </DropdownMenuItem>
          ) : (
            <DropdownMenuItem className={MENU_ITEM_CLASS} onSelect={() => void publish(row)}>
              <CircleCheck />
              {isOverallAgent ? 'Enable' : 'Enable Local Version'}
            </DropdownMenuItem>
          )}
          {!isOverallAgent && (
            <>
              <DropdownMenuItem className={MENU_ITEM_CLASS} onSelect={() => void syncFromOverall(row)}>
                <IconRefresh />
                Sync from Marketplace
              </DropdownMenuItem>
              <DropdownMenuItem className={MENU_ITEM_CLASS} onSelect={() => setPromoteTarget(row)}>
                <Upload />
                Publish to Marketplace
              </DropdownMenuItem>
            </>
          )}
          <DropdownMenuSeparator className="my-[2px] bg-[#eef0f4]" />
          <DropdownMenuItem
            variant="destructive"
            className={MENU_ITEM_DANGER_CLASS}
            onSelect={() => setDeleteTarget(row)}
          >
            <IconTrash />
            {isOverallAgent ? 'Delete' : 'Remove'}
          </DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
    );
  }

  const renderMobileCard = (row: SkillRead) => {
    const preset = STATUS_BADGE[row.status] || { tone: 'gray' as BadgeTone, text: row.status };
    return (
      <article className={MOBILE_CARD_CLASS} key={row.id}>
        <div className="flex min-w-0 items-start justify-between gap-[10px]">
          <div className="min-w-0">
            <strong className="block truncate text-[14px] font-semibold text-[#18181a]">{row.name}</strong>
            <span className="mt-[2px] block truncate text-[12px] text-[#858b9c]">{row.skill_id}</span>
            <span className="mt-[2px] block truncate text-[12px] text-[#858b9c]">Creator: {resourceCreatorName(row) || '-'}</span>
          </div>
          {renderActions(row)}
        </div>
        <div className="mt-[10px] flex flex-wrap items-center gap-[4px]">
          <StatusBadge tone={preset.tone}>{preset.text}</StatusBadge>
          {renderBranchBadge(row, isOverallAgent)}
          {row.business_domain && <StatusBadge tone="gray">{row.business_domain}</StatusBadge>}
        </div>
        <div className="mt-[10px] flex items-center justify-between gap-[10px] text-[12px] text-[#858b9c]">
          <span>{formatCount(row.call_count || 0, 'run')}</span>
          <span>
            Positive {percent(row.positive_rate)} · Negative {percent(row.negative_rate)}
          </span>
        </div>
      </article>
    );
  };

  async function openImport(mode: 'plaza' | 'employee' = 'plaza', selectedResourceId?: string) {
    try {
      const agentRows = agents.length
        ? agents
        : await api.get<AgentProfileRead[]>(`/api/enterprise/agents?tenant_id=${TENANT_ID}`);
      setAgents(agentRows);
      setImportMode(mode);
      const firstSource = mode === 'plaza'
        ? openGalleryAgentId(agentRows)
        : visibleEmployeeAgents(agentRows, currentUser, { activeOnly: true, excludeAgentId: agentId })[0]?.id || '';
      setImportSourceAgentId(firstSource);
      setImportSelectedSkillIds([]);
      setImportOpen(true);
      if (firstSource) {
        const sourceRows = await loadImportSourceSkills(firstSource);
        if (selectedResourceId && sourceRows.some((item) => item.id === selectedResourceId)) {
          setImportSelectedSkillIds([selectedResourceId]);
        }
      } else {
        setImportSourceSkills([]);
      }
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Failed to load employee');
    }
  }

  async function loadImportSourceSkills(sourceAgentId: string): Promise<SkillRead[]> {
    setImportSourceSkills([]);
    setImportSelectedSkillIds([]);
    if (!sourceAgentId) return [];
    try {
      const sourceRows = await api.get<SkillRead[]>(`/api/enterprise/agents/${sourceAgentId}/skills?tenant_id=${TENANT_ID}`);
      const publishedRows = sourceRows.filter((item) => item.status === 'published');
      setImportSourceSkills(publishedRows);
      return publishedRows;
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Failed to load source SOP');
      return [];
    }
  }

  async function submitImportSkills() {
    if (!agentId) {
      notify.warning('Select a digital employee first.');
      return;
    }
    if (!importSourceAgentId) {
      notify.warning(importMode === 'plaza' ? 'Select the Marketplace' : 'Select an employee to copy from');
      return;
    }
    if (importSelectedSkillIds.length === 0) {
      notify.warning('Select an SOP to copy');
      return;
    }
    setImportLoading(true);
    try {
      const result = await api.post<{
        imported: Array<{ name?: string; dependency_warning?: string }>;
        missing: Array<Record<string, unknown>>;
      }>(
        `/api/enterprise/agents/${agentId}/resources/import`,
        {
          tenant_id: TENANT_ID,
          source_agent_id: importSourceAgentId,
          resource_type: 'skill',
          resource_ids: importSelectedSkillIds,
        },
      );
      const importedCount = result.imported?.length || 0;
      const missingCount = result.missing?.length || 0;
      notify.success(`Copied ${formatCount(importedCount, 'SOP')}${missingCount ? `; ${missingCount} not copied` : ''}.`);
      for (const item of result.imported ?? []) {
        if (item.dependency_warning) {
          const name = item.name || 'SOP';
          notify.warning(`${name} was copied. Configure its required resources before enabling it. ${item.dependency_warning}`);
        }
      }
      setImportOpen(false);
      await load();
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Copy Failed');
    } finally {
      setImportLoading(false);
    }
  }

  function openCreate() {
    const params = new URLSearchParams({
      mode: 'create',
      workspace_id: createDistillWorkspaceId(),
    });
    if (agentId) params.set('agent_id', agentId);
    navigate(`/enterprise/skills/distill?${params.toString()}`);
  }

  function openEdit(row: SkillRead) {
    const suffix = agentId ? `&agent_id=${encodeURIComponent(agentId)}` : '';
    navigate(`/enterprise/skills/distill?skill_id=${encodeURIComponent(row.skill_id)}${suffix}`);
  }

  async function publish(row: SkillRead) {
    try {
      await api.post(`/api/enterprise/skills/${row.skill_id}/publish?tenant_id=${TENANT_ID}${agentQuery()}`);
      notify.success('Enabled');
      await load();
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Enable Failed');
    }
  }

  async function archive(row: SkillRead) {
    try {
      await api.post(`/api/enterprise/skills/${row.skill_id}/archive?tenant_id=${TENANT_ID}${agentQuery()}`);
      notify.success('Disabled');
      await load();
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Disable Failed');
    }
  }

  async function markDraft(row: SkillRead) {
    try {
      await api.post(`/api/enterprise/skills/${row.skill_id}/draft?tenant_id=${TENANT_ID}${agentQuery()}`);
      notify.success('Converted to Draft');
      await load();
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Failed to Convert to Draft');
    }
  }

  async function openVersions(row: SkillRead) {
    setVersionSkill(row);
    setVersionModalOpen(true);
    setVersionRows([]);
    try {
      const result = await api.get<SkillVersionRead[]>(
        `/api/enterprise/skills/${encodeURIComponent(row.skill_id)}/versions?tenant_id=${TENANT_ID}${agentQuery()}`,
      );
      setVersionRows(result);
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Failed to load version');
    }
  }

  async function showVersionDetail(row: SkillVersionRead) {
    try {
      const result = await api.get<SkillVersionRead>(
        `/api/enterprise/skills/${encodeURIComponent(row.skill_id)}/versions/${encodeURIComponent(row.version)}?tenant_id=${TENANT_ID}${agentQuery()}`,
      );
      setDetailVersion(result);
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Failed to load version details');
    }
  }

  async function syncFromOverall(row: SkillRead) {
    if (!agentId) return;
    try {
      const result = await api.post<{ dependency_warning?: string }>(
        `/api/enterprise/agents/${agentId}/skills/${encodeURIComponent(row.skill_id)}/sync-from-overall?tenant_id=${TENANT_ID}`,
      );
      if (result?.dependency_warning) {
        notify.warning(`${row.name} was copied. Configure its required resources before enabling it. ${result.dependency_warning}`);
      } else {
        notify.success('Synced from Marketplace');
      }
      await load();
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Sync Failed');
    }
  }

  async function confirmDelete() {
    const row = deleteTarget;
    if (!row) return;
    const branchMode = !isOverallAgent;
    setConfirmLoading(true);
    try {
      await api.delete(`/api/enterprise/skills/${row.skill_id}?tenant_id=${TENANT_ID}${agentQuery()}`);
      notify.success(branchMode ? 'Removed' : 'Deleted');
      setDeleteTarget(null);
      await load();
    } catch (error) {
      notify.error(error instanceof Error ? error.message : branchMode ? 'Remove Failed' : 'Delete Failed');
    } finally {
      setConfirmLoading(false);
    }
  }

  async function confirmRollback() {
    const row = rollbackTarget;
    if (!row) return;
    setConfirmLoading(true);
    try {
      const result = await api.post<SkillRead>(
        `/api/enterprise/skills/${encodeURIComponent(row.skill_id)}/versions/${encodeURIComponent(row.version)}/rollback?tenant_id=${TENANT_ID}${agentQuery()}`,
      );
      notify.success(`Roll Back to ${row.version}`);
      setRollbackTarget(null);
      await load();
      await openVersions(result);
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Rollback Failed');
    } finally {
      setConfirmLoading(false);
    }
  }

  async function confirmPromote() {
    const row = promoteTarget;
    if (!row || !agentId) return;
    setConfirmLoading(true);
    try {
      await api.post(
        `/api/enterprise/agents/${agentId}/skills/${encodeURIComponent(row.skill_id)}/promote-to-overall?tenant_id=${TENANT_ID}`,
      );
      notify.success('Published to Marketplace');
      setPromoteTarget(null);
      await load();
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Publish Failed');
    } finally {
      setConfirmLoading(false);
    }
  }

  function agentQuery() {
    return agentId ? `&agent_id=${encodeURIComponent(agentId)}` : '';
  }

  const listEmptyText = isOverallAgent
    ? canManageCurrentScope ? 'No SOPs yet. Click "Add" to create one.' : 'No SOP'
    : 'No local SOPs for the current employee.';

  return (
    <div className="min-h-full box-border px-[48px] pt-[32px] pb-[43px] max-[900px]:px-[16px]" aria-busy={loading}>
      <AppHeader onLogout={onLogout} userName={currentUser?.username} title="SOPs" />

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
        {canManageCurrentScope && (
          <DropdownMenu>
            <DropdownMenuTrigger data-guide-target="sop-create" className="flex h-[34px] items-center gap-[4px] rounded-[10px] bg-[#18181a] px-[20px] text-[12px] font-normal text-white outline-none transition-colors hover:bg-[#303030]">
              <IconAdd className="size-[14px]" />
              Add
              <IconChevronDown className="size-[12px]" />
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end" className={MENU_CONTENT_CLASS}>
              <DropdownMenuItem className={MENU_ITEM_CLASS} onSelect={() => openCreate()}>
                <IconAdd />
                New Blank SOP
              </DropdownMenuItem>
              {!isOverallAgent && (
                <DropdownMenuItem className={MENU_ITEM_CLASS} onSelect={() => void openImport('plaza')}>
                  <Copy />
                  Copy from Marketplace
                </DropdownMenuItem>
              )}
              {!isOverallAgent && (
                <DropdownMenuItem className={MENU_ITEM_CLASS} onSelect={() => void openImport('employee')}>
                  <Users />
                  Copy from Digital Employee
                </DropdownMenuItem>
              )}
            </DropdownMenuContent>
          </DropdownMenu>
        )}
      </div>

      <div className="flex flex-col gap-[24px] rounded-[20px_20px_0_0] bg-white p-[18px_18px_24px_18px] shadow-[0_-4px_16px_0_rgba(0,0,0,0.05)]">
        <div className="flex flex-col gap-[18px]">
          <div className="flex items-center gap-[6px] px-[12px] text-[#757f9c]">
            <IconClipboard className="size-[14px] shrink-0" />
            <span className="text-[14px] font-normal leading-none">{isOverallAgent ? 'Marketplace SOPs' : 'Local SOPs'}</span>
          </div>

          <div className="flex flex-wrap items-center gap-[16px]">
            <label className="flex h-[34px] w-[260px] items-center gap-[8px] overflow-hidden rounded-[10px] border-[0.5px] border-[#e3e7f1] bg-white px-[12px] transition-colors focus-within:border-[#18181a] max-[900px]:w-full">
              <IconSearch className="size-[14px] shrink-0 text-[#858b9c]" />
              <input
                autoComplete="off"
                data-1p-ignore="true"
                data-lpignore="true"
                data-bwignore="true"
                value={searchText}
                placeholder="Search SOP Name, ID, business domain"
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
            <Select value={statusFilter} onValueChange={(value) => setStatusFilter(value as SkillStatusFilter)}>
              <SelectTrigger className={cn(SELECT_TRIGGER_CLASS, 'w-[130px]')} aria-label="Status Filter">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="all">All Statuses</SelectItem>
                <SelectItem value="published">Enabled</SelectItem>
                <SelectItem value="draft">Draft</SelectItem>
                <SelectItem value="archived">Disabled</SelectItem>
              </SelectContent>
            </Select>
            {!isOverallAgent && (
              <Select value={branchFilter} onValueChange={(value) => setBranchFilter(value as BranchFilter)}>
                <SelectTrigger className={cn(SELECT_TRIGGER_CLASS, 'w-[130px]')} aria-label="Version Filter">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="all">All Versions</SelectItem>
                  <SelectItem value="synced">Synchronized</SelectItem>
                  <SelectItem value="diverged">Local Version</SelectItem>
                  <SelectItem value="inactive">Disabled</SelectItem>
                </SelectContent>
              </Select>
            )}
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
              aria-label="SOP List"
              columns={columns}
              data={pagination.pagedItems}
              rowKey={(row) => row.id}
              loading={loading}
              emptyText={listEmptyText}
            />
          </div>

          {filteredRows.length > 0 && (
            <Paginator
              aria-label="SOP Pagination"
              className="mt-0 mb-[6px]"
              page={pagination.page}
              pageCount={pagination.pageCount}
              onChange={pagination.setPage}
            />
          )}
        </div>

        <div className="grid grid-cols-1 gap-[16px] lg:grid-cols-3">
          <RankingCard
            title="Most Used SOPs"
            rows={rankingRows.calls.slice(0, 5)}
            value={(row) => `Runs: ${row.total_call_count || 0}`}
            onMore={() => setRankingModal({ mode: 'calls', scope: 'total' })}
          />
          <RankingCard
            title="Top-Rated SOPs"
            rows={positiveRankingRows.slice(0, 5)}
            value={(row) => percent(positiveScope === 'current' ? row.positive_rate : row.total_positive_rate)}
            version={(row) => rankingVersionText(row, positiveScope)}
            scope={positiveScope}
            onScopeChange={setPositiveScope}
            onMore={() => setRankingModal({ mode: 'positive', scope: positiveScope })}
          />
          <RankingCard
            title="SOPs to Improve"
            rows={negativeRankingRows.slice(0, 5)}
            value={(row) => percent(negativeScope === 'current' ? row.negative_rate : row.total_negative_rate)}
            version={(row) => rankingVersionText(row, negativeScope)}
            scope={negativeScope}
            onScopeChange={setNegativeScope}
            onMore={() => setRankingModal({ mode: 'negative', scope: negativeScope })}
          />
        </div>
      </div>

      <ResourceImportDialog
        open={importOpen}
        loading={importLoading}
        icon={<IconSkill className="size-[14px] shrink-0" />}
        title={importMode === 'plaza' ? 'Copy SOP from Marketplace' : 'Copy SOP from a digital employee'}
        sourcePlaceholder={importMode === 'plaza' ? 'Select Marketplace' : 'Select Copy Source'}
        sources={importMode === 'plaza'
          ? openGalleryImportSourceOptions(agents, 'Marketplace')
          : visibleEmployeeAgents(agents, currentUser, { activeOnly: true, excludeAgentId: agentId })
            .map((item) => ({ value: item.id, label: item.name }))}
        sourceId={importSourceAgentId}
        itemsLabel="Select SOP"
        items={importSourceSkills.map((item) => ({
          id: item.id,
          label: (
            <>
              {item.name}
              <span className="text-[#858b9c]"> · {item.skill_id}</span>
            </>
          ),
        }))}
        selectedIds={importSelectedSkillIds}
        emptyText="No SOPs are available to copy."
        note={
          importMode === 'plaza'
            ? 'Copy an available SOP from the Marketplace. Items that cannot be copied are hidden.'
            : 'Copy an SOP from another employee. Only SOPs you can copy are listed.'
        }
        onSourceChange={(value) => {
          setImportSourceAgentId(value);
          void loadImportSourceSkills(value);
        }}
        onSelectedChange={setImportSelectedSkillIds}
        onClose={() => setImportOpen(false)}
        onSubmit={() => void submitImportSkills()}
      />

      <RankingDialog
        modal={rankingModal}
        rows={rankingPagination.pagedItems}
        page={rankingPagination.page}
        pageCount={rankingPagination.pageCount}
        onPageChange={rankingPagination.setPage}
        total={rankingModalRows.length}
        onClose={() => setRankingModal(null)}
      />

      <VersionsDialog
        open={versionModalOpen}
        skill={versionSkill}
        rows={versionRows}
        loading={loading}
        onDetail={(row) => void showVersionDetail(row)}
        onRollback={(row) => setRollbackTarget(row)}
        onClose={() => {
          setVersionModalOpen(false);
          setVersionSkill(null);
        }}
      />

      <VersionDetailDialog detail={detailVersion} onClose={() => setDetailVersion(null)} />

      <ConfirmDialog
        open={Boolean(deleteTarget)}
        onOpenChange={(open) => !open && setDeleteTarget(null)}
        loading={confirmLoading}
        title={
          deleteTarget
            ? `${isOverallAgent ? 'Delete' : 'Remove'} SOP “${deleteTarget.name}”?`
            : ''
        }
        description={
          isOverallAgent
            ? 'Deletion keeps conversation history, but removes this flow from the organization SOP list.'
            : 'This only hides the SOP for the current employee. The Marketplace and other employees keep it.'
        }
        confirmText={isOverallAgent ? 'Delete' : 'Remove'}
        onConfirm={() => void confirmDelete()}
      />

      <ConfirmDialog
        open={Boolean(rollbackTarget)}
        onOpenChange={(open) => !open && setRollbackTarget(null)}
        loading={confirmLoading}
        destructive={false}
        title={rollbackTarget ? `Roll Back to Version ${rollbackTarget.version}?` : ''}
        description={
          rollbackTarget
            ? `Switch this SOP to “${rollbackTarget.name}”, version ${rollbackTarget.version}? Conversation history and feedback will be preserved.`
            : ''
        }
        confirmText="Roll Back"
        onConfirm={() => void confirmRollback()}
      />

      <ConfirmDialog
        open={Boolean(promoteTarget)}
        onOpenChange={(open) => !open && setPromoteTarget(null)}
        loading={confirmLoading}
        destructive={false}
        title={promoteTarget ? `Publish “${promoteTarget.name}” to the Marketplace?` : ''}
        description="This publishes the current employee’s local version as a reusable new SOP version in the Marketplace."
        confirmText="Publish"
        onConfirm={() => void confirmPromote()}
      />
    </div>
  );
}

function createDistillWorkspaceId(): string {
  if (typeof window.crypto?.randomUUID === 'function') {
    return window.crypto.randomUUID();
  }
  return `${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 10)}`;
}

function renderBranchBadge(row: SkillRead, isOverallAgent: boolean) {
  if (isOverallAgent) return <StatusBadge tone="gray">Marketplace Version</StatusBadge>;
  if (row.branch_status === 'inactive') return <StatusBadge tone="gray">Disabled</StatusBadge>;
  const state = row.branch_sync_state || 'synced';
  return state === 'diverged' ? (
    <StatusBadge tone="orange">Local Version</StatusBadge>
  ) : (
    <StatusBadge tone="green">Synchronized</StatusBadge>
  );
}

function ScopeToggle({ value, onChange }: { value: RankingScope; onChange: (scope: RankingScope) => void }) {
  return (
    <div className="inline-flex items-center rounded-[8px] bg-[#f2f3f7] p-[2px]">
      {(['current', 'total'] as RankingScope[]).map((scope) => (
        <button
          key={scope}
          type="button"
          onClick={() => onChange(scope)}
          className={cn(
            'rounded-[6px] px-[10px] py-[3px] text-[11px] leading-none transition-colors',
            value === scope
              ? 'bg-white text-[#18181a] shadow-sm'
              : 'text-[#858b9c] hover:text-[#18181a]',
          )}
        >
          {scope === 'current' ? 'Current' : 'Overall Ranking'}
        </button>
      ))}
    </div>
  );
}

function RankingCard({
  title,
  rows,
  value,
  version,
  scope,
  onScopeChange,
  onMore,
}: {
  title: string;
  rows: RankedSkill[];
  value: (row: RankedSkill) => string;
  version?: (row: RankedSkill) => string;
  scope?: RankingScope;
  onScopeChange?: (scope: RankingScope) => void;
  onMore: () => void;
}) {
  return (
    <section className="flex flex-col rounded-[14px] border border-[#eef0f4] bg-white p-[16px]">
      <header className="mb-[8px] flex items-center justify-between gap-[8px]">
        <span className="text-[13px] font-medium text-[#18181a]">{title}</span>
        <div className="flex items-center gap-[8px]">
          {scope && onScopeChange && <ScopeToggle value={scope} onChange={onScopeChange} />}
          <button
            type="button"
            onClick={onMore}
            className="text-[12px] text-[#1a71ff] transition-colors hover:text-[#4a8dff]"
          >
            View More
          </button>
        </div>
      </header>
      {rows.length === 0 ? (
        <div className="py-[28px] text-center text-[12px] text-[#858b9c]">No data</div>
      ) : (
        <div className="flex flex-col">
          {rows.map((row) => (
            <div
              key={`${title}_${row.skill_id}`}
              className="flex items-center gap-[10px] border-b border-[#f2f3f7] py-[9px] last:border-0"
            >
              <span className="grid size-[20px] shrink-0 place-items-center rounded-[6px] bg-[#f6f6f6] text-[11px] leading-none text-[#464c5e]">
                {row.rank}
              </span>
              <div className="min-w-0 flex-1">
                <div className="truncate text-[12px] text-[#18181a]" title={row.name}>
                  {row.name}
                </div>
                {version && <div className="text-[11px] text-[#858b9c]">{version(row)}</div>}
              </div>
              <strong className="shrink-0 text-[12px] font-medium text-[#18181a]">{value(row)}</strong>
            </div>
          ))}
        </div>
      )}
    </section>
  );
}

function RankingDialog({
  modal,
  rows,
  page,
  pageCount,
  onPageChange,
  total,
  onClose,
}: {
  modal: RankingModalState | null;
  rows: RankedSkill[];
  page: number;
  pageCount: number;
  onPageChange: (page: number) => void;
  total: number;
  onClose: () => void;
}) {
  const mode = modal?.mode || 'calls';
  const scope = modal?.scope || 'total';
  const columns: DataTableColumn<RankedSkill>[] = [
    { key: 'rank', title: 'Rank', width: 60, render: (row) => row.rank },
    {
      key: 'name',
      title: 'SOP Name',
      width: 180,
      className: 'text-[#18181a]',
      render: (row) => (
        <span className="block min-[180px]" title={row.name}>
          {row.name}
        </span>
      ),
    },
    {
      key: 'skill_id',
      width: 80,
      title: 'SOP ID',
      render: (row) => (
        <span className="block truncate" title={row.skill_id}>
          {row.skill_id}
        </span>
      ),
    },
    { key: 'version', title: scope === 'current' ? 'Version' : 'Version Scope', width: 110, render: (row) => rankingVersionText(row, scope) },
    {
      key: 'domain',
      title: 'Business Domain',
      width: 120,
      render: (row) => <span className="block truncate">{row.business_domain || '-'}</span>,
    },
    { key: 'metric', title: rankingMetricTitle(mode, scope), width: 120, render: (row) => rankingMetricValue(row, mode, scope) },
    { key: 'calls', title: 'Runs', render: (row) => rankingCalls(row, scope) },
    { key: 'pos', title: 'Positive Rate', render: (row) => percent(rankingPositiveRate(row, scope)) },
    { key: 'neg', title: 'Negative Rate', render: (row) => percent(rankingNegativeRate(row, scope)) },
    { key: 'fb', title: 'Feedback Count', render: (row) => rankingFeedbackText(row, scope) },
  ];
  return (
    <Dialog open={Boolean(modal)} onOpenChange={(next) => !next && onClose()}>
      <DialogContent
        aria-describedby={undefined}
        className="flex max-h-[calc(100dvh-4rem)] w-[calc(100%-2rem)] flex-col gap-[16px] overflow-hidden rounded-[14px] px-[20px] py-[16px] sm:max-w-[1000px]"
      >
        <div className="flex items-center gap-[6px] px-[12px] text-[#757f9c]">
          <IconSkill className="size-[14px] shrink-0" />
          <DialogTitle className="text-[14px] font-normal leading-none text-[#757f9c]">
            {rankingTitle(mode, scope)}
          </DialogTitle>
        </div>

        <div className="flex min-h-0 flex-1 flex-col gap-[16px] overflow-y-auto px-[12px]">
          <div className="overflow-x-auto">
            <DataTable
              aria-label="SOP Ranking"
              className="min-w-[900px]"
              columns={columns}
              data={rows}
              rowKey={(row) => row.skill_id}
              emptyText="No data"
            />
          </div>
          {total > 0 && (
            <Paginator aria-label="Ranking Pagination" page={page} pageCount={pageCount} onChange={onPageChange} />
          )}
        </div>
      </DialogContent>
    </Dialog>
  );
}

function VersionsDialog({
  open,
  skill,
  rows,
  loading,
  onDetail,
  onRollback,
  onClose,
}: {
  open: boolean;
  skill: SkillRead | null;
  rows: SkillVersionRead[];
  loading: boolean;
  onDetail: (row: SkillVersionRead) => void;
  onRollback: (row: SkillVersionRead) => void;
  onClose: () => void;
}) {
  const columns: DataTableColumn<SkillVersionRead>[] = [
    { key: 'version', title: 'Version', width: 100, className: 'text-[#18181a]', render: (row) => row.version },
    {
      key: 'name',
      title: 'SOP Name',
      render: (row) => (
        <span className="block truncate" title={row.name}>
          {row.name}
        </span>
      ),
    },
    {
      key: 'domain',
      title: 'Business Domain',
      width: 130,
      render: (row) => <span className="block truncate">{row.business_domain || '-'}</span>,
    },
    { key: 'calls', title: 'Runs', width: 100, render: (row) => row.call_count || 0 },
    { key: 'pos', title: 'Positive Rate', width: 90, render: (row) => percent(row.positive_rate) },
    { key: 'neg', title: 'Negative Rate', width: 90, render: (row) => percent(row.negative_rate) },
    { key: 'updated', title: 'Last Updated', width: 120, render: (row) => row.updated_at.slice(0, 10) },
    {
      key: 'actions',
      title: 'Actions',
      width: 70,
      align: 'right',
      render: (row) => {
        const isCurrent = row.version === skill?.version;
        return (
          <DropdownMenu>
            <DropdownMenuTrigger
              aria-label="Version Actions"
              className="ml-auto grid size-7 place-items-center rounded-[8px] text-[#1a71ff] transition-colors outline-none hover:bg-black/5 hover:text-[#4a8dff] focus-visible:bg-black/5"
            >
              <IconMore className="size-3.5" />
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end" className={MENU_CONTENT_CLASS}>
              <DropdownMenuItem className={MENU_ITEM_CLASS} onSelect={() => onDetail(row)}>
                <Eye />
                View Details
              </DropdownMenuItem>
              <DropdownMenuItem
                className={MENU_ITEM_CLASS}
                disabled={isCurrent}
                onSelect={() => onRollback(row)}
              >
                <RotateCcw />
                {isCurrent ? 'Current Version' : 'Roll Back to this Version'}
              </DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
        );
      },
    },
  ];
  return (
    <Dialog open={open} onOpenChange={(next) => !next && onClose()}>
      <DialogContent
        aria-describedby={undefined}
        className="flex max-h-[calc(100dvh-4rem)] w-[calc(100%-2rem)] flex-col gap-[16px] overflow-hidden rounded-[14px] px-[20px] py-[16px] sm:max-w-[960px]"
      >
        <div className="flex items-center gap-[6px] px-[12px] text-[#757f9c]">
          <IconHistory className="size-[14px] shrink-0" />
          <DialogTitle className="min-w-0 truncate text-[14px] font-normal leading-none text-[#757f9c]">
            Version Management{skill ? `: ${skill.name}` : ''}
          </DialogTitle>
        </div>

        <div className="flex min-h-0 flex-1 flex-col overflow-y-auto px-[12px]">
          <div className="overflow-x-auto">
            <DataTable
              aria-label="SOP Version"
              className="min-w-[820px]"
              columns={columns}
              data={rows}
              rowKey={(row) => row.id}
              loading={loading}
              emptyText="No version history"
            />
          </div>
        </div>
      </DialogContent>
    </Dialog>
  );
}

function VersionDetailDialog({
  detail,
  onClose,
}: {
  detail: SkillVersionRead | null;
  onClose: () => void;
}) {
  return (
    <Dialog open={Boolean(detail)} onOpenChange={(next) => !next && onClose()}>
      <DialogContent
        aria-describedby={undefined}
        className="flex max-h-[calc(100dvh-4rem)] w-[calc(100%-2rem)] flex-col gap-[16px] overflow-hidden rounded-[14px] px-[20px] py-[16px] sm:max-w-[900px]"
      >
        <div className="flex items-center gap-[6px] px-[12px] text-[#757f9c]">
          <IconSkill className="size-[14px] shrink-0" />
          <DialogTitle className="min-w-0 truncate text-[14px] font-normal leading-none text-[#757f9c]">
            {detail ? `Version Details: ${detail.name} / ${detail.version}` : 'Version Details'}
          </DialogTitle>
        </div>

        {detail && (
          <div className="flex min-h-0 flex-1 flex-col gap-[16px] overflow-y-auto px-[12px]">
            <div className="grid grid-cols-2 gap-[10px] max-[520px]:grid-cols-1">
              {/* <DetailField label="SOP ID">{detail.skill_id}</DetailField> */}
              <DetailField label="Version">{detail.version}</DetailField>
              <DetailField label="Business Domain">{detail.business_domain || '-'}</DetailField>
              <DetailField label="Status">{statusText(detail.status)}</DetailField>
              <DetailField label="Runs">{detail.call_count || 0}</DetailField>
              <DetailField label="Positive Rate">{percent(detail.positive_rate)}</DetailField>
              <DetailField label="Negative Rate">{percent(detail.negative_rate)}</DetailField>
              <DetailField label="Last Updated">{detail.updated_at.slice(0, 10)}</DetailField>
            </div>
            <pre className="overflow-x-auto rounded-[12px] bg-[#f6f6f6] p-[14px] text-[12px] leading-[1.7] text-[#464c5e] wrap-anywhere whitespace-pre-wrap">
              {skillSourceText(detail)}
            </pre>
          </div>
        )}
      </DialogContent>
    </Dialog>
  );
}

function rankByMetric(
  rows: SkillRead[],
  field: NumericSkillMetric,
  tieBreaker?: NumericSkillMetric,
  callTieBreaker: NumericSkillMetric = 'total_call_count',
): RankedSkill[] {
  return [...rows]
    .sort((a, b) => {
      const primary = (b[field] || 0) - (a[field] || 0);
      if (primary !== 0) return primary;
      if (tieBreaker) {
        const secondary = (b[tieBreaker] || 0) - (a[tieBreaker] || 0);
        if (secondary !== 0) return secondary;
      }
      return (b[callTieBreaker] || 0) - (a[callTieBreaker] || 0);
    })
    .map((row, index) => ({ ...row, rank: index + 1 }));
}

function percent(value: number | undefined): string {
  return `${Math.round((value || 0) * 100)}%`;
}

function rankingTitle(mode: RankingMode, scope: RankingScope): string {
  if (mode === 'calls') return 'All-time runs';
  if (mode === 'positive') return scope === 'current' ? 'Positive ratings for the current version' : 'All-time positive ratings';
  return scope === 'current' ? 'Negative ratings for the current version' : 'All-time negative ratings';
}

function rankingRowsFor(
  rows: {
    calls: RankedSkill[];
    positiveCurrent: RankedSkill[];
    positiveTotal: RankedSkill[];
    negativeCurrent: RankedSkill[];
    negativeTotal: RankedSkill[];
  },
  mode: RankingMode,
  scope: RankingScope,
): RankedSkill[] {
  if (mode === 'calls') return rows.calls;
  if (mode === 'positive') return scope === 'current' ? rows.positiveCurrent : rows.positiveTotal;
  return scope === 'current' ? rows.negativeCurrent : rows.negativeTotal;
}

function rankingVersionText(row: SkillRead, scope: RankingScope): string {
  return scope === 'current' ? `v${row.version}` : 'All Versions';
}

function rankingMetricTitle(mode: RankingMode, scope: RankingScope): string {
  if (mode === 'calls') return 'All-time Runs';
  if (mode === 'positive') return scope === 'current' ? 'Current Positive Rate' : 'Overall Positive Rate';
  return scope === 'current' ? 'Current Negative Rate' : 'Overall Negative Rate';
}

function rankingMetricValue(row: SkillRead, mode: RankingMode, scope: RankingScope): string {
  if (mode === 'calls') return `Runs: ${row.total_call_count || 0}`;
  if (mode === 'positive') return percent(scope === 'current' ? row.positive_rate : row.total_positive_rate);
  return percent(scope === 'current' ? row.negative_rate : row.total_negative_rate);
}

function rankingCalls(row: SkillRead, scope: RankingScope): number {
  return scope === 'current' ? row.call_count || 0 : row.total_call_count || 0;
}

function rankingPositiveRate(row: SkillRead, scope: RankingScope): number {
  return scope === 'current' ? row.positive_rate || 0 : row.total_positive_rate || 0;
}

function rankingNegativeRate(row: SkillRead, scope: RankingScope): number {
  return scope === 'current' ? row.negative_rate || 0 : row.total_negative_rate || 0;
}

function rankingFeedbackText(row: SkillRead, scope: RankingScope): string {
  if (scope === 'current') {
    return `${row.positive_feedback_count || 0}/${row.negative_feedback_count || 0}`;
  }
  return `${row.total_positive_feedback_count || 0}/${row.total_negative_feedback_count || 0}`;
}

function statusText(status: string): string {
  return STATUS_BADGE[status as SkillRead['status']]?.text || status;
}

function skillSourceText(row: SkillVersionRead): string {
  const skill = row.content;
  const nodes = skillGraphSteps(skill);
  return [
    `# ${skill.name}`,
    `- skill_id: ${skill.skill_id}`,
    `- version: ${skill.version}`,
    `- business_domain: ${skill.business_domain || '-'}`,
    `- description: ${skill.description || '-'}`,
    `- trigger_intents: ${formatList(skill.trigger_intents)}`,
    `- user_utterance_examples: ${formatList(skill.user_utterance_examples)}`,
    `- goal: ${formatList(skill.goal)}`,
    `- required_info: ${formatList(skill.required_info)}`,
    `- response_rules: ${formatList(skill.response_rules)}`,
    '',
    '## Detailed Nodes',
    ...nodes.flatMap((step, index) => [
      '',
      `### Node ${index + 1}: ${String(step.name || step.node_id || '-')}`,
      `- node_id: ${String(step.node_id || '-')}`,
      `- node_type: ${String(step.type || 'collect_info')}`,
      `- condition: ${String(step.condition || '-')}`,
      `- instruction: ${String(step.instruction || '-')}`,
      `- expected_user_info: ${formatList(step.expected_user_info)}`,
      `- allowed_actions: ${formatList(step.allowed_actions)}`,
    ]),
  ].join('\n');
}

function skillGraphSteps(skill: SkillVersionRead['content']): Array<Record<string, unknown>> {
  if (Array.isArray(skill.nodes) && skill.nodes.length > 0) {
    return skill.nodes.map((node, index) => ({
      node_id: node.node_id || `node_${index + 1}`,
      type: node.type || 'collect_info',
      condition: node.condition || '',
      name: node.name || node.node_id || `Node ${index + 1}`,
      instruction: node.instruction || '',
      expected_user_info: Array.isArray(node.expected_user_info) ? node.expected_user_info : [],
      allowed_actions: Array.isArray(node.allowed_actions) ? node.allowed_actions : [],
    }));
  }
  return [];
}

function formatList(value: unknown): string {
  if (!Array.isArray(value) || value.length === 0) return '-';
  return value.map(String).join(', ');
}
