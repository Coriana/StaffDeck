// @vitest-environment jsdom

import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { ChatSession, TeamRead } from '@/types';

import type { UseChatSession } from '../useChatSession';
import ChatHeader from './ChatHeader';

const team: TeamRead = {
  id: 'team-1',
  tenant_id: 'tenant_demo',
  name: 'Growth Team',
  description: '',
  owner_user_id: 'user-1',
  config: {},
  status: 'active',
  members: [],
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

function buildChat(session: Partial<ChatSession>): UseChatSession {
  return {
    auth: null,
    currentSession: {
      id: 'session-1',
      tenant_id: 'tenant_demo',
      status: 'active',
      updated_at: '2026-08-01T00:00:00Z',
      ...session,
    } as ChatSession,
    openRename: vi.fn(),
    logout: vi.fn(),
  } as unknown as UseChatSession;
}

function renderHeader(chat: UseChatSession) {
  return render(
    <>
      <ChatHeader chat={chat} />
    </>,
  );
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe('ChatHeader team badge', () => {
  it('keeps header controls below the native desktop drag region', () => {
    vi.stubGlobal('fetch', vi.fn(async () => jsonResponse([team])));
    const { container } = renderHeader(buildChat({ title: 'Planning discussion' }));
    const headerClassName = container.firstElementChild?.className || '';

    expect(headerClassName).toContain('h-[88px]');
    expect(headerClassName).toContain('pt-[32px]');
  });

  it('shows the team name and group-chat badge when present', () => {
    vi.stubGlobal('fetch', vi.fn(async () => jsonResponse([team])));
    renderHeader(buildChat({ title: 'Planning discussion', team_id: 'team-1', team_name: 'Growth Team' }));

    expect(screen.getByText('Growth Team')).toBeTruthy();
    expect(screen.getByText('Group chat')).toBeTruthy();
  });

  it('hides the legacy project-lead session title behind the group identity', () => {
    vi.stubGlobal('fetch', vi.fn(async () => jsonResponse([team])));
    renderHeader(buildChat({ title: 'Growth Team · TL Chat', team_id: 'team-1', team_name: 'Growth Team' }));

    expect(screen.getByText('Growth Team')).toBeTruthy();
    expect(screen.getByText('Group chat')).toBeTruthy();
    expect(screen.queryByText('Growth Team · TL Chat')).toBeNull();
  });

  it('resolves the team name from the teams list when team_name is missing', async () => {
    const fetchMock = vi.fn(async () => jsonResponse([team]));
    vi.stubGlobal('fetch', fetchMock);
    renderHeader(buildChat({ title: 'Planning discussion', team_id: 'team-1' }));

    expect((await screen.findByText('Growth Team')).textContent).toBeTruthy();
    expect(screen.getByText('Group chat')).toBeTruthy();
    expect(fetchMock).toHaveBeenCalledWith(
      expect.stringContaining('/api/enterprise/teams?tenant_id='),
      expect.anything(),
    );
  });

  it('preserves a custom team title when the directory has no name for the team', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => jsonResponse([])));
    renderHeader(buildChat({ title: 'Team planning · TL Chat', team_id: 'team-1', team_conversation_kind: 'tl_chat' }));
    expect(await screen.findByText('Team planning · TL Chat')).toBeTruthy();
  });

  it('renders no badge for regular employee sessions', () => {
    vi.stubGlobal('fetch', vi.fn(async () => jsonResponse([team])));
    renderHeader(buildChat({ title: 'Planning discussion' }));

    expect(screen.queryByText(/Team/)).toBeNull();
  });
});
