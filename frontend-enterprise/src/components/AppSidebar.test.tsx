// @vitest-environment jsdom

import { cleanup, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { SidebarProvider } from '@/components/ui/sidebar';
import { TooltipProvider } from '@/components/ui/tooltip';
import type { AgentProfileRead, TeamRead } from '@/types';

import AppSidebar from './AppSidebar';

const product = vi.hoisted(() => ({ frameworkManagement: true }));
vi.mock('@/lib/productFeatures', () => ({
  get FRAMEWORK_MANAGEMENT_INCLUDED() { return product.frameworkManagement; },
}));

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
  description: '',
  owner_user_id: 'user-1',
  config: {},
  status: 'active',
  members: [],
  created_at: '2026-08-01T00:00:00Z',
  updated_at: '2026-08-01T00:00:00Z',
};

function stubRadixPointerApis() {
  if (!window.ResizeObserver) {
    window.ResizeObserver = class {
      observe() {}
      unobserve() {}
      disconnect() {}
    } as unknown as typeof ResizeObserver;
  }
  if (!window.matchMedia) {
    window.matchMedia = ((query: string) => ({
      matches: false,
      media: query,
      onchange: null,
      addEventListener: () => {},
      removeEventListener: () => {},
      addListener: () => {},
      removeListener: () => {},
      dispatchEvent: () => false,
    })) as typeof window.matchMedia;
  }
  if (!Element.prototype.hasPointerCapture) {
    Element.prototype.hasPointerCapture = () => false;
  }
  if (!Element.prototype.releasePointerCapture) {
    Element.prototype.releasePointerCapture = () => {};
  }
  if (!Element.prototype.scrollIntoView) {
    Element.prototype.scrollIntoView = () => {};
  }
}

function renderSidebar(props: {
  isAdmin?: boolean;
  selectedAgentId: string;
  onSelectAgent?: (value: string) => void;
  scopeTeams?: TeamRead[];
}) {
  return render(
    <>
      <TooltipProvider>
        <SidebarProvider>
          <AppSidebar
            selected="/enterprise/dashboard"
            onNavigate={() => {}}
            isAdmin={props.isAdmin ?? false}
            scopeAgents={[agent]}
            scopeTeams={props.scopeTeams ?? [team]}
            selectedAgentId={props.selectedAgentId}
            onSelectAgent={props.onSelectAgent ?? (() => {})}
            onOpenChat={() => {}}
          />
        </SidebarProvider>
      </TooltipProvider>
    </>,
  );
}

afterEach(() => {
  product.frameworkManagement = true;
  cleanup();
  vi.unstubAllGlobals();
});

it('customer builds omit the framework console but keep business management navigation', () => {
  product.frameworkManagement = false;
  renderSidebar({ selectedAgentId: agent.id, isAdmin: true });
  expect(screen.queryByText('Admin console')).toBeNull();
  expect(screen.getAllByText('Accounts').length).toBeGreaterThan(0);
  expect(screen.getAllByText('Models').length).toBeGreaterThan(0);
  expect(screen.getAllByText('My Employees').length).toBeGreaterThan(0);
});

it('operator builds retain the framework console', () => {
  renderSidebar({ selectedAgentId: agent.id, isAdmin: true });
  expect(screen.getAllByText('Admin console').length).toBeGreaterThan(0);
});

beforeEach(() => {
  stubRadixPointerApis();
});

describe('AppSidebar agent switcher team group', () => {
  it('lists teams under a team group and emits the team scope value on select', async () => {
    const user = userEvent.setup();
    const onSelectAgent = vi.fn();
    renderSidebar({ selectedAgentId: 'agent-1', onSelectAgent });

    await user.click(screen.getByLabelText('Switch current employee'));
    const menu = await screen.findByRole('menu');
    // Both the group label and team badge display Team.
    expect(within(menu).getAllByText('Teams').length).toBeGreaterThanOrEqual(2);
    const teamItem = within(menu)
      .getAllByRole('menuitem')
      .find((item) => item.textContent?.includes('Growth Team'));
    expect(teamItem).toBeTruthy();

    await user.click(teamItem!);
    expect(onSelectAgent).toHaveBeenCalledWith('team:team-1');
  });

  it('shows the team name and team caption when a team scope is selected', () => {
    renderSidebar({ selectedAgentId: 'team:team-1' });

    const trigger = screen.getByLabelText('Switch current employee');
    expect(within(trigger).getByText('Current Team')).toBeTruthy();
    expect(within(trigger).getByText('Growth Team')).toBeTruthy();
  });

  it('falls back to a bare team label when the selected team is unknown', () => {
    renderSidebar({ selectedAgentId: 'team:missing', scopeTeams: [team] });

    const trigger = screen.getByLabelText('Switch current employee');
    expect(within(trigger).getByText('Current Team')).toBeTruthy();
    expect(within(trigger).getByText('Teams')).toBeTruthy();
  });
});

describe('AppSidebar chat variant group conversations', () => {
  const leaderAgent: AgentProfileRead = { ...agent, id: 'agent-tl', name: 'Captain' };
  const teamWithLeader: TeamRead = {
    ...team,
    members: [
      {
        id: 'member-1',
        team_id: 'team-1',
        agent_id: 'agent-tl',
        role: 'leader',
        agent_name: 'Captain',
        created_at: '2026-08-01T00:00:00Z',
      },
      {
        id: 'member-2',
        team_id: 'team-1',
        agent_id: 'agent-1',
        role: 'member',
        agent_name: 'Xiaoai',
        created_at: '2026-08-01T00:00:00Z',
      },
    ],
  };

  function renderChatSidebar(scopeTeams: TeamRead[] = [teamWithLeader]) {
    const sessions = [
      {
        id: 'session-tl',
        tenant_id: 'tenant_demo',
        agent_id: 'agent-tl',
        team_id: 'team-1',
        title: 'Team Growth Team · TL Chat',
        status: 'active',
        updated_at: '2026-08-01T00:00:00Z',
      },
      {
        id: 'session-member',
        tenant_id: 'tenant_demo',
        agent_id: 'agent-1',
        title: 'Write an announcement',
        status: 'active',
        updated_at: '2026-08-01T00:00:00Z',
      },
    ];
    return render(
      <>
        <TooltipProvider>
          <SidebarProvider>
            <AppSidebar
              variant="chat"
              sessions={sessions}
              agents={[agent, leaderAgent]}
              scopeTeams={scopeTeams}
              sessionFilter="all"
              onSessionFilterChange={() => {}}
              sessionFilterOptions={[{ value: 'all', label: 'All employees · 2' }]}
              isSessionUnread={() => false}
              onOpenSession={() => {}}
              onOpenGallery={() => {}}
              onRenameSession={() => {}}
              onDeleteSession={() => {}}
              onOpenAdmin={() => {}}
            />
          </SidebarProvider>
        </TooltipProvider>
      </>,
    );
  }

  it('renders employee sessions and team groups as different conversation types', () => {
    renderChatSidebar();

    expect(screen.getByLabelText('Group chat')).toBeTruthy();
    const groupRow = screen.getByText('Growth Team').closest('[role="button"]');
    expect(groupRow?.textContent).toContain('2 members · Team group chat');
    const employeeRow = screen.getByText('Write an announcement').closest('[role="button"]');
    expect(employeeRow?.textContent).not.toContain('Group chat');
  });

  it('keeps a group label while the team roster is still loading', () => {
    renderChatSidebar([]);

    expect(screen.getByText('Growth Team')).toBeTruthy();
    expect(screen.getByLabelText('Group chat')).toBeTruthy();
  });

  it('shows the employee name in a styled tooltip on avatar hover', async () => {
    const user = userEvent.setup();
    renderChatSidebar();

    const employeeRow = screen.getByText('Write an announcement').closest('[role="button"]');
    const avatar = employeeRow?.querySelector('span');
    expect(avatar).toBeTruthy();
    await user.hover(avatar as Element);

    const tooltip = await screen.findByRole('tooltip');
    expect(tooltip.textContent).toContain('Xiaoai');
  });
});
