// @vitest-environment jsdom

import { cleanup, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { ENTERPRISE_AGENT_STORAGE_KEY } from '@/lib/agent-scope-storage';
import type { AgentProfileRead, TeamRead } from '@/types';

import App from './App';

const AUTH_STORAGE_KEY = 'ultrarag_auth';

const authUser = {
  id: 'user-1',
  tenant_id: 'tenant_demo',
  username: 'demo',
  role: 'admin',
};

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

function jsonResponse(body: unknown): Response {
  return {
    ok: true,
    status: 200,
    statusText: 'OK',
    text: async () => JSON.stringify(body ?? {}),
  } as Response;
}

// Supply a model so the chat page does not open the setup wizard in jsdom.
const modelConfig = {
  id: 'model-1',
  tenant_id: 'tenant_demo',
  name: 'Default Model',
  provider: 'openai',
  api_protocol: 'openai_chat_completions',
  api_key_masked: 'sk-***',
  model: 'gpt-test',
  temperature: 0.7,
  max_output_tokens: 1024,
  extra_body: {},
  protocol_options: {},
  legacy_unmapped_options: {},
  trust_status: 'verified',
  verification_attempt_status: 'idle',
  config_revision: 1,
  security_revision: 1,
  is_default: true,
  enabled: true,
};

function stubAppFetch(employees = [agent]) {
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = (init?.method || 'GET').toUpperCase();
    if (method === 'POST' && url.includes('/tl/session')) {
      return jsonResponse({ session_id: 'session-tl-1' });
    }
    if (url.includes('/api/auth/me')) return jsonResponse(authUser);
    if (url.includes('/work-record?')) return jsonResponse({ events: [] });
    if (url.includes('/api/enterprise/agents')) return jsonResponse(employees);
    if (/\/api\/enterprise\/teams\/team-1\/(tasks|blackboard|events)/.test(url)) {
      return jsonResponse([]);
    }
    if (url.includes('/api/enterprise/teams/team-1')) return jsonResponse(team);
    if (url.includes('/api/enterprise/teams')) return jsonResponse([team]);
    if (url.includes('/api/enterprise/model-configs')) return jsonResponse([modelConfig]);
    if (url.includes('/api/chat/')) return jsonResponse([]);
    if (url.includes('/api/enterprise/')) return jsonResponse([]);
    return jsonResponse({});
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function stubBrowserApis() {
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

beforeEach(() => {
  stubBrowserApis();
  window.localStorage.setItem(AUTH_STORAGE_KEY, JSON.stringify({ token: 'token-1', user: authUser }));
  window.localStorage.setItem('staffdeck_onboarding_guide_seen', '1');
  window.localStorage.setItem('staffdeck_quick_start_guide_seen', '1');
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  window.localStorage.clear();
  window.history.pushState({}, '', '/');
});

describe('App personal twin creation', () => {
  it('opens the existing owned twin in place of showing a second creation form', async () => {
    const personalTwin = {
      ...agent,
      id: 'personal-twin',
      name: 'My handoff twin',
      metadata: { personal_twin: true, owner_user_id: authUser.id },
    };
    const fetchMock = stubAppFetch([agent, personalTwin]);
    window.localStorage.setItem(ENTERPRISE_AGENT_STORAGE_KEY, agent.id);
    window.history.pushState({}, '', '/enterprise/agents');
    const user = userEvent.setup();
    render(<><App /></>);

    await user.click(await screen.findByRole('button', { name: /Create New Employee/ }));
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Personal Twin' }));
    const dialog = screen.getByRole('dialog', { name: 'Personal Twin' });
    expect(within(dialog).getByRole('heading', { name: personalTwin.name })).toBeTruthy();
    expect(within(dialog).queryByRole('button', { name: 'Read work materials' })).toBeNull();
    await user.click(within(dialog).getByRole('button', { name: 'Open my twin' }));
    await waitFor(() => expect(window.location.pathname).toBe('/enterprise/dashboard'));
    expect(window.localStorage.getItem(ENTERPRISE_AGENT_STORAGE_KEY)).toBe(personalTwin.id);
    expect(fetchMock.mock.calls.some(([url]) => String(url).includes('/personal-twin/prepare'))).toBe(false);
  });

  it('still offers creation if the account only has someone else’s shared twin', async () => {
    stubAppFetch([agent, {
      ...agent,
      id: 'shared-twin',
      metadata: { personal_twin: true, owner_user_id: 'someone-else' },
    }]);
    window.localStorage.setItem(ENTERPRISE_AGENT_STORAGE_KEY, agent.id);
    window.history.pushState({}, '', '/enterprise/agents');
    const user = userEvent.setup();
    render(<><App /></>);

    await user.click(await screen.findByRole('button', { name: /Create New Employee/ }));
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Personal Twin' }));
    const dialog = await screen.findByRole('dialog', { name: 'Create a personal twin' });
    expect(within(dialog).getByRole('button', { name: 'Add files' })).toBeTruthy();
    expect(within(dialog).queryByRole('button', { name: 'Open my twin' })).toBeNull();
  });
});

describe('App team scope selection', () => {
  it('does not load the hidden SOP editor on an unrelated page', async () => {
    const fetchMock = stubAppFetch();
    window.localStorage.setItem(ENTERPRISE_AGENT_STORAGE_KEY, 'agent-1');
    window.history.pushState({}, '', '/enterprise/agents');
    const view = render(<><App /></>);
    await screen.findByLabelText('Switch current employee');
    expect(view.container.querySelector('.persistent-distill')).toBeNull();
    expect(fetchMock.mock.calls.some(([url]) => String(url).includes('/api/auth/users'))).toBe(false);
  });
  it('opens the team group in the chat app when a team is selected', async () => {
    const user = userEvent.setup();
    const fetchMock = stubAppFetch();
    window.localStorage.setItem(ENTERPRISE_AGENT_STORAGE_KEY, 'agent-1');
    window.history.pushState({}, '', '/enterprise/agents');
    render(<><App /></>);

    const switcher = await screen.findByLabelText('Switch current employee');
    await user.click(switcher);
    const menu = await screen.findByRole('menu');
    const teamItem = within(menu)
      .getAllByRole('menuitem')
      .find((item) => item.textContent?.includes('Growth Team'));
    expect(teamItem).toBeTruthy();
    await user.click(teamItem!);

    await waitFor(() => {
      expect(window.location.pathname).toBe('/workspace/chat/session-tl-1');
    });
    const postCall = fetchMock.mock.calls.find(([, init]) => (
      (init?.method || '').toUpperCase() === 'POST'
    ));
    expect(String(postCall?.[0])).toContain('/api/enterprise/teams/team-1/tl/session');
    expect(window.localStorage.getItem(ENTERPRISE_AGENT_STORAGE_KEY)).toBe('team:team-1');
  });

  it('keeps a preset team scope instead of resetting it to an employee on agents load', async () => {
    stubAppFetch();
    window.localStorage.setItem(ENTERPRISE_AGENT_STORAGE_KEY, 'team:team-1');
    window.history.pushState({}, '', '/enterprise/agents');
    render(<><App /></>);

    const switcher = await screen.findByLabelText('Switch current employee');
    await waitFor(() => {
      expect(switcher.textContent).toContain('Current Team');
      expect(switcher.textContent).toContain('Growth Team');
    });
    expect(window.localStorage.getItem(ENTERPRISE_AGENT_STORAGE_KEY)).toBe('team:team-1');
  });
});
