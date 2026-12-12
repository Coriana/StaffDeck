// @vitest-environment jsdom

import { cleanup, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { EnterpriseAuthUser } from '@/auth';
import type {
  AgentProfileRead,
  ChannelBindingRead,
  ChannelMetaRead,
  TeamRead,
} from '@/types';

import ChannelsPage from './ChannelsPage';

const adminUser: EnterpriseAuthUser = {
  id: 'user-1',
  tenant_id: 'tenant_demo',
  username: 'admin',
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

const channelMetas: ChannelMetaRead[] = [
  { channel: 'wechat', name: 'WeChat', setup: 'qrcode', capabilities: [] },
];

const teamBinding: ChannelBindingRead = {
  id: 'binding-1',
  tenant_id: 'tenant_demo',
  agent_id: '',
  channel: 'wechat',
  status: 'active',
  connected: true,
  agents: [],
  team_id: 'team-1',
  team_name: 'Growth Team',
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

function makeFetchMock(overrides: { bindings?: unknown; teams?: unknown; agents?: unknown } = {}) {
  const bindings = overrides.bindings ?? [];
  const teams = overrides.teams ?? [team];
  const agents = overrides.agents ?? [agent];
  return vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method || 'GET';
    if (method === 'POST' && url.endsWith('/api/enterprise/channels')) {
      return jsonResponse({ ...teamBinding, id: 'binding-new' });
    }
    if (method === 'PUT' && /\/api\/enterprise\/channels\/[^/?]+/.test(url)) {
      const body = JSON.parse(String(init?.body || '{}')) as Record<string, unknown>;
      const base = Array.isArray(bindings) && bindings[0] ? bindings[0] : teamBinding;
      return jsonResponse({ ...base, ...(body.name !== undefined ? { name: body.name } : {}) });
    }
    if (url.includes('/channels/meta')) return jsonResponse(channelMetas);
    if (url.includes('/my-identity-bindings')) return jsonResponse([]);
    if (url.includes('/deliveries/days')) {
      return jsonResponse({ days: [], total_days: 0, offset: 0, limit: 7 });
    }
    if (url.includes('/conversations')) {
      return jsonResponse({ items: [], total: 0, offset: 0, limit: 20 });
    }
    if (url.includes('/api/enterprise/agents')) return jsonResponse(agents);
    if (url.includes('/api/enterprise/teams')) return jsonResponse(teams);
    if (url.includes('/api/enterprise/channels')) return jsonResponse(bindings);
    if (url.includes('/api/auth/users')) return jsonResponse([]);
    return jsonResponse({});
  });
}

function renderPage() {
  return render(
    <>
      <MemoryRouter>
        <ChannelsPage currentUser={adminUser} />
      </MemoryRouter>
    </>,
  );
}

async function openCreateDialog(user: ReturnType<typeof userEvent.setup>) {
  await user.click(screen.getAllByRole('button', { name: /Connect Channel/ })[0]);
  await user.click(await screen.findByRole('button', { name: /WeChat/ }));
  await screen.findByText('Name the Connection');
  await user.click(screen.getByRole('button', { name: 'Next' }));
  await screen.findByText('Select Binding Target');
}

function createPostBody(fetchMock: ReturnType<typeof makeFetchMock>): Record<string, unknown> {
  const call = fetchMock.mock.calls.find(
    ([input, init]) => init?.method === 'POST' && String(input).endsWith('/api/enterprise/channels'),
  );
  expect(call).toBeTruthy();
  return JSON.parse(String(call?.[1]?.body)) as Record<string, unknown>;
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe('ChannelsPage', () => {
  it('creates a binding with agent_id when the agent target is selected', async () => {
    const user = userEvent.setup();
    const fetchMock = makeFetchMock();
    vi.stubGlobal('fetch', fetchMock);

    renderPage();
    await user.click(screen.getAllByRole('button', { name: /Connect Channel/ })[0]);
    await user.click(await screen.findByRole('button', { name: /WeChat/ }));
    const nameInput = (await screen.findByLabelText('Connection Name')) as HTMLInputElement;
    expect(nameInput.value).toMatch(/^WeChat\d{12}$/);
    await user.click(screen.getByRole('button', { name: 'Next' }));
    await screen.findByText('Select Binding Target');

    await screen.findByText('Xiaoai');
    await user.click(screen.getAllByRole('radio')[0]);
    await user.click(screen.getByRole('button', { name: 'Create WeChat integration' }));

    await waitFor(() => {
      const body = createPostBody(fetchMock);
      expect(body.agent_id).toBe('agent-1');
      expect(body).not.toHaveProperty('team_id');
      expect(body.name).toMatch(/^WeChat\d{12}$/);
    });
  });

  it('sends the edited binding name when creating', async () => {
    const user = userEvent.setup();
    const fetchMock = makeFetchMock();
    vi.stubGlobal('fetch', fetchMock);

    renderPage();
    await user.click(screen.getAllByRole('button', { name: /Connect Channel/ })[0]);
    await user.click(await screen.findByRole('button', { name: /WeChat/ }));
    const nameInput = (await screen.findByLabelText('Connection Name')) as HTMLInputElement;
    await user.clear(nameInput);
    await user.type(nameInput, 'WeChat Support');
    await user.click(screen.getByRole('button', { name: 'Next' }));
    await screen.findByText('Select Binding Target');

    await screen.findByText('Xiaoai');
    await user.click(screen.getAllByRole('radio')[0]);
    await user.click(screen.getByRole('button', { name: 'Create WeChat integration' }));

    await waitFor(() => {
      const body = createPostBody(fetchMock);
      expect(body.name).toBe('WeChat Support');
    });
  });

  it('renames a binding from the detail view', async () => {
    const user = userEvent.setup();
    const namedBinding: ChannelBindingRead = {
      ...teamBinding,
      id: 'binding-1',
      channel: 'feishu',
      name: 'Feishu Support',
      team_id: null,
      team_name: null,
      my_role: 'owner',
      agents: [{ agent_id: 'agent-1', name: 'Xiaoai', is_default: true, sort_order: 0 }],
    };
    const fetchMock = makeFetchMock({ bindings: [namedBinding] });
    vi.stubGlobal('fetch', fetchMock);

    renderPage();
    expect(await screen.findByText('Feishu Support')).toBeTruthy();
    await user.click(screen.getByRole('button', { name: /Feishu Support/ }));

    await user.click(await screen.findByRole('button', { name: 'Rename' }));
    const input = (await screen.findByLabelText('Connection Name')) as HTMLInputElement;
    expect(input.value).toBe('Feishu Support');
    await user.clear(input);
    await user.type(input, 'Presales Feishu group');
    await user.click(screen.getByRole('button', { name: 'Save' }));

    await waitFor(() => {
      const call = fetchMock.mock.calls.find(
        ([requestUrl, init]) =>
          init?.method === 'PUT' &&
          String(requestUrl).includes('/api/enterprise/channels/binding-1'),
      );
      expect(call).toBeTruthy();
      expect(JSON.parse(String(call?.[1]?.body))).toEqual({
        tenant_id: 'tenant_demo',
        name: 'Presales Feishu group',
      });
    });
    expect(await screen.findByText('Presales Feishu group')).toBeTruthy();
  });

  it('renames a binding directly from the list card without entering the detail view', async () => {
    const user = userEvent.setup();
    const namedBinding: ChannelBindingRead = {
      ...teamBinding,
      id: 'binding-1',
      channel: 'feishu',
      name: 'Feishu Support',
      team_id: null,
      team_name: null,
      my_role: 'owner',
      agents: [{ agent_id: 'agent-1', name: 'Xiaoai', is_default: true, sort_order: 0 }],
    };
    const fetchMock = makeFetchMock({ bindings: [namedBinding] });
    vi.stubGlobal('fetch', fetchMock);

    renderPage();
    expect(await screen.findByText('Feishu Support')).toBeTruthy();
    await user.click(screen.getByRole('button', { name: 'Rename' }));
    const input = (await screen.findByLabelText('Connection Name')) as HTMLInputElement;
    expect(input.value).toBe('Feishu Support');
    await user.clear(input);
    await user.type(input, 'Support Feishu group');
    await user.click(screen.getByRole('button', { name: 'Save' }));

    await waitFor(() => {
      const call = fetchMock.mock.calls.find(
        ([requestUrl, init]) =>
          init?.method === 'PUT' &&
          String(requestUrl).includes('/api/enterprise/channels/binding-1'),
      );
      expect(call).toBeTruthy();
      expect(JSON.parse(String(call?.[1]?.body))).toEqual({
        tenant_id: 'tenant_demo',
        name: 'Support Feishu group',
      });
    });
    expect(await screen.findByText('Support Feishu group')).toBeTruthy();
    expect(screen.queryByText('Select Binding Target')).toBeNull();
  });

  it('creates a binding with team_id when the team target is selected', async () => {
    const user = userEvent.setup();
    const fetchMock = makeFetchMock();
    vi.stubGlobal('fetch', fetchMock);

    renderPage();
    await openCreateDialog(user);

    await user.click(screen.getByRole('button', { name: 'Teams' }));
    await screen.findByText('Growth Team');
    expect(screen.getByText('Project Lead: Xiaoai')).toBeTruthy();
    expect(screen.getByText('2 members')).toBeTruthy();
    await user.click(screen.getAllByRole('radio')[0]);
    await user.click(screen.getByRole('button', { name: 'Create WeChat integration' }));

    await waitFor(() => {
      const body = createPostBody(fetchMock);
      expect(body.team_id).toBe('team-1');
      expect(body).not.toHaveProperty('agent_id');
    });
  });

  it('shows the team as read-only in the detail of a team binding', async () => {
    const user = userEvent.setup();
    const fetchMock = makeFetchMock({ bindings: [teamBinding] });
    vi.stubGlobal('fetch', fetchMock);

    renderPage();
    expect(await screen.findByText('Team · Growth Team')).toBeTruthy();

    await user.click(screen.getByRole('button', { name: /Team · Growth Team/ }));

    const section = await screen.findByRole('region', { name: 'Dispatchable Employees' });
    expect(await within(section).findByText('Team: Growth Team (Project Lead: Xiaoai)')).toBeTruthy();
    expect(within(section).queryByRole('button', { name: 'Edit' })).toBeNull();
    expect(within(section).queryByRole('radio')).toBeNull();
  });

  it('shows an empty state with a create-team link when no team exists', async () => {
    const user = userEvent.setup();
    const fetchMock = makeFetchMock({ teams: [] });
    vi.stubGlobal('fetch', fetchMock);

    renderPage();
    await openCreateDialog(user);

    await user.click(screen.getByRole('button', { name: 'Teams' }));
    expect(await screen.findByText('No teams available')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Create a Team' })).toBeTruthy();
  });
});
