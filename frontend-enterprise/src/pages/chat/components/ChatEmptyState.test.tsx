// @vitest-environment jsdom

import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';

import { employeeProfile } from '@/employee';
import type { AgentProfileRead, ChatSession, TeamRead } from '@/types';

import type { UseChatSession } from '../useChatSession';
import ChatEmptyState from './ChatEmptyState';

const agent: AgentProfileRead = {
  id: 'agent-1',
  tenant_id: 'tenant_demo',
  name: 'Xiaoai',
  is_overall: false,
  status: 'active',
  metadata: {},
  resources: [],
  created_at: '2026-08-01T00:00:00Z',
  updated_at: '2026-08-01T00:00:00Z',
};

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

function buildChat(session: Partial<ChatSession>, extra: Record<string, unknown> = {}): UseChatSession {
  return {
    currentSession: {
      id: 'session-1',
      tenant_id: 'tenant_demo',
      status: 'active',
      updated_at: '2026-08-01T00:00:00Z',
      ...session,
    } as ChatSession,
    ...extra,
  } as unknown as UseChatSession;
}

function renderEmptyState(chat: UseChatSession) {
  return render(
    <>
      <ChatEmptyState chat={chat} />
    </>,
  );
}

afterEach(() => {
  cleanup();
});

describe('ChatEmptyState team card', () => {
  it('renders the team card for team sessions', () => {
    renderEmptyState(buildChat(
      { team_id: 'team-1', team_name: 'Growth Team' },
      { displayedTeam: team, agents: [agent], teamEmptyStats: { tasks: 2, blackboard: 3 } },
    ));

    expect(screen.getByText(/Hello, we are/).textContent).toContain('Growth Team');
    expect(screen.getByText('What will we build today?')).toBeTruthy();
    expect(screen.getByText('Owns growth experiments and content campaigns')).toBeTruthy();
    expect(screen.getByText(/Xiaoai · Project Lead/)).toBeTruthy();
    expect(screen.getByText(/Xiaobei/)).toBeTruthy();
    expect(screen.getByText('Members')).toBeTruthy();
    expect(screen.getByText('4')).toBeTruthy();
    expect(screen.getByText('Tasks')).toBeTruthy();
    expect(screen.getByText('2')).toBeTruthy();
    expect(screen.getByText('Blackboard entries')).toBeTruthy();
    expect(screen.getByText('3')).toBeTruthy();
  });

  it('shows the saved name without claiming an unloaded team has no members', () => {
    renderEmptyState(buildChat(
      { team_id: 'team-1', team_name: 'Growth Team' },
      { displayedTeam: null, agents: [], teamEmptyStats: { tasks: 0, blackboard: 0 } },
    ));

    expect(screen.getByText(/Hello, we are/).textContent).toContain('Growth Team');
    expect(screen.getByText('Members').parentElement?.textContent).toBe('—Members');
    expect(screen.queryByText(/0 members/)).toBeNull();
  });

  it('still renders the employee card for regular sessions', () => {
    renderEmptyState(buildChat(
      { agent_id: 'agent-1' },
      {
        displayedAgent: agent,
        displayedProfile: employeeProfile(agent),
        emptyRoleSummary: 'role summary',
        emptyProfileTags: ['Structured Organization'],
        emptyStats: [
          { label: 'Knowledge', value: 1 },
          { label: 'Skills', value: 2 },
          { label: 'SOP', value: 3 },
        ],
        displayedTeam: null,
        agents: [agent],
        teamEmptyStats: { tasks: 0, blackboard: 0 },
      },
    ));

    expect(screen.getByText(/Hello, I\x27m/).textContent).toContain('Xiaoai');
    expect(screen.queryByText(/Hello, we are/)).toBeNull();
    expect(screen.getByText('Knowledge')).toBeTruthy();
  });
});
