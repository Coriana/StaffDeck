// @vitest-environment jsdom

import { cleanup, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { TeamRead, TeamThreadRead } from '@/types';

import TeamsPage from './TeamsPage';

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

function jsonResponse(body: unknown): Response {
  return {
    ok: true,
    status: 200,
    statusText: 'OK',
    text: async () => JSON.stringify(body ?? {}),
  } as Response;
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe('TeamsPage', () => {
  it('renders the team management list with member count and project leader', async () => {
    const fetchMock = vi.fn(async () => jsonResponse([team]));
    vi.stubGlobal('fetch', fetchMock);

    render(
      <>
        <MemoryRouter>
          <TeamsPage />
        </MemoryRouter>
      </>,
    );

    expect(await screen.findByText('Growth Team')).toBeTruthy();
    expect(screen.getByText('Owns growth experiments')).toBeTruthy();
    expect(screen.getAllByText('2 members').length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText('Project Lead: Xiaoai')).toBeTruthy();
    expect(fetchMock).toHaveBeenCalledWith(
      expect.stringContaining('/api/enterprise/teams?tenant_id='),
      expect.anything(),
    );
  });

  it('creates a team through the dialog', async () => {
    const user = userEvent.setup();
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (init?.method === 'POST') return jsonResponse({ ...team, id: 'team-2', name: 'New Team Name' });
      return jsonResponse(url.includes('/teams') ? [team] : []);
    });
    vi.stubGlobal('fetch', fetchMock);

    render(
      <>
        <MemoryRouter>
          <TeamsPage />
        </MemoryRouter>
      </>,
    );

    await screen.findByText('Growth Team');
    await user.click(screen.getByRole('button', { name: /Create team/ }));
    await user.type(screen.getByLabelText('Team Name'), 'New Team Name');
    await user.click(screen.getByRole('button', { name: 'Create' }));

    await waitFor(() => {
      const createCall = fetchMock.mock.calls.find(([, init]) => init?.method === 'POST');
      expect(createCall).toBeTruthy();
      expect(String(createCall?.[0])).toContain('/api/enterprise/teams');
      const body = JSON.parse(String(createCall?.[1]?.body)) as Record<string, unknown>;
      expect(body.name).toBe('New Team Name');
      expect(body.tenant_id).toBeTruthy();
    });
  });

  it('deletes a team after confirmation', async () => {
    const user = userEvent.setup();
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      if (init?.method === 'DELETE') return jsonResponse({ ok: true });
      return jsonResponse([team]);
    });
    vi.stubGlobal('fetch', fetchMock);

    render(
      <>
        <MemoryRouter>
          <TeamsPage />
        </MemoryRouter>
      </>,
    );

    await screen.findByText('Growth Team');
    await user.click(screen.getByRole('button', { name: 'Delete team Growth Team' }));
    await user.click(await screen.findByRole('button', { name: 'Delete' }));

    await waitFor(() => {
      const deleteCall = fetchMock.mock.calls.find(([, init]) => init?.method === 'DELETE');
      expect(deleteCall).toBeTruthy();
      expect(String(deleteCall?.[0])).toContain('/api/enterprise/teams/team-1');
    });
  });

  it('starts the persistent team conversation from the management card', async () => {
    const user = userEvent.setup();
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.includes('/tl/session') && init?.method === 'POST') {
        return jsonResponse({ session_id: 'team-session-1' });
      }
      if (url.includes('/team-threads')) return jsonResponse([]);
      return jsonResponse(url.includes('/teams') ? [team] : []);
    });
    vi.stubGlobal('fetch', fetchMock);

    renderTeamsWithRoutes();
    await user.click(await screen.findByRole('button', { name: 'Start a conversation with team Growth Team' }));

    expect((await screen.findByTestId('location')).textContent).toBe('/workspace/chat/team-session-1');
    expect(fetchMock).toHaveBeenCalledWith(
      expect.stringContaining('/api/enterprise/teams/team-1/tl/session'),
      expect.objectContaining({ method: 'POST' }),
    );
  });
});

const threads: TeamThreadRead[] = [
  {
    team_id: 'team-1',
    team_name: 'Growth Team',
    kind: 'tl_chat',
    session_id: 'session-1',
    task_id: null,
    title: 'planning chat',
    task_status: null,
    updated_at: new Date().toISOString(),
  },
  {
    team_id: 'team-1',
    team_name: 'Growth Team',
    kind: 'task',
    session_id: 'session-2',
    task_id: 'task-9',
    title: 'Write weekly report',
    task_status: 'in_progress',
    updated_at: new Date().toISOString(),
  },
];

function LocationEcho() {
  const location = useLocation();
  return <div data-testid="location">{`${location.pathname}${location.search}`}</div>;
}

function renderTeamsWithRoutes() {
  return render(
    <>
      <MemoryRouter initialEntries={['/enterprise/teams']}>
        <Routes>
          <Route path="/enterprise/teams" element={<TeamsPage />} />
          <Route path="/enterprise/teams/:teamId" element={<LocationEcho />} />
          <Route path="/workspace/chat/:sessionId" element={<LocationEcho />} />
        </Routes>
      </MemoryRouter>
    </>,
  );
}

function stubThreadsFetch() {
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    if (url.includes('/team-threads')) return jsonResponse(threads);
    return jsonResponse([team]);
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

describe('TeamsPage team activity', () => {
  it('renders the activity tree grouped by team and task', async () => {
    stubThreadsFetch();
    renderTeamsWithRoutes();

    const activity = await screen.findByLabelText('Team Activity');
    expect(within(activity).getAllByText('Growth Team').length).toBe(1);
    expect(within(activity).getByText('Project Lead Chat')).toBeTruthy();
    expect(within(activity).getByText('planning chat')).toBeTruthy();
    expect(within(activity).getAllByText('Write weekly report').length).toBeGreaterThanOrEqual(1);
    expect(within(activity).getByText('In Progress')).toBeTruthy();
    expect(within(activity).getByText(/1 task · 2 threads/)).toBeTruthy();
  });

  it('collapses and expands a team node', async () => {
    const user = userEvent.setup();
    stubThreadsFetch();
    renderTeamsWithRoutes();

    const activity = await screen.findByLabelText('Team Activity');
    await user.click(within(activity).getByLabelText('Collapse team Growth Team'));
    expect(within(activity).queryByText('planning chat')).toBeNull();

    await user.click(within(activity).getByLabelText('Expand team Growth Team'));
    expect(within(activity).getByText('planning chat')).toBeTruthy();
  });

  it('navigates to the task detail when the thread has a task_id', async () => {
    const user = userEvent.setup();
    stubThreadsFetch();
    renderTeamsWithRoutes();

    const activity = await screen.findByLabelText('Team Activity');
    await user.click(within(activity).getAllByRole('button', { name: /Write weekly report/ })[0]);

    expect((await screen.findByTestId('location')).textContent).toBe(
      '/enterprise/teams/team-1?task=task-9',
    );
  });

  it('opens team group conversations in the chat app', async () => {
    const user = userEvent.setup();
    stubThreadsFetch();
    renderTeamsWithRoutes();

    const activity = await screen.findByLabelText('Team Activity');
    await user.click(within(activity).getByRole('button', { name: /planning chat/ }));

    expect((await screen.findByTestId('location')).textContent).toBe('/workspace/chat/session-1');
  });
});

describe('relativeTimeLabel', () => {
  it('treats naive backend timestamps as UTC when computing relative time', async () => {
    const { relativeTimeLabel } = await import('./TeamsPage');
    vi.useFakeTimers();
    vi.setSystemTime(new Date('2026-08-11T12:00:00Z'));
    try {
      expect(relativeTimeLabel('2026-08-11T11:50:00')).toBe('10 min ago');
      expect(relativeTimeLabel('2026-08-11T11:00:00Z')).toBe('1 hr ago');
      expect(relativeTimeLabel('')).toBe('');
    } finally {
      vi.useRealTimers();
    }
  });
});
