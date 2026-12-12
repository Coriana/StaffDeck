// @vitest-environment jsdom

import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { TooltipProvider } from '@/components/ui/tooltip';
import { notify } from '@/components/ui';
import { ENTERPRISE_AGENT_STORAGE_KEY } from '@/lib/agent-scope-storage';
import type { AgentProfileRead } from '@/types';

import DashboardPage from './DashboardPage';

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

function jsonResponse(body: unknown): Response {
  return {
    ok: true,
    status: 200,
    statusText: 'OK',
    text: async () => JSON.stringify(body ?? {}),
  } as Response;
}

beforeEach(() => {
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
});

it('lets the twin owner refresh the saved sources and review the profile before syncing', async () => {
  const owner = { id: 'user-1', tenant_id: 'tenant_demo', username: 'demo', role: 'member' as const };
  const link = 'https://example.feishu.cn/wiki/Abc12345';
  const sources = [{ kind: 'feishu', title: 'Handoff guide', url: link, revision: '1' }];
  const twin = {
    ...agent,
    metadata: { owner_user_id: owner.id, personal_twin: true, personal_twin_learning: { sources } },
  };
  window.localStorage.setItem(ENTERPRISE_AGENT_STORAGE_KEY, twin.id);
  const saves: unknown[] = [];
  const preparations: unknown[] = [];
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url.includes('/api/enterprise/agents?')) return jsonResponse([twin]);
    if (url.includes('/personal-twin/feishu?')) return jsonResponse({
      connected: true, can_connect: true, name: 'Demo',
      cloud: { enabled: true, documents: { [link]: { revision: '2', available: true } } },
    });
    if (url.endsWith(`/personal-twin/prepare?agent_id=${twin.id}`)) {
      const preparation = JSON.parse(String(init?.body));
      preparations.push(preparation);
      return jsonResponse({
        profile: { focus: 'Take over deployment', habits: 'List risks first', review_with_owner: '' },
        workflows: [],
        skills: [],
        sources,
        based_on: twin.updated_at,
        auto_sync_cloud: preparation.auto_sync_cloud,
      });
    }
    if (url.endsWith(`/agents/${twin.id}/personal-twin/sync`) && init?.method === 'PUT') {
      const saved = JSON.parse(String(init.body));
      saves.push(saved);
      return jsonResponse(twin);
    }
    if (url.includes('/work-record')) return jsonResponse({ events: [] });
    return jsonResponse([]);
  }));
  render(<><TooltipProvider><MemoryRouter>
    <DashboardPage currentUser={owner} />
  </MemoryRouter></TooltipProvider></>);
  fireEvent.click(await screen.findByRole('button', { name: 'Sync my twin' }));
  expect(screen.getByText('Handoff guide')).toBeTruthy();
  expect(await screen.findByText('Updated in Feishu')).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: 'Read work materials' }));
  const habits = await screen.findByLabelText<HTMLTextAreaElement>('Working and communication habits');
  expect(habits.value).toBe('List risks first');
  expect(preparations).toEqual([{
    tenant_id: twin.tenant_id, files: [], feishu_urls: [link],
    retained_local_titles: [], auto_sync_cloud: true, locale: 'en-US',
  }]);
  expect(saves).toEqual([]);
  fireEvent.change(habits, { target: { value: 'List risks first, then name the owner.' } });
  fireEvent.click(screen.getByRole('button', { name: 'Apply sync' }));
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  expect(saves).toEqual([{
    tenant_id: twin.tenant_id,
    draft: {
      profile: { focus: 'Take over deployment', habits: 'List risks first, then name the owner.', review_with_owner: '' },
      workflows: [], skills: [], sources, based_on: twin.updated_at, auto_sync_cloud: true,
    },
  }]);
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  window.localStorage.clear();
});

describe('DashboardPage team scope compatibility', () => {
  const mount = () => render(<><TooltipProvider><MemoryRouter>
    <DashboardPage currentUser={{ id: 'user-1', tenant_id: 'tenant_demo', username: 'demo', role: 'admin' }} isAdmin />
  </MemoryRouter></TooltipProvider></>);

  it('saves suggested and typed multiword tags as separate profile entries', async () => {
    window.localStorage.setItem(ENTERPRISE_AGENT_STORAGE_KEY, agent.id);
    const saves: unknown[] = [];
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.includes('/api/enterprise/agents?')) return jsonResponse([agent]);
      if (url.endsWith(`/agents/${agent.id}`) && init?.method === 'PUT') {
        const update = JSON.parse(String(init.body));
        saves.push(update.metadata);
        return jsonResponse({ ...agent, ...update });
      }
      if (url.includes('/work-record')) return jsonResponse({ events: [] });
      return jsonResponse([]);
    }));
    mount();
    fireEvent.click(await screen.findByRole('button', { name: 'Edit profile' }));
    fireEvent.click(await screen.findByRole('button', { name: '+ Expense Verification' }));
    const field = screen.getByRole('textbox', { name: 'Focus Areas' });
    fireEvent.change(field, { target: { value: 'Receipt review, Budget checks' } });
    fireEvent.keyDown(field, { key: 'Enter' });
    fireEvent.click(screen.getByRole('button', { name: 'Remove Receipt review' }));
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(saves).toMatchObject([{
      expertise_tags: ['Expense Verification', 'Budget checks'],
      role_name: '',
    }]));
  });

  it('renders successful panels while another fails or remains pending, then retries', async () => {
    window.localStorage.setItem(ENTERPRISE_AGENT_STORAGE_KEY, agent.id);
    let attempts = 0;
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes('/api/enterprise/agents?')) return jsonResponse([agent]);
      if (url.includes('/knowledge-bases?')) {
        if (++attempts === 1) throw new Error('Knowledge unavailable');
        return jsonResponse([]);
      }
      if (url.includes('/general-skills?')) return new Promise<Response>(() => {});
      if (url.includes('/skills?')) return jsonResponse([{ id: 's', name: 'Available SOP', status: 'published' }]);
      if (url.includes('/work-record')) return jsonResponse({ events: [] });
      return jsonResponse([]);
    }));
    const view = mount();
    const panel = (name: string) => view.container.querySelector(`[data-panel="${name}"]`);
    await waitFor(() => expect(panel('skills')?.getAttribute('data-state')).toBe('ready'));
    expect(panel('skills')?.textContent).toContain('Available SOP');
    expect(panel('generalSkills')?.getAttribute('data-state')).toBe('loading');
    expect(panel('knowledge')?.getAttribute('data-state')).toBe('error');
    expect(panel('knowledge')?.textContent).toContain('—');
    expect(panel('knowledge')?.textContent).not.toContain('No knowledge bases');
    await act(async () => { screen.getByRole('button', { name: 'Reload' }).click(); });
    await waitFor(() => expect(panel('knowledge')?.getAttribute('data-state')).toBe('ready'));
    expect(attempts).toBe(2);
  });

  it('waits for the roster before sending resource requests with a remembered employee id', async () => {
    window.localStorage.setItem(ENTERPRISE_AGENT_STORAGE_KEY, 'agent-old-assembly');
    let resolveRoster!: (value: Response) => void;
    const roster = new Promise<Response>((resolve) => { resolveRoster = resolve; });
    const urls: string[] = [];
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      urls.push(url);
      if (url.includes('/api/enterprise/agents?')) return roster;
      if (url.includes('/work-record')) return jsonResponse({ events: [] });
      if (url.includes('/feedback/summary')) return jsonResponse({ total_feedback: 0, up_count: 0, down_count: 0, bucket_counts: [] });
      return jsonResponse([]);
    }));
    mount();
    expect(urls.some((url) => url.includes('agent_id='))).toBe(false);
    await act(async () => { resolveRoster(jsonResponse([agent])); });
    await waitFor(() => expect(urls.some((url) => url.includes('agent_id=agent-1'))).toBe(true));
    expect(urls.some((url) => url.includes('agent-old-assembly'))).toBe(false);
    expect(window.localStorage.getItem(ENTERPRISE_AGENT_STORAGE_KEY)).toBe('agent-1');
  });

  it('does not show an obsolete request error after leaving the management page', async () => {
    window.localStorage.setItem(ENTERPRISE_AGENT_STORAGE_KEY, agent.id);
    const toast = vi.spyOn(notify, 'error');
    let rejectResource!: (reason: Error) => void;
    const resource = new Promise<Response>((_, reject) => { rejectResource = reject; });
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes('/api/enterprise/agents?')) return jsonResponse([agent]);
      if (url.includes('/skills?')) return resource;
      if (url.includes('/work-record')) return jsonResponse({ events: [] });
      return jsonResponse([]);
    });
    vi.stubGlobal('fetch', fetchMock);
    const view = mount();
    await waitFor(() => expect(fetchMock.mock.calls.some(([url]) => String(url).includes('/skills?'))).toBe(true));
    view.unmount();
    await act(async () => { rejectResource(new Error('Agent not found')); });
    expect(toast).not.toHaveBeenCalled();
  });

  it('cancels obsolete work-record feedback while the next employee roster is still loading', async () => {
    window.localStorage.setItem(ENTERPRISE_AGENT_STORAGE_KEY, agent.id);
    const toast = vi.spyOn(notify, 'error');
    let rejectOld!: (reason: Error) => void;
    const oldRecord = new Promise<Response>((_, reject) => { rejectOld = reject; });
    let resolveRoster!: (value: Response) => void;
    const nextRoster = new Promise<Response>((resolve) => { resolveRoster = resolve; });
    let rosterCalls = 0;
    const urls: string[] = [];
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      urls.push(url);
      if (url.includes('/api/enterprise/agents?')) return ++rosterCalls === 1 ? jsonResponse([agent]) : nextRoster;
      if (url.includes('/agents/agent-1/work-record')) return oldRecord;
      if (url.includes('/work-record')) return jsonResponse({ events: [] });
      if (url.includes('/feedback/summary')) return jsonResponse({ total_feedback: 0, up_count: 0, down_count: 0, bucket_counts: [] });
      return jsonResponse([]);
    }));
    mount();
    await waitFor(() => expect(urls.some((url) => url.includes('/agents/agent-1/work-record'))).toBe(true));
    await act(async () => {
      window.localStorage.setItem(ENTERPRISE_AGENT_STORAGE_KEY, 'agent-2');
      window.dispatchEvent(new CustomEvent('ultrarag-enterprise-agent-scope-change', { detail: { agentId: 'agent-2' } }));
    });
    expect(urls.some((url) => url.includes('/agents/agent-2/work-record'))).toBe(false);
    await act(async () => { rejectOld(new Error('Internal Server Error')); });
    expect(toast).not.toHaveBeenCalled();
    await act(async () => { resolveRoster(jsonResponse([{ ...agent, id: 'agent-2', name: 'New employee' }])); });
    await waitFor(() => expect(urls.some((url) => url.includes('/agents/agent-2/work-record'))).toBe(true));
  });

  it('still shows genuine resource failures for the active validated employee', async () => {
    window.localStorage.setItem(ENTERPRISE_AGENT_STORAGE_KEY, agent.id);
    const toast = vi.spyOn(notify, 'error');
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes('/api/enterprise/agents?')) return jsonResponse([agent]);
      if (url.includes('/skills?')) throw new Error('Permission denied');
      if (url.includes('/work-record')) return jsonResponse({ events: [] });
      return jsonResponse([]);
    }));
    mount();
    await waitFor(() => expect(toast).toHaveBeenCalledWith('Permission denied'));
  });

  it('never sends the team scope as an agent_id query param', async () => {
    window.localStorage.setItem(ENTERPRISE_AGENT_STORAGE_KEY, 'team:team-1');
    const fetchedUrls: string[] = [];
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      fetchedUrls.push(url);
      if (url.includes('/work-record')) {
        return jsonResponse({ reply_stats: { total: 0, today: 0, by_day: {} }, events: [] });
      }
      if (url.includes('/evolution/proposals')) return jsonResponse([]);
      if (url.includes('/api/enterprise/agents')) return jsonResponse([agent]);
      if (url.includes('/api/enterprise/feedback/summary')) {
        return jsonResponse({ total_feedback: 0, up_count: 0, down_count: 0, bucket_counts: [] });
      }
      return jsonResponse([]);
    }));

    render(
      <>
        <TooltipProvider>
          <MemoryRouter>
            <DashboardPage
              currentUser={{ id: 'user-1', tenant_id: 'tenant_demo', username: 'demo', role: 'admin' }}
              isAdmin
            />
          </MemoryRouter>
        </TooltipProvider>
      </>,
    );

    expect((await screen.findByText(agent.name)).textContent).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Sync my twin' })).toBeNull();
    await waitFor(() => expect(fetchedUrls.length).toBeGreaterThan(0));
    fetchedUrls.forEach((url) => {
      expect(url).not.toContain('agent_id=team');
      expect(url).not.toContain('team%3A');
      expect(url).not.toContain('/agents/team');
    });
  });
});
