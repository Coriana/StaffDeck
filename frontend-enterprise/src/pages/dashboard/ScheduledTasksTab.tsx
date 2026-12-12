import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { notify } from '@/components/ui/app-toast';

import { ConfirmDialog } from '@/components/ConfirmDialog';
import { DataTable, type DataTableColumn } from '@/components/DataTable';
import { Paginator } from '@/components/Paginator';
import { StatCard } from '@/components/StatCard';
import { Button as UIButton } from '@/components/ui/button';
import { Dialog, DialogContent, DialogTitle } from '@/components/ui';
import { MOBILE_CARD_CLASS } from '@/lib/enterprise-ui';

import { api, TENANT_ID } from '../../api/client';
import IconAdd from '../../assets/icons/add.svg?react';
import IconAlignJustify from '../../assets/icons/align-justify.svg?react';
import IconAlarm from '../../assets/icons/profile-alarm.svg?react';
import IconSearch from '../../assets/icons/search.svg?react';
import { useClientPagination } from '../../hooks/useClientPagination';
import type { AgentProfileRead, ScheduledTaskRead, ScheduledTaskRunRead } from '../../types';
import { StatusBadge, TaskRunResultBadge, TaskStatusBadge } from '../scheduled-tasks/StatusBadge';
import { TaskActionsMenu } from '../scheduled-tasks/TaskActionsMenu';
import { TaskSection } from '../scheduled-tasks/TaskSection';
import {
  RUN_FILTER_TABS,
  TASK_FILTER_TABS,
  TASK_PAGE_SIZE,
  formatSchedule,
  formatTime,
  matchesRunFilter,
  matchesTaskFilter,
  type RunListFilter,
  type TaskListFilter,
} from '../scheduled-tasks/shared';
import { isTeamScope, readEmployeeScope } from '../../lib/agent-scope-storage';

export {
  ScheduledTaskEditPage,
  ScheduledTaskNewPage,
  type ScheduledTaskPageProps,
} from '../scheduled-tasks/ScheduledTaskEditorPage';

const MOBILE_CARD_HEAD_CLASS = 'flex min-w-0 items-start justify-between gap-[10px]';
const MOBILE_META_CLASS =
  'mt-[12px] grid grid-cols-2 gap-[8px] max-[520px]:grid-cols-1 [&>span]:min-w-0 [&>span]:rounded-[10px] [&>span]:border [&>span]:border-[#eef0f4] [&>span]:bg-[#fafbfc] [&>span]:px-[10px] [&>span]:py-[9px] [&>span]:text-[12px] [&>span]:leading-[1.45] [&>span]:text-[#18181a] [&>span]:[overflow-wrap:anywhere] [&_b]:mb-[3px] [&_b]:block [&_b]:text-[11px] [&_b]:font-semibold [&_b]:text-[#858b9c]';
const MOBILE_TITLE_CLASS =
  'min-w-0 wrap-break-word text-[14px] font-semibold text-[#18181a]';
const MOBILE_SUMMARY_CLASS = 'mt-[8px] line-clamp-2 text-[12px] leading-[1.55] text-[#858b9c]';

export default function ScheduledTasksTab() {
  const [rows, setRows] = useState<ScheduledTaskRead[]>([]);
  const [agents, setAgents] = useState<AgentProfileRead[]>([]);
  const [agentId, setAgentId] = useState(readEmployeeScope);
  const [loading, setLoading] = useState(false);
  const [runsOpen, setRunsOpen] = useState(false);
  const [runRows, setRunRows] = useState<ScheduledTaskRunRead[]>([]);
  const [allRunRows, setAllRunRows] = useState<ScheduledTaskRunRead[]>([]);
  const [taskFilter, setTaskFilter] = useState<TaskListFilter>('all');
  const [runFilter, setRunFilter] = useState<RunListFilter>('all');
  const [runLoading, setRunLoading] = useState(false);
  const [deleteTarget, setDeleteTarget] = useState<ScheduledTaskRead | null>(null);
  const [deleting, setDeleting] = useState(false);
  const navigate = useNavigate();

  const selectedAgent = agents.find((item) => item.id === agentId) || null;
  const createDisabled = !agentId || Boolean(selectedAgent?.is_overall);

  useEffect(() => {
    const onScopeChange = (event: Event) => {
      const next = (event as CustomEvent<{ agentId?: string }>).detail?.agentId || '';
      setAgentId(next && !isTeamScope(next) ? next : readEmployeeScope());
    };
    window.addEventListener('ultrarag-enterprise-agent-scope-change', onScopeChange);
    return () => window.removeEventListener('ultrarag-enterprise-agent-scope-change', onScopeChange);
  }, []);

  useEffect(() => {
    void loadAgents();
  }, []);

  useEffect(() => {
    if (agentId) void load();
  }, [agentId]);

  async function loadAgents() {
    try {
      const result = await api.get<AgentProfileRead[]>(`/api/enterprise/agents?tenant_id=${TENANT_ID}`);
      setAgents(result);
    } catch {
      setAgents([]);
    }
  }

  async function load() {
    setLoading(true);
    try {
      const [result, runResult] = await Promise.all([
        api.get<ScheduledTaskRead[]>(
          `/api/enterprise/scheduled-tasks?tenant_id=${TENANT_ID}&agent_id=${encodeURIComponent(agentId)}`,
        ),
        api.get<ScheduledTaskRunRead[]>(
          `/api/enterprise/scheduled-tasks/runs?tenant_id=${TENANT_ID}&agent_id=${encodeURIComponent(agentId)}&limit=200`,
        ),
      ]);
      setRows(result);
      setAllRunRows(runResult);
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Failed to load scheduled tasks');
    } finally {
      setLoading(false);
    }
  }

  async function toggleStatus(row: ScheduledTaskRead) {
    if (row.status === 'archived') {
      notify.warning('Deleted scheduled tasks cannot be re-enabled');
      return;
    }
    if (row.status === 'completed') {
      notify.warning('Completed scheduled tasks can be edited and re-enabled.');
      return;
    }
    const nextStatus = row.status === 'active' ? 'paused' : 'active';
    try {
      await api.put<ScheduledTaskRead>(`/api/enterprise/scheduled-tasks/${row.id}`, {
        tenant_id: TENANT_ID,
        status: nextStatus,
      });
      notify.success(nextStatus === 'active' ? 'Scheduled task resumed.' : 'Scheduled task paused.');
      await load();
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Failed to update scheduled tasks');
    }
  }

  async function runNow(row: ScheduledTaskRead) {
    if (row.status === 'archived') {
      notify.warning('Deleted scheduled tasks cannot run');
      return;
    }
    try {
      const run = await api.post<ScheduledTaskRunRead>(
        `/api/enterprise/scheduled-tasks/${row.id}/run-now?tenant_id=${TENANT_ID}`,
      );
      notify.success(run.session_id ? 'Started the task in a separate conversation.' : 'Started the task in the background.');
      await load();
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Could not start the task.');
    }
  }

  function remove(row: ScheduledTaskRead) {
    setDeleteTarget(row);
  }

  async function confirmDelete() {
    if (!deleteTarget) return;
    setDeleting(true);
    try {
      await api.delete(`/api/enterprise/scheduled-tasks/${deleteTarget.id}?tenant_id=${TENANT_ID}`);
      notify.success('Deleted');
      setDeleteTarget(null);
      await load();
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Failed to delete scheduled tasks');
    } finally {
      setDeleting(false);
    }
  }

  async function openRuns(row: ScheduledTaskRead) {
    setRunsOpen(true);
    setRunLoading(true);
    try {
      const result = await api.get<ScheduledTaskRunRead[]>(
        `/api/enterprise/scheduled-tasks/${row.id}/runs?tenant_id=${TENANT_ID}`,
      );
      setRunRows(result);
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Could not load run history.');
    } finally {
      setRunLoading(false);
    }
  }

  function openChatSession(sessionId?: string) {
    if (!sessionId) return;
    window.open(`/workspace/chat/${sessionId}`, '_blank', 'noopener,noreferrer');
  }

  const activeRows = rows.filter((item) => item.status === 'active');
  const taskRows = rows.filter((item) => item.status !== 'archived');
  const completedCount = taskRows.filter((item) => item.status === 'completed').length;
  const visibleRows = taskRows.filter((item) => matchesTaskFilter(item, taskFilter));
  const visibleRunRows = allRunRows.filter((item) => matchesRunFilter(item, runFilter));

  const taskPagination = useClientPagination(visibleRows, TASK_PAGE_SIZE, taskFilter);
  const runPagination = useClientPagination(visibleRunRows, TASK_PAGE_SIZE, runFilter);
  const runsModalPagination = useClientPagination(runRows, TASK_PAGE_SIZE, runRows);

  const renderTaskActions = (row: ScheduledTaskRead) => (
    <TaskActionsMenu
      task={row}
      onViewRuns={openRuns}
      onEdit={(task) => navigate(`/enterprise/scheduled-tasks/${task.id}/edit`)}
      onRunNow={runNow}
      onToggleStatus={toggleStatus}
      onDelete={remove}
    />
  );

  const taskColumns: DataTableColumn<ScheduledTaskRead>[] = [
    {
      key: 'title',
      title: 'Task',
      className: 'whitespace-normal',
      render: (row) => (
        <div className="flex min-w-0 flex-col gap-[4px]">
          <span className="font-medium leading-[18px] text-[#18181a]">{row.title}</span>
          <span className="truncate">{row.prompt}</span>
        </div>
      ),
    },
    {
      key: 'schedule',
      title: 'Schedule',
      width: 200,
      className: 'whitespace-normal [overflow-wrap:anywhere]',
      render: (row) => formatSchedule(row),
    },
    { key: 'status', title: 'Status', width: 120, render: (row) => <TaskStatusBadge status={row.status} /> },
    { key: 'next', title: 'Next Run', width: 160, render: (row) => formatTime(row.next_run_at) },
    { key: 'runCount', title: 'Runs', width: 120, render: (row) => row.run_count || 0 },
    {
      key: 'lastResult',
      title: 'Latest Result',
      width: 120,
      render: (row) =>
        row.last_status ? (
          <TaskRunResultBadge status={row.last_status} />
        ) : (
          <span>None</span>
        ),
    },
    { key: 'actions', title: 'Actions', width: 100, render: renderTaskActions },
  ];

  const runColumns: DataTableColumn<ScheduledTaskRunRead>[] = [
    {
      key: 'task',
      title: 'Task',
      width: 240,
      className: 'whitespace-normal',
      render: (row) => (
        <div className="flex min-w-0 flex-col gap-[2px]">
          <span className="truncate">{row.task_title || row.scheduled_task_id}</span>
          {row.task_status === 'archived' && <ArchivedTag />}
        </div>
      ),
    },
    { key: 'status', title: 'Status', width: 120, render: (row) => <TaskRunResultBadge status={row.status} /> },
    {
      key: 'scheduled',
      title: 'Scheduled Time',
      width: 160,
      render: (row) => formatTime(row.scheduled_for),
    },
    {
      key: 'finished',
      title: 'Completed At',
      width: 160,
      render: (row) => formatTime(row.finished_at),
    },
    {
      key: 'result',
      title: 'Result',
      className: 'whitespace-normal',
      render: (row) => (
        <span className="wrap-break-word">{row.result_summary || row.error || 'None'}</span>
      ),
    },
    {
      key: 'actions',
      title: 'Actions',
      width: 100,
      render: (row) => (
        <UIButton
          variant="link"
          disabled={!row.session_id}
          onClick={() => openChatSession(row.session_id)}
          className="h-auto p-0 text-[12px] font-normal text-[#1a71ff] hover:text-[#4a8dff] hover:no-underline disabled:text-[#c0c6d4]"
        >
          View Conversation
        </UIButton>
      ),
    },
  ];

  const runModalColumns: DataTableColumn<ScheduledTaskRunRead>[] = [
    {
      key: 'scheduled',
      title: 'Scheduled Time',
      width: 170,
      render: (row) => formatTime(row.scheduled_for),
    },
    { key: 'status', title: 'Status', width: 100, render: (row) => <TaskRunResultBadge status={row.status} /> },
    {
      key: 'session',
      title: 'Conversation',
      width: 200,
      className: 'whitespace-normal',
      render: (row) =>
        row.session_id ? (
          <button
            type="button"
            onClick={() => openChatSession(row.session_id)}
            className="max-w-full truncate text-left text-[#1a71ff] transition-colors hover:text-[#4a8dff]"
          >
            {row.session_id}
          </button>
        ) : (
          'Not Generated'
        ),
    },
    {
      key: 'result',
      title: 'Result',
      className: 'whitespace-normal',
      render: (row) => (
        <span className="wrap-break-word">{row.result_summary || row.error || 'None'}</span>
      ),
    },
  ];

  const renderTaskMobileCard = (row: ScheduledTaskRead) => (
    <article className={MOBILE_CARD_CLASS} key={row.id}>
      <div className={MOBILE_CARD_HEAD_CLASS}>
        <strong className={MOBILE_TITLE_CLASS}>{row.title}</strong>
        <TaskStatusBadge status={row.status} />
      </div>
      <p className={MOBILE_SUMMARY_CLASS}>{row.prompt}</p>
      <div className={MOBILE_META_CLASS}>
        <span>
          <b>Schedule</b>
          {formatSchedule(row)}
        </span>
        <span>
          <b>Next run</b>
          {formatTime(row.next_run_at)}
        </span>
        <span>
          <b>Runs</b>
          {row.run_count || 0}
        </span>
        <span>
          <b>Latest result</b>
          {row.last_status ? <TaskRunResultBadge status={row.last_status} /> : 'None'}
        </span>
      </div>
      <div className="mt-[12px] flex justify-end">{renderTaskActions(row)}</div>
    </article>
  );

  const renderRunMobileCard = (row: ScheduledTaskRunRead) => (
    <article className={MOBILE_CARD_CLASS} key={row.id}>
      <div className={MOBILE_CARD_HEAD_CLASS}>
        <strong className={MOBILE_TITLE_CLASS}>{row.task_title || row.scheduled_task_id}</strong>
        <TaskRunResultBadge status={row.status} />
      </div>
      {row.task_status === 'archived' && (
        <div className="mt-[10px]">
          <ArchivedTag />
        </div>
      )}
      <div className={MOBILE_META_CLASS}>
        <span>
          <b>Scheduled Time</b>
          {formatTime(row.scheduled_for)}
        </span>
        <span>
          <b>Completed At</b>
          {formatTime(row.finished_at)}
        </span>
      </div>
      <p className={MOBILE_SUMMARY_CLASS}>{row.result_summary || row.error || 'No results'}</p>
      <div className="mt-[12px] flex justify-end">
        <UIButton
          variant="link"
          disabled={!row.session_id}
          onClick={() => openChatSession(row.session_id)}
          className="h-auto gap-1 p-0 text-[12px] font-normal text-[#1a71ff] hover:text-[#4a8dff] hover:no-underline disabled:text-[#c0c6d4]"
        >
          <IconSearch className="size-3.5" />
          View Conversation
        </UIButton>
      </div>
    </article>
  );

  const actionButtons = (
    <div className="flex justify-end gap-[16px]">
      <UIButton
        data-guide-target="scheduled-task-create"
        onClick={() => navigate('/enterprise/scheduled-tasks/new')}
        disabled={createDisabled}
        className="h-8 w-[100px] gap-1 rounded-[10px] bg-[#18181a] px-5 text-[12px] font-normal text-white hover:bg-[#303030]"
      >
        <IconAdd className="size-3.5" />
        Add Task
      </UIButton>
    </div>
  );

  const scheduledBody = selectedAgent?.is_overall ? (
    <div className="flex min-h-[200px] items-center justify-center rounded-[14px] bg-[#f6f6f6] text-[13px] text-[#858b9c]">
      Select a digital employee before setting up scheduled tasks.
    </div>
  ) : (
    <>
      <div className="flex flex-wrap items-stretch gap-[20px]" aria-label="Scheduled Task Statistics">
        <StatCard label="Active" value={activeRows.length} className="basis-[220px]" />
        <StatCard label="Completed" value={completedCount} className="basis-[220px]" />
        <StatCard label="Recent Runs" value={allRunRows.length} className="basis-[220px]" />
      </div>

      <div className="flex flex-col gap-[24px]">
        <TaskSection
          icon={<IconAlarm className="size-[14px] shrink-0" />}
          title="Task List"
          filterTabs={TASK_FILTER_TABS}
          filter={taskFilter}
          onFilterChange={setTaskFilter}
          rows={visibleRows}
          pagedRows={taskPagination.pagedItems}
          columns={taskColumns}
          rowKey={(row) => row.id}
          loading={loading}
          emptyText="No scheduled tasks"
          page={taskPagination.page}
          pageCount={taskPagination.pageCount}
          onPageChange={taskPagination.setPage}
          renderMobileCard={renderTaskMobileCard}
        />

        <TaskSection
          icon={<IconAlignJustify className="size-[14px] shrink-0" />}
          title="Run History"
          filterTabs={RUN_FILTER_TABS}
          filter={runFilter}
          onFilterChange={setRunFilter}
          rows={visibleRunRows}
          pagedRows={runPagination.pagedItems}
          columns={runColumns}
          rowKey={(row) => row.id}
          loading={loading}
          emptyText="No runs yet"
          tableSize="compact"
          striped
          bordered
          page={runPagination.page}
          pageCount={runPagination.pageCount}
          onPageChange={runPagination.setPage}
          renderMobileCard={renderRunMobileCard}
        />
      </div>
    </>
  );

  return (
    <>
      <section
        aria-busy={loading}
        className="relative mt-[-2px] flex w-full min-w-0 max-w-full flex-col gap-[24px] overflow-hidden rounded-[18px] bg-white p-[14px] shadow-[0_20px_42px_rgba(21,26,38,0.045)] *:min-w-0 min-[521px]:p-[18px]"
      >
        {actionButtons}
        {scheduledBody}
      </section>

      <Dialog open={runsOpen} onOpenChange={setRunsOpen}>
        <DialogContent
          aria-describedby={undefined}
          className="flex max-h-[calc(100dvh-4rem)] w-[calc(100%-2rem)] flex-col gap-[16px] overflow-hidden rounded-[14px] px-[20px] py-[16px] sm:max-w-[920px]"
        >
          <div className="flex items-center gap-[6px] px-[12px] text-[#757f9c]">
            <IconAlignJustify className="size-[14px] shrink-0" />
            <DialogTitle className="text-[14px] font-normal leading-none text-[#757f9c]">
              Run History
            </DialogTitle>
          </div>
          <div className="min-h-0 flex-1 overflow-y-auto">
            <DataTable
              aria-label="Run History"
              columns={runModalColumns}
              data={runsModalPagination.pagedItems}
              rowKey={(row) => row.id}
              loading={runLoading}
              emptyText="No runs yet"
              size="compact"
              striped
              bordered
            />
          </div>
          {runRows.length > 0 && (
            <Paginator
              aria-label="Run history pagination"
              className="mt-0"
              page={runsModalPagination.page}
              pageCount={runsModalPagination.pageCount}
              onChange={runsModalPagination.setPage}
            />
          )}
        </DialogContent>
      </Dialog>

      <ConfirmDialog
        open={Boolean(deleteTarget)}
        onOpenChange={(open) => {
          if (!open) setDeleteTarget(null);
        }}
        loading={deleting}
        title={`Delete scheduled task “${deleteTarget?.title ?? ''}”?`}
        description="This stops future runs. Previous runs will still appear in the history."
        onConfirm={() => void confirmDelete()}
      />
    </>
  );
}

function ArchivedTag() {
  return (
    <StatusBadge tone="gray">Task Deleted</StatusBadge>
  );
}
