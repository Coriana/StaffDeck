// @vitest-environment jsdom

import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';

import type { AgentProfileRead, TeamBlackboardEntryRead, TeamEventRead, TeamRead, TeamTaskBidRead, TeamTaskRead } from '@/types';

import TeamDetailPage from './TeamDetailPage';

const team: TeamRead = {
  id: 'team-1',
  tenant_id: 'tenant_demo',
  name: 'Growth Team',
  description: 'Owns growth experiments',
  owner_user_id: 'user-1',
  config: {},
  status: 'active',
  members: [
    {
      id: 'member-1',
      team_id: 'team-1',
      agent_id: 'agent-1',
      role: 'leader',
      agent_name: 'Xiaoai',
      created_at: '2026-08-01T00:00:00Z',
    },
    {
      id: 'member-2',
      team_id: 'team-1',
      agent_id: 'agent-2',
      role: 'member',
      agent_name: 'Xiaobei',
      created_at: '2026-08-01T00:00:00Z',
    },
  ],
  created_at: '2026-08-01T00:00:00Z',
  updated_at: '2026-08-01T00:00:00Z',
};

const crowdedTeam: TeamRead = {
  ...team,
  members: [
    team.members[0],
    ...Array.from({ length: 9 }, (_, index) => ({
      id: `member-crowded-${index + 1}`,
      team_id: 'team-1',
      agent_id: `agent-crowded-${index + 1}`,
      role: 'member' as const,
      agent_name: index === 0 ? 'Product Manager' : `Member${index + 2}`,
      created_at: '2026-08-01T00:00:00Z',
    })),
  ],
};

function makeTask(overrides: Partial<TeamTaskRead>): TeamTaskRead {
  return {
    id: 'task-1',
    team_id: 'team-1',
    tenant_id: 'tenant_demo',
    parent_task_id: null,
    title: 'Write weekly report',
    description: 'Summarize this week\'s data',
    priority: 'high',
    status: 'review',
    created_by_user_id: null,
    created_by_tl: true,
    assignee_agent_id: 'agent-2',
    session_id: null,
    report: { summary: 'Weekly report done' },
    review: {},
    created_at: '2026-08-01T00:00:00Z',
    updated_at: '2026-08-01T00:00:00Z',
    ...overrides,
  };
}

const tasks: TeamTaskRead[] = [
  makeTask({ id: 'task-1', title: 'Write weekly report', status: 'review' }),
  makeTask({ id: 'task-2', title: 'Organize leads', status: 'pending', priority: 'low', assignee_agent_id: null }),
  makeTask({ id: 'task-3', title: 'Campaign analysis', status: 'in_progress', priority: 'medium' }),
  makeTask({ id: 'task-4', title: 'Bidding Proposal', status: 'bidding', assignee_agent_id: null }),
  makeTask({ id: 'task-5', title: 'Bid Awarded', status: 'pending', assignee_agent_id: 'agent-1' }),
];

function makeBid(overrides: Partial<TeamTaskBidRead>): TeamTaskBidRead {
  return {
    id: 'bid-1',
    task_id: 'task-4',
    agent_id: 'agent-1',
    agent_name: 'Xiaoai',
    round: 1,
    kind: 'statement',
    content: 'I am good at data analysis',
    score: null,
    score_rationale: null,
    created_at: '2026-08-02T00:00:00Z',
    ...overrides,
  };
}

const awardedBids: TeamTaskBidRead[] = [
  makeBid({ id: 'bid-1', round: 1, kind: 'statement', content: 'I am good at data analysis', score: 8, score_rationale: 'Concrete proposal' }),
  makeBid({ id: 'bid-2', agent_id: 'agent-2', agent_name: 'Xiaobei', round: 1, kind: 'statement', content: 'I can deliver quickly', score: 6, score_rationale: null }),
  makeBid({ id: 'bid-3', round: 2, kind: 'rebuttal', content: 'The opponent lacks practical cases', score: 7, score_rationale: null }),
];

const agents: AgentProfileRead[] = [
  {
    id: 'agent-3',
    tenant_id: 'tenant_demo',
    name: 'Xiaobing',
    is_overall: false,
    status: 'active',
    metadata: {},
    resources: [],
    created_at: '2026-08-01T00:00:00Z',
    updated_at: '2026-08-01T00:00:00Z',
  },
];

const teamLog = {
  schema_version: 'staffdeck.team-log.v1',
  exported_at: '2026-08-03T00:00:00Z',
  team: { id: 'team-1', name: 'Growth Team' },
  summary: {
    task_count: 3,
    wake_event_count: 2,
    blackboard_entry_count: 1,
    session_count: 1,
  },
  tasks: [],
  wake_events: [],
  blackboard_entries: [],
  sessions: [
    {
      session: { id: 'session-log-1', title: 'Member research', agent_id: 'agent-2', status: 'completed' },
      messages: [
        { id: 'message-log-1', role: 'user', content: 'Research user feedback' },
        { id: 'message-log-2', role: 'assistant', content: 'Completed feedback research' },
      ],
      traces: [],
      events: [{ id: 'event-log-1', event_type: 'model_exchange_completed' }],
      tool_invocations: [{ id: 'tool-log-1', tool_name: 'knowledge_search', status: 'completed' }],
    },
  ],
};

function jsonResponse(body: unknown): Response {
  return {
    ok: true,
    status: 200,
    statusText: 'OK',
    text: async () => JSON.stringify(body ?? {}),
    blob: async () => new Blob([JSON.stringify(body ?? {})], { type: 'application/json' }),
  } as Response;
}

function makeEntry(overrides: Partial<TeamBlackboardEntryRead>): TeamBlackboardEntryRead {
  return {
    id: 'entry-1',
    team_id: 'team-1',
    tenant_id: 'tenant_demo',
    content: 'entry content',
    tags: [],
    source_type: 'human',
    source_agent_id: null,
    source_task_id: null,
    citation: {},
    status: 'active',
    pinned: false,
    created_at: '2026-08-01T00:00:00Z',
    updated_at: '2026-08-02T00:00:00Z',
    ...overrides,
  };
}

function stubDetailFetch(overrides?: {
  entries?: TeamBlackboardEntryRead[];
  events?: TeamEventRead[];
  teamOverride?: TeamRead;
  taskList?: TeamTaskRead[];
  onTlSession?: () => { session_id: string };
  taskDetails?: Record<string, TeamTaskRead>;
  publicationTargets?: { targets: { id: string; name: string }[]; can_use_default: boolean; default_id?: string };
}) {
  let boardRows = [...(overrides?.entries ?? [])];
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url.includes('/knowledge-targets')) return jsonResponse(overrides?.publicationTargets ?? {
      targets: [{ id: 'kb-1', name: 'Test Knowledge Base' }], can_use_default: true,
    });
    if (url.includes('/blackboard')) {
      const method = (init?.method || 'GET').toUpperCase();
      if (url.includes('/archive')) {
        const entryId = url.split('/blackboard/')[1]?.split('/')[0];
        boardRows = boardRows.filter((row) => row.id !== entryId);
        return jsonResponse({});
      }
      if (url.includes('/promote')) {
        const entryId = url.split('/blackboard/')[1]?.split('/')[0];
        boardRows = boardRows.map((row) =>
          row.id === entryId ? { ...row, citation: { ...row.citation, knowledge_base_id: 'kb-1' } } : row,
        );
        return jsonResponse(boardRows.find((row) => row.id === entryId) ?? {});
      }
      if (method === 'POST') {
        const body = JSON.parse(String(init?.body)) as { content: string; tags?: string[] };
        const created = makeEntry({ id: 'entry-new', content: body.content, tags: body.tags ?? [] });
        boardRows = [...boardRows, created];
        return jsonResponse(created);
      }
      if (method === 'PUT') {
        const body = JSON.parse(String(init?.body)) as Record<string, unknown>;
        const entryId = url.split('/blackboard/')[1]?.split('?')[0];
        boardRows = boardRows.map((row) => (row.id === entryId ? { ...row, ...body } : row));
        return jsonResponse(boardRows.find((row) => row.id === entryId) ?? {});
      }
      return jsonResponse(boardRows);
    }
    if (url.includes('/tl/session')) {
      return jsonResponse(overrides?.onTlSession?.() ?? { session_id: 'session-1' });
    }
    if (url.includes('/export')) return jsonResponse(teamLog);
    if (url.includes('/award-override')) {
      return jsonResponse(makeTask({ status: 'pending', assignee_agent_id: 'agent-1' }));
    }
    if (url.includes('/override')) return jsonResponse(makeTask({ status: 'done' }));
    const detailMatch = url.match(/\/tasks\/([^/?]+)\?/);
    if (detailMatch && overrides?.taskDetails?.[detailMatch[1]]) {
      return jsonResponse(overrides.taskDetails[detailMatch[1]]);
    }
    if (url.includes('/tasks/task-1')) {
      return jsonResponse(
        makeTask({
          events: [
            {
              id: 'event-1',
              task_id: 'task-1',
              team_id: 'team-1',
              actor_type: 'tl',
              actor_id: 'agent-1',
              event_type: 'submitted',
              payload: {},
              created_at: '2026-08-02T00:00:00Z',
            },
          ],
        }),
      );
    }
    if (url.includes('/tasks')) {
      const method = (init?.method || 'GET').toUpperCase();
      if (method === 'POST') {
        const body = JSON.parse(String(init?.body)) as { title: string; assignee_agent_id?: string };
        return jsonResponse(
          makeTask({
            id: 'task-new',
            title: body.title,
            status: body.assignee_agent_id ? 'pending' : 'bidding',
            assignee_agent_id: body.assignee_agent_id ?? null,
          }),
        );
      }
      return jsonResponse(overrides?.taskList ?? tasks);
    }
    if (url.includes('/api/enterprise/agents')) return jsonResponse(agents);
    if (url.includes('/events')) return jsonResponse(overrides?.events ?? []);
    if (url.includes('/api/enterprise/teams/team-1')) {
      const method = (init?.method || 'GET').toUpperCase();
      const currentTeam = overrides?.teamOverride ?? team;
      if (method === 'PUT') {
        const body = JSON.parse(String(init?.body)) as { config?: Record<string, unknown> };
        return jsonResponse(body.config ? { ...currentTeam, config: body.config } : currentTeam);
      }
      return jsonResponse(currentTeam);
    }
    return jsonResponse({});
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function LocationEcho() {
  const location = useLocation();
  return <div data-testid="location">{`${location.pathname}${location.search}`}</div>;
}

function renderDetail(initialEntry = '/enterprise/teams/team-1') {
  return render(
    <>
      <MemoryRouter initialEntries={[initialEntry]}>
        <Routes>
          <Route path="/enterprise/teams/:teamId" element={<TeamDetailPage />} />
          <Route path="/enterprise/teams/:teamId/chat" element={<LocationEcho />} />
          <Route path="/workspace/chat/:sessionId" element={<LocationEcho />} />
        </Routes>
      </MemoryRouter>
    </>,
  );
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

beforeAll(() => {
  window.HTMLElement.prototype.scrollIntoView = vi.fn();
  window.HTMLElement.prototype.hasPointerCapture = vi.fn();
  window.HTMLElement.prototype.releasePointerCapture = vi.fn();
});

describe('TeamDetailPage', () => {
  it('opens the complete team execution log online and keeps JSON download available', async () => {
    const user = userEvent.setup();
    const fetchMock = stubDetailFetch();
    const createObjectURL = vi.fn(() => 'blob:team-log');
    const revokeObjectURL = vi.fn();
    const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => undefined);
    Object.defineProperty(URL, 'createObjectURL', { configurable: true, value: createObjectURL });
    Object.defineProperty(URL, 'revokeObjectURL', { configurable: true, value: revokeObjectURL });
    renderDetail();

    await user.click(await screen.findByRole('button', { name: 'View Complete Log' }));

    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText('Complete Team Log')).toBeTruthy();
    expect(within(dialog).getByText('Member research')).toBeTruthy();
    expect(within(dialog).getByText('Tasks')).toBeTruthy();
    await user.click(within(dialog).getByText('Member research'));
    expect(await within(dialog).findByText('Completed feedback research')).toBeTruthy();
    await user.click(within(dialog).getByRole('button', { name: 'Download JSON' }));

    await waitFor(() => {
      expect(fetchMock.mock.calls.some(([input]) =>
        String(input).includes('/api/enterprise/teams/team-1/export?tenant_id=tenant_demo'),
      )).toBe(true);
      expect(createObjectURL).toHaveBeenCalledTimes(1);
      expect(click).toHaveBeenCalledTimes(1);
      expect(revokeObjectURL).toHaveBeenCalledWith('blob:team-log');
    });
  });

  it('renders members and groups kanban tasks by status', async () => {
    stubDetailFetch();
    renderDetail();

    expect(await screen.findByText('Growth Team')).toBeTruthy();

    const members = screen.getByLabelText('Members');
    expect(within(members).getByText('Xiaoai')).toBeTruthy();
    expect(within(members).getByText('Project Lead')).toBeTruthy();
    expect(within(members).getByText('Xiaobei')).toBeTruthy();

    const board = screen.getByLabelText('Task Board');
    expect(await within(board).findByText('Write weekly report')).toBeTruthy();
    const reviewColumn = within(board).getByText('In Review').closest('div')?.parentElement as HTMLElement;
    expect(within(reviewColumn).getByText('Write weekly report')).toBeTruthy();
    const pendingColumn = within(board).getByText('To Claim').closest('div')?.parentElement as HTMLElement;
    expect(within(pendingColumn).getByText('Organize leads')).toBeTruthy();
    expect(within(pendingColumn).getByText('Unassigned')).toBeTruthy();
    const progressColumn = within(board).getByText('In Progress').closest('div')?.parentElement as HTMLElement;
    expect(within(progressColumn).getByText('Campaign analysis')).toBeTruthy();
  });

  it('starts an overflowed member list from the left and shows a horizontal scroll hint', async () => {
    vi.spyOn(Element.prototype, 'scrollWidth', 'get').mockReturnValue(1000);
    vi.spyOn(Element.prototype, 'clientWidth', 'get').mockReturnValue(500);
    stubDetailFetch({ teamOverride: crowdedTeam });
    renderDetail();

    const memberList = await screen.findByRole('region', { name: 'Team Member List' });
    const memberSection = screen.getByRole('region', { name: 'Members' });
    await waitFor(() => {
      expect(within(memberSection).getByText('Scroll horizontally to view more members')).toBeTruthy();
    });
    expect(memberList.scrollLeft).toBe(0);
    expect(memberList.firstElementChild?.className).toContain('w-max');
    expect(memberList.firstElementChild?.className).toContain('min-w-full');
    expect(memberSection.querySelector('[data-scroll-edge="right"]')).toBeTruthy();
    expect(within(memberSection).getByText('Product Manager')).toBeTruthy();
    expect(within(memberSection).getAllByText('Member', { exact: true })).toHaveLength(9);

    memberList.scrollLeft = 500;
    fireEvent.scroll(memberList);
    await waitFor(() => {
      expect(memberSection.querySelector('[data-scroll-edge="left"]')).toBeTruthy();
      expect(memberSection.querySelector('[data-scroll-edge="right"]')).toBeFalsy();
    });
  });

  it('submits an override verdict from the task detail dialog', async () => {
    const user = userEvent.setup();
    const fetchMock = stubDetailFetch();
    renderDetail();

    const board = screen.getByLabelText('Task Board');
    await user.click(await within(board).findByText('Write weekly report'));

    const dialog = await screen.findByRole('dialog');
    expect(await within(dialog).findByText('Weekly report done')).toBeTruthy();
    expect(within(dialog).getByText('submitted')).toBeTruthy();

    await user.click(within(dialog).getByRole('button', { name: 'Approve' }));

    await waitFor(() => {
      const overrideCall = fetchMock.mock.calls.find(([input]) =>
        String(input).includes('/tasks/task-1/override'),
      );
      expect(overrideCall).toBeTruthy();
      const body = JSON.parse(String(overrideCall?.[1]?.body)) as Record<string, unknown>;
      expect(body.verdict).toBe('approve');
    });
  });

  it('keeps chat content out of the management workspace', async () => {
    stubDetailFetch();
    renderDetail();

    expect(await screen.findByText('Growth Team')).toBeTruthy();
    expect(screen.queryByLabelText('Team group chat')).toBeNull();
  });

  it('starts the persistent team conversation from team details', async () => {
    const user = userEvent.setup();
    const fetchMock = stubDetailFetch({ onTlSession: () => ({ session_id: 'team-session-2' }) });
    renderDetail();

    await user.click(await screen.findByRole('button', { name: 'Start Chatting' }));

    expect((await screen.findByTestId('location')).textContent).toBe('/workspace/chat/team-session-2');
    expect(fetchMock).toHaveBeenCalledWith(
      expect.stringContaining('/api/enterprise/teams/team-1/tl/session'),
      expect.objectContaining({ method: 'POST' }),
    );
  });

  it('renders blackboard entries pinned first with tags and sources', async () => {
    stubDetailFetch({
      entries: [
        makeEntry({
          id: 'entry-1',
          content: 'member note',
          tags: ['okr'],
          source_type: 'member',
          source_agent_id: 'agent-2',
          citation: { task_title: 'Write weekly report' },
        }),
        makeEntry({ id: 'entry-2', content: 'pinned note', pinned: true, source_type: 'leader' }),
      ],
    });
    renderDetail();

    const board = screen.getByLabelText('Team Blackboard');
    const pinned = await within(board).findByText('pinned note');
    const plain = within(board).getByText('member note');
    expect(pinned.compareDocumentPosition(plain) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(within(board).getByText('okr')).toBeTruthy();
    expect(within(board).getByText((content) => content.startsWith('Project Lead'))).toBeTruthy();
    expect(within(board).getByText((content) => content.startsWith('Xiaobei'))).toBeTruthy();
    expect(within(board).getByText(/Linked task: Write weekly report/)).toBeTruthy();
    expect(within(board).getAllByText('Pin').length).toBeGreaterThan(0);
  });

  it('shows an empty placeholder when the blackboard has no entries', async () => {
    stubDetailFetch();
    renderDetail();

    const board = screen.getByLabelText('Team Blackboard');
    expect(await within(board).findByText('No blackboard entries yet')).toBeTruthy();
  });

  it('submits a human-written blackboard entry with tags', async () => {
    const user = userEvent.setup();
    const fetchMock = stubDetailFetch();
    renderDetail();

    const board = screen.getByLabelText('Team Blackboard');
    await user.type(within(board).getByLabelText('Enter blackboard content'), 'release risk');
    await user.type(within(board).getByLabelText('Tags (comma-separated, optional)'), 'risk assessment, launch plan');
    await user.click(within(board).getByRole('button', { name: 'Add' }));

    expect(await within(board).findByText('release risk')).toBeTruthy();
    const postCall = fetchMock.mock.calls.find(
      ([input, init]) =>
        String(input).includes('/blackboard') && String(init?.method || '').toUpperCase() === 'POST',
    );
    expect(postCall).toBeTruthy();
    const body = JSON.parse(String(postCall?.[1]?.body)) as Record<string, unknown>;
    expect(body.content).toBe('release risk');
    expect(body.tags).toEqual(['risk assessment', 'launch plan']);
  });

  it('archives a blackboard entry after confirmation', async () => {
    const user = userEvent.setup();
    vi.spyOn(window, 'confirm').mockReturnValue(true);
    const fetchMock = stubDetailFetch({
      entries: [makeEntry({ id: 'entry-1', content: 'stale note' })],
    });
    renderDetail();

    const board = screen.getByLabelText('Team Blackboard');
    await within(board).findByText('stale note');
    await user.click(within(board).getByRole('button', { name: 'Archive' }));

    await waitFor(() => {
      const archiveCall = fetchMock.mock.calls.find(([input]) =>
        String(input).includes('/blackboard/entry-1/archive'),
      );
      expect(archiveCall).toBeTruthy();
    });
    await waitFor(() => {
      expect(within(board).queryByText('stale note')).toBeNull();
    });
    expect(within(board).getByText('No blackboard entries yet')).toBeTruthy();
  });

  it('renders the bidding column with bidding tasks', async () => {
    stubDetailFetch();
    renderDetail();

    const board = screen.getByLabelText('Task Board');
    const biddingColumn = within(board).getByText('Bidding').closest('div')?.parentElement as HTMLElement;
    expect(await within(biddingColumn).findByText('Bidding Proposal')).toBeTruthy();
  });

  it('renders the bidding arena with HP bars and the winner crown', async () => {
    const user = userEvent.setup();
    stubDetailFetch({
      taskDetails: {
        'task-5': makeTask({
          id: 'task-5',
          title: 'Bid Awarded',
          status: 'pending',
          assignee_agent_id: 'agent-1',
          bids: awardedBids,
        }),
      },
    });
    renderDetail();

    const board = screen.getByLabelText('Task Board');
    await user.click(await within(board).findByText('Bid Awarded'));

    const dialog = await screen.findByRole('dialog');
    const arena = await within(dialog).findByLabelText('Bidding Arena');
    expect(within(arena).getByText('HP 85')).toBeTruthy();
    expect(within(arena).getByText('HP 88')).toBeTruthy();
    expect(within(arena).getByTestId('arena-hp-agent-1').style.width).toBe('85%');
    expect(within(arena).getByTestId('arena-hp-agent-2').style.width).toBe('88%');
    expect(within(arena).getByText('Winner Takes All')).toBeTruthy();
    expect(within(arena).getAllByText('Round 1').length).toBe(2);
    expect(within(arena).getAllByText('Round 2').length).toBe(1);
    expect(within(arena).getAllByText('Statement').length).toBe(2);
    expect(within(arena).getByText('Rebuttal')).toBeTruthy();
    expect(within(arena).getByText('I am good at data analysis')).toBeTruthy();
    expect(within(arena).getByText('The opponent lacks practical cases')).toBeTruthy();
    expect(within(arena).getByText('Score: 8')).toBeTruthy();
    expect(within(arena).getByText('Concrete proposal')).toBeTruthy();
  });

  it('marks eliminated candidates and shows full HP for legacy bids without scores', async () => {
    const user = userEvent.setup();
    stubDetailFetch({
      taskDetails: {
        'task-4': makeTask({
          id: 'task-4',
          title: 'Bidding Proposal',
          status: 'bidding',
          assignee_agent_id: null,
          bids: [
            ...[1, 2, 3, 4].map((round) =>
              makeBid({ id: `bid-w${round}`, agent_id: 'agent-1', agent_name: 'Xiaoai', round, score: 0 }),
            ),
            makeBid({ id: 'bid-legacy', agent_id: 'agent-2', agent_name: 'Xiaobei', round: 1, score: null }),
          ],
        }),
      },
    });
    renderDetail();

    const board = screen.getByLabelText('Task Board');
    await user.click(await within(board).findByText('Bidding Proposal'));

    const dialog = await screen.findByRole('dialog');
    const arena = await within(dialog).findByLabelText('Bidding Arena');
    expect(within(arena).getByText('HP 0')).toBeTruthy();
    expect(within(arena).getByText('Eliminated')).toBeTruthy();
    expect(within(arena).getByText('HP 100')).toBeTruthy();
    expect(within(arena).queryByText('Winner Takes All')).toBeNull();
  });

  it('creates a task into the bidding pool without an assignee', async () => {
    const user = userEvent.setup();
    const fetchMock = stubDetailFetch();
    renderDetail();

    const board = screen.getByLabelText('Task Board');
    await user.click(within(board).getByRole('button', { name: 'New Task' }));

    const dialog = await screen.findByRole('dialog');
    await user.type(within(dialog).getByLabelText('Task title'), 'Pooled Task');
    await user.click(within(dialog).getByRole('button', { name: 'Create' }));

    await waitFor(() => {
      const postCall = fetchMock.mock.calls.find(
        ([input, init]) =>
          String(input).includes('/tasks') && String(init?.method || '').toUpperCase() === 'POST',
      );
      expect(postCall).toBeTruthy();
      const body = JSON.parse(String(postCall?.[1]?.body)) as Record<string, unknown>;
      expect(body.title).toBe('Pooled Task');
      expect('assignee_agent_id' in body).toBe(false);
    });
  });

  it('creates a task with direct assignment to a member', async () => {
    const user = userEvent.setup();
    const fetchMock = stubDetailFetch();
    renderDetail();

    const board = screen.getByLabelText('Task Board');
    await user.click(within(board).getByRole('button', { name: 'New Task' }));

    const dialog = await screen.findByRole('dialog');
    await user.type(within(dialog).getByLabelText('Task title'), 'Directly Assigned Task');
    await user.click(within(dialog).getByRole('combobox', { name: 'Assignee' }));
    await user.click(await screen.findByRole('option', { name: 'Xiaobei' }));
    await user.click(within(dialog).getByRole('button', { name: 'Create' }));

    await waitFor(() => {
      const postCall = fetchMock.mock.calls.find(
        ([input, init]) =>
          String(input).includes('/tasks') && String(init?.method || '').toUpperCase() === 'POST',
      );
      expect(postCall).toBeTruthy();
      const body = JSON.parse(String(postCall?.[1]?.body)) as Record<string, unknown>;
      expect(body.title).toBe('Directly Assigned Task');
      expect(body.assignee_agent_id).toBe('agent-2');
    });
  });

  it('submits an award override for a bidding task', async () => {
    const user = userEvent.setup();
    const fetchMock = stubDetailFetch({
      taskDetails: {
        'task-4': makeTask({
          id: 'task-4',
          title: 'Bidding Proposal',
          status: 'bidding',
          assignee_agent_id: null,
          bids: awardedBids,
        }),
      },
    });
    renderDetail();

    const board = screen.getByLabelText('Task Board');
    await user.click(await within(board).findByText('Bidding Proposal'));

    const dialog = await screen.findByRole('dialog');
    const awardSection = await within(dialog).findByLabelText('Override Assignee');
    await user.click(within(awardSection).getByRole('combobox', { name: 'Select an assignee' }));
    await user.click(await screen.findByRole('option', { name: 'Xiaoai' }));
    await user.type(within(awardSection).getByLabelText('Override note (optional)'), 'I trust Xiaoai more');
    await user.click(within(awardSection).getByRole('button', { name: 'Confirm Override' }));

    await waitFor(() => {
      const overrideCall = fetchMock.mock.calls.find(([input]) =>
        String(input).includes('/tasks/task-4/award-override'),
      );
      expect(overrideCall).toBeTruthy();
      const body = JSON.parse(String(overrideCall?.[1]?.body)) as Record<string, unknown>;
      expect(body.agent_id).toBe('agent-1');
      expect(body.comment).toBe('I trust Xiaoai more');
    });
  });

  it('opens the task detail dialog from the ?task= query param', async () => {
    stubDetailFetch();
    renderDetail('/enterprise/teams/team-1?task=task-1');

    const dialog = await screen.findByRole('dialog');
    expect(await within(dialog).findByText('Weekly report done')).toBeTruthy();
    expect(within(dialog).getByText('submitted')).toBeTruthy();
  });

  it('saves team settings via PUT with the merged config', async () => {
    const user = userEvent.setup();
    const fetchMock = stubDetailFetch({
      teamOverride: { ...team, config: { member_concurrency: 2, custom_flag: 'keep' } },
    });
    renderDetail();

    const settings = await screen.findByLabelText('Team Settings');
    expect((within(settings).getByLabelText('Member Concurrency Limit') as HTMLInputElement).value).toBe('2');
    const timeoutInput = within(settings).getByLabelText('Task Timeout (minutes)') as HTMLInputElement;
    expect(timeoutInput.value).toBe('30');
    expect((within(settings).getByLabelText('Bid Rebuttal Rounds') as HTMLInputElement).value).toBe('1');

    await user.clear(timeoutInput);
    await user.type(timeoutInput, '45');
    await user.click(within(settings).getByRole('button', { name: 'Save Settings' }));

    await waitFor(() => {
      const putCall = fetchMock.mock.calls.find(
        ([input, init]) =>
          String(input).includes('/api/enterprise/teams/team-1') &&
          String(init?.method || '').toUpperCase() === 'PUT',
      );
      expect(putCall).toBeTruthy();
      const body = JSON.parse(String(putCall?.[1]?.body)) as { config: Record<string, unknown> };
      expect(body.config.member_concurrency).toBe(2);
      expect(body.config.task_timeout_minutes).toBe(45);
      expect(body.config.bid_rebuttal_rounds).toBe(1);
      expect(body.config.custom_flag).toBe('keep');
    });
  });

  it('promotes a blackboard entry and disables already promoted entries', async () => {
    const user = userEvent.setup();
    const fetchMock = stubDetailFetch({
      entries: [
        makeEntry({ id: 'entry-1', content: 'fresh note' }),
        makeEntry({ id: 'entry-2', content: 'old note', citation: { knowledge_base_id: 'kb-9' } }),
      ],
    });
    renderDetail();

    const board = screen.getByLabelText('Team Blackboard');
    await within(board).findByText('fresh note');
    const promotedButton = within(board).getByRole('button', { name: 'Promoted' }) as HTMLButtonElement;
    expect(promotedButton.disabled).toBe(true);

    await user.click(within(board).getByRole('button', { name: 'Promote to Knowledge Base' }));
    const publicationDialog = await screen.findByRole('dialog', { name: 'Promote to Knowledge Base' });
    await waitFor(() => expect((within(publicationDialog).getByRole('button', { name: 'Confirm submission' }) as HTMLButtonElement).disabled).toBe(false));
    await user.click(within(publicationDialog).getByRole('button', { name: 'Confirm submission' }));

    await waitFor(() => {
      const promoteCall = fetchMock.mock.calls.find(([input]) =>
        String(input).includes('/blackboard/entry-1/promote'),
      );
      expect(promoteCall).toBeTruthy();
      const body = JSON.parse(String(promoteCall?.[1]?.body)) as Record<string, unknown>;
      expect(body.tenant_id).toBeTruthy();
    });
    await waitFor(() => {
      expect(within(board).getAllByRole('button', { name: 'Promoted' }).length).toBe(2);
    });
  });

  it('requires a module-provided publication target when there is no default', async () => {
    const user = userEvent.setup();
    const fetchMock = stubDetailFetch({ entries: [makeEntry({ id: 'entry-1', content: 'publish me' })],
      publicationTargets: { targets: [{ id: '_default', name: 'Company library' }], can_use_default: false } });
    renderDetail();
    const board = screen.getByLabelText('Team Blackboard');
    await within(board).findByText('publish me');
    await user.click(within(board).getByRole('button', { name: 'Promote to Knowledge Base' }));
    const dialog = await screen.findByRole('dialog', { name: 'Promote to Knowledge Base' });
    expect((within(dialog).getByRole('button', { name: 'Confirm submission' }) as HTMLButtonElement).disabled).toBe(true);
    await waitFor(() => expect((within(dialog).getByRole('combobox', { name: 'Target knowledge base' }) as HTMLButtonElement).disabled).toBe(false));
    await user.click(within(dialog).getByRole('combobox', { name: 'Target knowledge base' }));
    await user.click(await screen.findByRole('option', { name: 'Company library' }));
    await user.click(within(dialog).getByRole('button', { name: 'Confirm submission' }));
    await waitFor(() => {
      const call = fetchMock.mock.calls.find(([input]) => String(input).includes('/blackboard/entry-1/promote'));
      expect(JSON.parse(String(call?.[1]?.body)).knowledge_base_id).toBe('_default');
    });
  });

  it('groups team activity by task and opens the task from the group header', async () => {
    const user = userEvent.setup();
    const now = Date.now();
    stubDetailFetch({
      events: [
        {
          id: 'event-1',
          task_id: 'task-1',
          task_title: 'Write weekly report',
          actor_type: 'agent',
          actor_id: 'agent-2',
          event_type: 'task_reported',
          payload: {},
          created_at: new Date(now - 60000).toISOString(),
        },
        {
          id: 'event-3',
          task_id: 'task-1',
          task_title: 'Write weekly report',
          actor_type: 'tl',
          actor_id: 'agent-1',
          event_type: 'tl_review_rework',
          payload: {},
          created_at: new Date(now - 120000).toISOString(),
        },
        {
          id: 'event-4',
          task_id: 'task-3',
          task_title: 'Campaign analysis',
          actor_type: 'agent',
          actor_id: 'agent-2',
          event_type: 'task_started',
          payload: {},
          created_at: new Date(now).toISOString(),
        },
        {
          id: 'event-2',
          task_id: null,
          task_title: null,
          actor_type: 'system',
          actor_id: null,
          event_type: 'tl_review_skipped',
          payload: {},
          created_at: new Date(now - 30000).toISOString(),
        },
      ],
    });
    renderDetail();

    const activity = await screen.findByLabelText('Team Activity');
    expect(await within(activity).findByText('Report submitted')).toBeTruthy();
    expect(within(activity).getByText('Project lead requested rework')).toBeTruthy();
    expect(within(activity).getByText('Project lead skipped review')).toBeTruthy();
    expect(within(activity).getByText('Other')).toBeTruthy();
    const headerNewest = within(activity).getByRole('button', { name: 'Campaign analysis' });
    const headerOldest = within(activity).getByRole('button', { name: 'Write weekly report' });
    expect(
      headerNewest.compareDocumentPosition(headerOldest) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();

    await user.click(headerOldest);
    const dialog = await screen.findByRole('dialog');
    expect(await within(dialog).findByText('Weekly report done')).toBeTruthy();
  });

  it('renders the review verdict as a prominent banner with the comment quote', async () => {
    const user = userEvent.setup();
    stubDetailFetch({
      taskDetails: {
        'task-1': makeTask({
          review: { verdict: 'rework', comment: 'Data is incomplete; please add sources' },
          events: [],
        }),
      },
    });
    renderDetail();

    const board = screen.getByLabelText('Task Board');
    await user.click(await within(board).findByText('Write weekly report'));

    const dialog = await screen.findByRole('dialog');
    const verdict = await within(dialog).findByLabelText('Review Verdict');
    expect(within(verdict).getByText('Send Back for Rework')).toBeTruthy();
    const quote = within(verdict).getByText('Data is incomplete; please add sources');
    expect(quote.tagName).toBe('BLOCKQUOTE');
  });

  it('renders an approve banner and hides the section when there is no verdict', async () => {
    const user = userEvent.setup();
    stubDetailFetch({
      taskDetails: {
        'task-1': makeTask({ review: { verdict: 'approve' }, events: [] }),
        'task-3': makeTask({ id: 'task-3', title: 'Campaign analysis', status: 'in_progress', review: {}, events: [] }),
      },
    });
    renderDetail();

    const board = screen.getByLabelText('Task Board');
    await user.click(await within(board).findByText('Write weekly report'));
    let dialog = await screen.findByRole('dialog');
    const verdict = await within(dialog).findByLabelText('Review Verdict');
    expect(within(verdict).getByText('Review Approved')).toBeTruthy();
    await user.click(within(dialog).getByRole('button', { name: 'Close' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());

    await user.click(within(board).getByText('Campaign analysis'));
    dialog = await screen.findByRole('dialog');
    expect(within(dialog).queryByLabelText('Review Verdict')).toBeNull();
  });

  it('keeps internal execution records inside the task detail', async () => {
    const user = userEvent.setup();
    stubDetailFetch({
      taskDetails: {
        'task-1': makeTask({ session_id: 'session-exec-1', events: [] }),
      },
    });
    renderDetail();

    const board = screen.getByLabelText('Task Board');
    await user.click(await within(board).findByText('Write weekly report'));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText('Internal execution records archived')).toBeTruthy();
    expect(within(dialog).queryByRole('button', { name: 'View Execution Session' })).toBeNull();
  });

  it('shows creation timestamps on kanban cards sorted newest first', async () => {
    stubDetailFetch({
      taskList: [
        makeTask({ id: 'task-old', title: 'Old task', status: 'in_progress', created_at: '2026-08-01T09:00:00' }),
        makeTask({ id: 'task-new', title: 'New task', status: 'in_progress', created_at: '2026-08-02T09:00:00' }),
      ],
    });
    renderDetail();

    const board = screen.getByLabelText('Task Board');
    const progressColumn = within(board).getByText('In Progress').closest('div')?.parentElement as HTMLElement;
    expect(await within(progressColumn).findByText('New task')).toBeTruthy();
    expect(within(progressColumn).getAllByText(/Created/).length).toBe(2);
    const newer = within(progressColumn).getByText('New task');
    const older = within(progressColumn).getByText('Old task');
    expect(newer.compareDocumentPosition(older) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it('renders the member tree with employee avatars', async () => {
    stubDetailFetch();
    renderDetail();

    const members = screen.getByLabelText('Members');
    await within(members).findByText('Xiaoai');
    expect(within(members).getAllByLabelText(/employee avatar/).length).toBe(2);
    expect(within(members).getByText('Project Lead')).toBeTruthy();
    expect(within(members).getByText('Member')).toBeTruthy();
    const promoteButton = within(members).getByRole('button', { name: 'Make project lead' });
    const removeButton = within(members).getByRole('button', { name: 'Remove member Xiaobei' });
    expect(promoteButton.className).toContain('whitespace-nowrap');
    expect(removeButton.className).toContain('whitespace-nowrap');
  });
});
