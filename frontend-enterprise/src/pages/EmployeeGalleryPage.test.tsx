// @vitest-environment jsdom

import { cleanup, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { EnterpriseAuthUser } from '@/auth';
import type { TeamRead } from '@/types';

import EmployeeGalleryPage from './EmployeeGalleryPage';

const team: TeamRead = {
  id: 'team-1',
  tenant_id: 'tenant_demo',
  name: 'Growth Team',
  description: 'Owns growth experiments and content campaigns',
  owner_user_id: 'user-1',
  config: {},
  status: 'active',
  members: [
    { id: 'm-1', team_id: 'team-1', agent_id: 'agent-1', role: 'leader', agent_name: 'Xiaoai', created_at: '2026-08-01T00:00:00Z' },
    { id: 'm-2', team_id: 'team-1', agent_id: 'agent-2', role: 'member', agent_name: 'Xiaobei', created_at: '2026-08-01T00:00:00Z' },
    { id: 'm-3', team_id: 'team-1', agent_id: 'agent-3', role: 'member', agent_name: 'Xiaonan', created_at: '2026-08-01T00:00:00Z' },
    { id: 'm-4', team_id: 'team-1', agent_id: 'agent-4', role: 'member', agent_name: 'Xiaoxi', created_at: '2026-08-01T00:00:00Z' },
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

function stubGalleryFetch(teams: TeamRead[]) {
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (init?.method === 'POST' && url.includes('/tl/session')) {
      return jsonResponse({ session_id: 'session-tl-1' });
    }
    if (url.includes('/api/enterprise/teams')) return jsonResponse(teams);
    if (url.includes('/api/enterprise/agents')) return jsonResponse([]);
    return jsonResponse({});
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function LocationEcho() {
  const location = useLocation();
  return <div data-testid="location">{`${location.pathname}${location.search}`}</div>;
}

function renderGallery(currentUser?: EnterpriseAuthUser) {
  return render(
    <>
      <MemoryRouter initialEntries={['/workspace/gallery']}>
        <Routes>
          <Route path="/workspace/gallery" element={<EmployeeGalleryPage currentUser={currentUser} />} />
          <Route path="/workspace/chat/:sessionId" element={<LocationEcho />} />
          <Route path="/enterprise/teams/:teamId" element={<LocationEcho />} />
        </Routes>
      </MemoryRouter>
    </>,
  );
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe('EmployeeGalleryPage teams tab', () => {
  it('requests explicit server scopes and keeps my public employee in the gallery', async () => {
    const user = userEvent.setup();
    const urls: string[] = [];
    const row = (id: string, name: string, owned: boolean) => ({ id, name, tenant_id: 'tenant_demo',
      is_overall: false, status: 'active', created_at: '2026-01-01', updated_at: '2026-01-01', resources: [],
      metadata: { owner_user_id: owned ? 'user-1' : 'other', published_to_gallery: true,
        directory_access: { owned, public: true, shared: false, can_view: true, can_use: true, can_manage: owned } } });
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input); urls.push(url);
      if (url.includes('/api/enterprise/teams')) return jsonResponse([]);
      if (url.includes('scope=gallery')) return jsonResponse([row('own', 'My public employee', true), row('other', 'Other public employee', false)]);
      if (url.includes('scope=mine')) return jsonResponse([row('own', 'My public employee', true)]);
      if (url.includes('scope=shared')) return jsonResponse([]);
      return jsonResponse([row('own', 'My public employee', true)]);
    }));
    renderGallery({ id: 'user-1', tenant_id: 'tenant_demo', username: 'demo', role: 'admin' });
    await waitFor(() => expect(urls.some((url) => url.includes('scope=available'))).toBe(true));
    await user.click(screen.getByRole('tab', { name: 'Employee Gallery' }));
    expect(await screen.findByText(/Other public employee/)).toBeTruthy();
    expect(screen.getByText(/My public employee/)).toBeTruthy();
    await user.click(screen.getByRole('tab', { name: 'My Employees' }));
    await waitFor(() => expect(urls.some((url) => url.includes('scope=mine'))).toBe(true));
    await user.click(screen.getByRole('tab', { name: 'Shared with me' }));
    await waitFor(() => expect(urls.some((url) => url.includes('scope=shared'))).toBe(true));
  });
  it('renders team chat cards with member count, project leader and avatar stack', async () => {
    const user = userEvent.setup();
    stubGalleryFetch([team]);
    renderGallery();

    await user.click(await screen.findByRole('tab', { name: 'Team Chat' }));

    const section = await screen.findByRole('region', { name: 'Teams' });
    expect(within(section).getByText('Growth Team')).toBeTruthy();
    expect(within(section).getByText('Owns growth experiments and content campaigns')).toBeTruthy();
    expect(within(section).getByText('4 members')).toBeTruthy();
    expect(within(section).getByText('Project Lead: Xiaoai')).toBeTruthy();
    expect(within(section).getByText('+1')).toBeTruthy();
  });

  it('renders tenant teams even when the current user is not the team owner', async () => {
    const user = userEvent.setup();
    stubGalleryFetch([team]);
    renderGallery({
      id: 'user-2',
      username: 'member',
      tenant_id: 'tenant_demo',
      role: 'member',
    });

    await user.click(await screen.findByRole('tab', { name: 'Team Chat' }));

    const section = await screen.findByRole('region', { name: 'Teams' });
    expect(within(section).getByText('Growth Team')).toBeTruthy();
  });

  it('retries a failed team request when the teams tab is opened', async () => {
    const user = userEvent.setup();
    let teamRequestCount = 0;
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes('/api/enterprise/teams')) {
        teamRequestCount += 1;
        if (teamRequestCount === 1) {
          return {
            ok: false,
            status: 502,
            statusText: 'Bad Gateway',
            text: async () => 'Bad Gateway',
          } as Response;
        }
        return jsonResponse([team]);
      }
      if (url.includes('/api/enterprise/agents')) return jsonResponse([]);
      return jsonResponse({});
    });
    vi.stubGlobal('fetch', fetchMock);
    renderGallery();

    await waitFor(() => expect(teamRequestCount).toBe(1));
    await user.click(await screen.findByRole('tab', { name: 'Team Chat' }));

    const section = await screen.findByRole('region', { name: 'Teams' });
    expect(await within(section).findByText('Growth Team')).toBeTruthy();
    expect(teamRequestCount).toBe(2);
  });

  it('opens the persistent team group in the chat app', async () => {
    const user = userEvent.setup();
    const fetchMock = stubGalleryFetch([team]);
    renderGallery();

    await user.click(await screen.findByRole('tab', { name: 'Team Chat' }));
    const section = await screen.findByRole('region', { name: 'Teams' });
    await user.click(within(section).getByRole('button', { name: 'Growth Team' }));

    expect((await screen.findByTestId('location')).textContent).toBe('/workspace/chat/session-tl-1');
    const postCall = fetchMock.mock.calls.find(([, init]) => init?.method === 'POST');
    expect(String(postCall?.[0])).toContain('/api/enterprise/teams/team-1/tl/session');
  });

  it('does not render the team section on employee tabs', async () => {
    const user = userEvent.setup();
    stubGalleryFetch([team]);
    renderGallery();

    await screen.findByText('No digital employees');
    expect(screen.queryByRole('region', { name: 'Teams' })).toBeNull();

    await user.click(screen.getByRole('tab', { name: 'My Employees' }));
    expect(screen.queryByRole('region', { name: 'Teams' })).toBeNull();
  });

  it('shows the teams empty state when there are no teams', async () => {
    const user = userEvent.setup();
    stubGalleryFetch([]);
    renderGallery();

    await user.click(await screen.findByRole('tab', { name: 'Team Chat' }));

    expect(await screen.findByText('No teams yet')).toBeTruthy();
  });
});
