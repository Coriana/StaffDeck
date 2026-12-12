import { UnderlineTabs, type UnderlineTabItem } from '@/components/ui';
import { notify } from '@/components/ui/app-toast';

import IconSearch from '../assets/icons/search.svg?react';

import { useEffect, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';

import { api, TENANT_ID } from '../api/client';
import { isGalleryEmployee, type EnterpriseAuthUser } from '../auth';

import AppHeader from '../components/AppHeader';
import { ConfirmDialog } from '../components/ConfirmDialog';
import EmployeeAvatarEditor from '../components/EmployeeAvatarEditor';
import EmployeeCard from '../components/EmployeeCard';
import EmployeeProfileEditor from '../components/EmployeeProfileEditor';
import TeamCard, { teamLeader } from '../components/TeamCard';
import {
  canManageEmployeeAgent,
  employeeDisplayName,
  employeeDisplayNameWithCreator,
  employeeProfile,
} from '../employee';
import type { AgentProfileRead, TeamRead } from '../types';

const ENTERPRISE_AGENT_STORAGE_KEY = 'ultrarag_enterprise_agent_scope';

type GalleryScope = 'all' | 'mine' | 'teams' | 'gallery' | 'shared';

export default function EmployeeGalleryPage({
  currentUser,
  isAdmin = false,
  onStartChat,
  onLogout,
}: {
  currentUser?: EnterpriseAuthUser;
  isAdmin?: boolean;
  onStartChat?: (agent: AgentProfileRead) => void | Promise<void>;
  onLogout?: () => void;
}) {
  const [agents, setAgents] = useState<AgentProfileRead[]>([]);
  const [teams, setTeams] = useState<TeamRead[]>([]);
  const [teamsLoadFailed, setTeamsLoadFailed] = useState(false);
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState('');
  const [avatarAgent, setAvatarAgent] = useState<AgentProfileRead | null>(null);
  const [profileAgent, setProfileAgent] = useState<AgentProfileRead | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<AgentProfileRead | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [startingAgentId, setStartingAgentId] = useState<string | null>(null);
  const [startingTeamId, setStartingTeamId] = useState<string | null>(null);
  const [searchTerm, setSearchTerm] = useState('');
  const [scope, setScope] = useState<GalleryScope>('all');
  const loadGeneration = useRef(0);
  const navigate = useNavigate();

  async function load() {
    const generation = ++loadGeneration.current;
    setLoading(true);
    setAgents([]);
    setLoadError('');
    try {
      const queryScope = scope === 'all' || scope === 'teams' ? 'available' : scope;
      const rows = await api.get<AgentProfileRead[]>(`/api/enterprise/agents?tenant_id=${TENANT_ID}&scope=${queryScope}&view=summary`);
      if (generation !== loadGeneration.current) return;
      setAgents(rows);
    } catch (error) {
      if (generation === loadGeneration.current) {
        const message = error instanceof Error ? error.message : 'Failed to load employee';
        setLoadError(message);
        notify.error(message);
      }
    } finally {
      if (generation === loadGeneration.current) setLoading(false);
    }
  }

  async function loadTeams() {
    try {
      const rows = await api.get<TeamRead[]>(`/api/enterprise/teams?tenant_id=${TENANT_ID}`);
      setTeams(rows);
      setTeamsLoadFailed(false);
    } catch (error) {
      setTeamsLoadFailed(true);
      notify.error(error instanceof Error ? error.message : 'Failed to load teams');
    }
  }

  useEffect(() => {
    void load();
    return () => { loadGeneration.current += 1; };
  }, [scope]);

  useEffect(() => {
    void loadTeams();
  }, []);

  // Keep these tabs aligned with the rest of the app:
  // - All employees: employees the current user can access and chat with
  // - My employees: employees the current user can manage/edit
  // - Team conversations: teams the backend has authorized for the current tenant
  // - Employee gallery: the authoritative public directory, including my public employees
  // Directory membership is decided by the shared server contract, not inferred
  // from owner/public flags in a partial list. Public owners remain in the gallery.
  const availableAgents = agents;
  const scopedEmployees = loading ? [] : agents;

  const filteredEmployees = scopedEmployees.filter((item) => {
    const profile = employeeProfile(item);
    const keyword = searchTerm.trim().toLowerCase();
    if (!keyword) return true;
    return [
      employeeDisplayName(item),
      employeeDisplayNameWithCreator(item),
      profile.roleName,
      item.description || '',
      profile.workStyles.join(' '),
      profile.expertiseTags.join(' '),
    ].some((value) => value.toLowerCase().includes(keyword));
  });

  const filteredTeams = teams.filter((team) => {
    const keyword = searchTerm.trim().toLowerCase();
    if (!keyword) return true;
    return [
      team.name,
      team.description || '',
      teamLeader(team)?.agent_name || '',
    ].some((value) => value.toLowerCase().includes(keyword));
  });

  async function startEmployeeChat(row: AgentProfileRead) {
    if (startingAgentId) return;
    setStartingAgentId(row.id);
    try {
      if (onStartChat) {
        await onStartChat(row);
        return;
      }
      navigate(`/workspace/chat/draft/${row.id}`);
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Could not start the conversation.');
    } finally {
      setStartingAgentId(null);
    }
  }

  async function startTeamChat(team: TeamRead) {
    if (startingTeamId) return;
    setStartingTeamId(team.id);
    try {
      const result = await api.post<{ session_id: string }>(
        `/api/enterprise/teams/${team.id}/tl/session`,
        { tenant_id: TENANT_ID },
      );
      if (!result.session_id) throw new Error('Could not open the team chat.');
      navigate(`/workspace/chat/${result.session_id}`);
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Failed to start the team chat');
    } finally {
      setStartingTeamId(null);
    }
  }

  async function updateStatus(row: AgentProfileRead, status: 'active' | 'archived') {
    try {
      await api.put<AgentProfileRead>(`/api/enterprise/agents/${row.id}`, {
        tenant_id: TENANT_ID,
        status,
      });
      notify.success(status === 'active' ? 'Employee is online' : 'Employee is offline');
      await load();
      window.dispatchEvent(new Event('ultrarag-enterprise-agent-scope-refresh'));
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Failed to update employee status');
    }
  }

  async function updateGalleryState(row: AgentProfileRead, published: boolean) {
    try {
      const detail = row.metadata?.directory_summary
        ? await api.get<AgentProfileRead>(`/api/enterprise/agents/${encodeURIComponent(row.id)}?tenant_id=${encodeURIComponent(row.tenant_id)}`)
        : row;
      const metadata: Record<string, unknown> = {
        ...(detail.metadata || {}),
        published_to_gallery: published,
        gallery_published_at: published ? new Date().toISOString() : undefined,
        gallery_published_by: published ? currentUser?.username : undefined,
      };
      if (published) {
        delete metadata.gallery_unpublished_at;
        delete metadata.gallery_unpublished_by;
      }
      await api.put<AgentProfileRead>(`/api/enterprise/agents/${row.id}`, {
        tenant_id: TENANT_ID,
        metadata,
      });
      notify.success(published ? 'Published to Marketplace' : 'Unpublished from Marketplace');
      await load();
      window.dispatchEvent(new Event('ultrarag-enterprise-agent-scope-refresh'));
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Failed to update marketplace status');
    }
  }

  async function confirmDelete() {
    const row = deleteTarget;
    if (!row) return;
    setDeleting(true);
    try {
      await api.delete(`/api/enterprise/agents/${row.id}?tenant_id=${TENANT_ID}`);
      if (window.localStorage.getItem(ENTERPRISE_AGENT_STORAGE_KEY) === row.id) {
        const nextAgent = availableAgents.find((item) => item.id !== row.id && item.status === 'active')
          || availableAgents.find((item) => item.id !== row.id);
        if (nextAgent) {
          window.localStorage.setItem(ENTERPRISE_AGENT_STORAGE_KEY, nextAgent.id);
          window.dispatchEvent(new CustomEvent('ultrarag-enterprise-agent-scope-change', { detail: { agentId: nextAgent.id } }));
        } else {
          window.localStorage.removeItem(ENTERPRISE_AGENT_STORAGE_KEY);
          window.dispatchEvent(new CustomEvent('ultrarag-enterprise-agent-scope-change', { detail: { agentId: '' } }));
        }
      }
      notify.success('Employee deleted');
      setDeleteTarget(null);
      await load();
      window.dispatchEvent(new Event('ultrarag-enterprise-agent-scope-refresh'));
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Failed to delete employee');
    } finally {
      setDeleting(false);
    }
  }

  function updateAgentInList(row: AgentProfileRead) {
    setAgents((current) => current.map((item) => (item.id === row.id ? row : item)));
    void load();
  }

  const galleryTabs: UnderlineTabItem<GalleryScope>[] = [
    { value: 'all', label: 'All Employees' },
    { value: 'mine', label: 'My Employees' },
    { value: 'teams', label: 'Team Chat' },
    { value: 'gallery', label: 'Employee Gallery' },
    { value: 'shared', label: 'Shared with me' },
  ];

  function changeScope(nextScope: GalleryScope) {
    setScope(nextScope);
    if (nextScope === 'teams' && teamsLoadFailed) {
      void loadTeams();
    }
  }

  const hasSearchTerm = Boolean(searchTerm.trim());
  const emptyText = hasSearchTerm ? 'No matching digital employees' : 'No digital employees';
  const emptyDescription = hasSearchTerm
    ? 'Try another keyword or switch the employee category.'
    : 'No employees are available in this category.';
  const teamsEmptyText = hasSearchTerm ? 'No matching teams' : 'No teams yet';
  const teamsEmptyDescription = hasSearchTerm
    ? 'Try another keyword'
    : 'Create a team and assign its project lead in Admin first';

  return (
    <div className="min-h-full box-border px-[48px] pt-[32px] pb-[43px] max-[900px]:px-[16px]" aria-busy={loading}>
      <AppHeader
        onLogout={onLogout}
        userName={currentUser?.username}
        left={(
          <div className="flex h-[50px] w-full items-center gap-[6px] rounded-[20px] bg-white px-[20px] text-[#757F9C] shadow-[0_0_6px_rgba(0,0,0,0.05)]">
            <IconSearch className="size-[20px] shrink-0" />
            <input
              autoComplete="off"
              data-1p-ignore="true"
              data-lpignore="true"
              data-bwignore="true"
              value={searchTerm}
              onChange={(event) => setSearchTerm(event.target.value)}
              placeholder="Search"
              aria-label="Search Digital Employee"
              className="min-w-0 flex-1 border-0 bg-transparent text-[14px] text-[#18181A] outline-none placeholder:text-[#757F9C]"
            />
          </div>
        )}
      />

      <UnderlineTabs
        className="mt-[36px] mb-[16px] max-[560px]:w-full"
        aria-label="Digital Employee Category"
        value={scope}
        onChange={changeScope}
        items={galleryTabs}
        tabClassName="max-[560px]:px-[10px] max-[560px]:text-[12px] max-[560px]:leading-[16px]"
      />

      {scope === 'teams' ? (
        <section aria-label="Teams">
          <div className="grid grid-cols-1 content-start gap-[32px] sm:grid-cols-2 lg:grid-cols-3 2xl:grid-cols-4 max-[900px]:gap-[18px]">
            {filteredTeams.map((team) => (
              <TeamCard
                key={team.id}
                team={team}
                agents={agents}
                busy={startingTeamId === team.id}
                onOpen={() => void startTeamChat(team)}
              />
            ))}
            {!filteredTeams.length && (
              <EmployeeGalleryEmptyState title={teamsEmptyText} description={teamsEmptyDescription} />
            )}
          </div>
        </section>
      ) : (
        <div className="grid auto-rows-[minmax(262px,auto)] grid-cols-1 content-start gap-[32px] sm:grid-cols-2 lg:grid-cols-3 2xl:grid-cols-4 max-[900px]:gap-[18px]">
          {filteredEmployees.map((employee) => (
            <EmployeeCard
              key={employee.id}
              employee={employee}
              busy={startingAgentId === employee.id}
              canManage={canManageEmployeeAgent(employee, currentUser)}
              showMenu={false}
              onOpen={() => void startEmployeeChat(employee)}
              onStatus={(status) => void updateStatus(employee, status)}
              onGallery={(published) => void updateGalleryState(employee, published)}
              onDelete={() => setDeleteTarget(employee)}
              onAvatar={() => setAvatarAgent(employee)}
              onEdit={() => setProfileAgent(employee)}
              onChat={() => void startEmployeeChat(employee)}
            />
          ))}
          {!filteredEmployees.length && (
            <EmployeeGalleryEmptyState title={loadError ? 'Employee directory is temporarily unavailable' : emptyText} description={loadError || emptyDescription} />
          )}
        </div>
      )}

      <EmployeeAvatarEditor
        agent={avatarAgent}
        open={Boolean(avatarAgent)}
        onClose={() => setAvatarAgent(null)}
        onSaved={updateAgentInList}
      />
      <EmployeeProfileEditor
        agent={profileAgent}
        open={Boolean(profileAgent)}
        currentUser={currentUser}
        onClose={() => setProfileAgent(null)}
        onSaved={updateAgentInList}
      />
      <ConfirmDialog
        open={Boolean(deleteTarget)}
        onOpenChange={(open) => {
          if (!open) setDeleteTarget(null);
        }}
        loading={deleting}
        title={`Delete employee “${deleteTarget ? employeeDisplayName(deleteTarget) : ''}”?`}
        description="Deleting this employee also removes all of its configuration. This action cannot be undone."
        onConfirm={() => void confirmDelete()}
      />
    </div>
  );
}

function EmployeeGalleryEmptyState({
  title,
  description,
}: {
  title: string;
  description: string;
}) {
  return (
    <div className="flex h-[262px] w-full items-center justify-center rounded-[20px] border border-dashed border-[#e4e9f2] bg-[#fbfcfe] px-[24px] text-center">
      <div className="flex max-w-[210px] flex-col items-center">
        <span className="grid size-[34px] place-items-center rounded-[12px] bg-white text-[#98a2b3] shadow-[0_1px_8px_rgba(70,76,94,0.06)] ring-1 ring-[#edf1f6]">
          <IconSearch className="size-[16px] shrink-0" />
        </span>
        <p className="mt-[12px] text-[14px] font-medium leading-[20px] text-[#7f879a]">
          {title}
        </p>
        <p className="mt-[4px] text-[11px] leading-[17px] text-[#a7adbb]">
          {description}
        </p>
      </div>
    </div>
  );
}
