// @vitest-environment jsdom

import { cleanup, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { AgentProfileRead, ChatMessage, TeamConversationRead, TeamRead } from '@/types';

import TeamCollaborationPanel, {
  collaborationQuestion,
  mergeTeamChatTimeline,
} from './TeamCollaborationPanel';

const agents: AgentProfileRead[] = [
  {
    id: 'agent-leader',
    tenant_id: 'tenant_demo',
    name: 'HR',
    is_overall: false,
    status: 'active',
    metadata: { employee_profile: { avatar_text: 'H', avatar_preset: 'ops-grid' } },
    resources: [],
    created_at: '2026-08-15T00:00:00Z',
    updated_at: '2026-08-15T00:00:00Z',
  },
  {
    id: 'agent-admin',
    tenant_id: 'tenant_demo',
    name: 'Administration',
    is_overall: false,
    status: 'active',
    metadata: { employee_profile: { avatar_text: 'A', avatar_preset: 'after-sales-seal' } },
    resources: [],
    created_at: '2026-08-15T00:00:00Z',
    updated_at: '2026-08-15T00:00:00Z',
  },
];

const team: TeamRead = {
  id: 'team-1',
  tenant_id: 'tenant_demo',
  name: 'Operations Team',
  owner_user_id: 'user-1',
  config: {},
  status: 'active',
  members: [
    {
      id: 'member-leader',
      team_id: 'team-1',
      agent_id: 'agent-leader',
      agent_name: 'HR',
      role: 'leader',
      created_at: '2026-08-15T00:00:00Z',
    },
    {
      id: 'member-admin',
      team_id: 'team-1',
      agent_id: 'agent-admin',
      agent_name: 'Administration',
      role: 'member',
      created_at: '2026-08-15T00:00:00Z',
    },
  ],
  created_at: '2026-08-15T00:00:00Z',
  updated_at: '2026-08-15T00:00:00Z',
};

function jsonResponse(body: unknown): Response {
  return {
    ok: true,
    status: 200,
    statusText: 'OK',
    text: async () => JSON.stringify(body),
  } as Response;
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe('TeamCollaborationPanel', () => {
  it('renders leader mentions and expands only the member reply inline', async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes('/stream')) {
        return jsonResponse({
          status: 'completed',
          content: 'The quarterly report is ready.',
          updated_at: '2026-08-15T00:01:00Z',
        });
      }
      if (url.includes('/messages')) {
        return jsonResponse([
          {
            id: 'message-1',
            role: 'user',
            content: 'You are a member of the Operations Team. Complete this team task. Task title: Quarterly report',
            created_at: '2026-08-15T00:00:00Z',
          },
          {
            id: 'message-2',
            role: 'assistant',
            content: 'The quarterly report is ready.',
            created_at: '2026-08-15T00:01:00Z',
          },
        ]);
      }
      return jsonResponse({
        team_id: team.id,
        team_name: team.name,
        tl: { agent_id: 'agent-leader', agent_name: 'HR', session_id: 'session-group' },
        conversations: [
          {
            session_id: 'session-task',
            kind: 'member_task',
            agent_id: 'agent-admin',
            agent_name: 'Administration',
            task_id: 'task-1',
            title: 'Team task: Quarterly report',
            preview: 'The quarterly report is ready.',
            created_at: '2026-08-15T00:00:30Z',
            updated_at: '2026-08-15T00:01:00Z',
          },
        ],
      });
    });
    vi.stubGlobal('fetch', fetchMock);
    const user = userEvent.setup();

    render(<TeamCollaborationPanel team={team} agents={agents} />);

    expect(await screen.findByText('@Administration')).toBeTruthy();
    expect(screen.getByText(', please handle "Quarterly report"')).toBeTruthy();
    expect(screen.getByText('Project Lead')).toBeTruthy();
    expect(screen.getAllByLabelText(/employee avatar/).length).toBe(2);
    expect(screen.getByText('Administration replied: The quarterly report is ready.')).toBeTruthy();

    const reply = screen.getByRole('button', { name: 'Expand Administration\'s reply' });
    expect(reply.getAttribute('aria-expanded')).toBe('false');

    await user.click(reply);

    expect(await screen.findByRole('button', { name: 'Collapse Administration\'s reply' })).toBeTruthy();
    expect(screen.getAllByText('The quarterly report is ready.').length).toBe(1);
    expect(screen.queryByText(/You are a member of the team/)).toBeNull();
    expect(fetchMock).toHaveBeenCalledWith(
      expect.stringContaining('/session-task/messages'),
      expect.any(Object),
    );
  });

  it('formats collaboration as a direct mention from the project leader', () => {
    expect(collaborationQuestion({
      session_id: 'session-task',
      kind: 'member_task',
      agent_id: 'agent-admin',
      agent_name: 'Administration',
      task_id: 'task-1',
      title: 'Team task: Quarterly report',
      preview: '',
      created_at: '2026-08-15T00:00:30Z',
      updated_at: '2026-08-15T00:01:00Z',
    })).toBe('@Administration, please handle "Quarterly report"');
  });

  it('lets the user answer a member question and resume the same team task', async () => {
    const fetchMock = vi.fn(async () => jsonResponse({ status: 'rework' }));
    vi.stubGlobal('fetch', fetchMock);
    const user = userEvent.setup();
    const conversation: TeamConversationRead = {
      session_id: 'session-needs-input',
      kind: 'member_task',
      agent_id: 'agent-admin',
      agent_name: 'Administration',
      task_id: 'task-purchase',
      task_status: 'escalated',
      needs_input: true,
      pending_question: 'Please provide the employee ID and item list.',
      title: 'Team task: Purchase items',
      preview: 'Please provide the employee ID and item list.',
      created_at: '2026-08-15T00:00:30Z',
      updated_at: '2026-08-15T00:01:00Z',
    };

    render(
      <TeamCollaborationPanel team={team} agents={agents} conversation={conversation} />,
    );

    expect(screen.getByText('Administration needs more information')).toBeTruthy();
    expect(screen.getByText('Please provide the employee ID and item list.')).toBeTruthy();
    const answer = screen.getByRole('textbox', { name: 'Answer Administration\'s follow-up question' });
    await user.type(answer, 'Employee ID 001. Two packs of A4 paper are needed.');
    await user.click(screen.getByRole('button', { name: 'Provide details and continue' }));

    expect(await screen.findByText('Information sent. The task is continuing.')).toBeTruthy();
    expect(fetchMock).toHaveBeenCalledWith(
      '/api/enterprise/teams/team-1/tasks/task-purchase/resume',
      expect.objectContaining({
        method: 'POST',
        body: JSON.stringify({
          tenant_id: 'tenant_demo',
          answer: 'Employee ID 001. Two packs of A4 paper are needed.',
        }),
      }),
    );
  });

  it('shows incremental member output while an expanded reply is running', async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes('/stream')) {
        return jsonResponse({
          status: 'running',
          content: 'Organizing the purchase list',
          phase: 'Generating reply',
          updated_at: '2026-08-15T00:01:00Z',
        });
      }
      if (url.includes('/messages')) return jsonResponse([]);
      return jsonResponse({});
    });
    vi.stubGlobal('fetch', fetchMock);
    const user = userEvent.setup();
    const conversation: TeamConversationRead = {
      session_id: 'session-running-task',
      kind: 'member_task',
      agent_id: 'agent-admin',
      agent_name: 'Administration',
      task_id: 'task-running',
      task_status: 'in_progress',
      title: 'Team task: Organize purchase list',
      preview: '',
      created_at: '2026-08-15T00:00:30Z',
      updated_at: '2026-08-15T00:01:00Z',
    };

    render(
      <TeamCollaborationPanel team={team} agents={agents} conversation={conversation} />,
    );
    await user.click(screen.getByRole('button', { name: 'Expand Administration\'s reply' }));

    expect(await screen.findByText('Organizing the purchase list')).toBeTruthy();
    expect(fetchMock).toHaveBeenCalledWith(
      expect.stringContaining('/session-running-task/stream'),
      expect.any(Object),
    );
  });

  it('reuses standalone Markdown, citations, and artifact cards for member replies', async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes('/stream')) {
        return jsonResponse({
          status: 'completed',
          content: '## Policy conclusion\n\nSee the policy [1].\n\n```json\n{"blackboard_suggestions": []}\n```',
          updated_at: '2026-08-15T00:01:00Z',
        });
      }
      if (url.includes('/messages')) {
        return jsonResponse([
          {
            id: 'message-structured',
            role: 'assistant',
            content: '## Policy conclusion\n\nSee the policy [1].',
            metadata: {
              knowledge_citations: [
                { id: '1', label: '1', title: 'Reimbursement policy', excerpt: 'Policy text' },
              ],
              harness_artifacts: [
                {
                  type: 'workspace_file',
                  task_frame_id: 'frame-1',
                  path: 'results/policy.md',
                },
              ],
            },
            created_at: '2026-08-15T00:01:00Z',
          },
        ]);
      }
      return jsonResponse({});
    });
    vi.stubGlobal('fetch', fetchMock);
    const user = userEvent.setup();
    const onOpenCitation = vi.fn();
    const conversation: TeamConversationRead = {
      session_id: 'session-structured',
      kind: 'member_task',
      agent_id: 'agent-admin',
      agent_name: 'Administration',
      task_id: 'task-structured',
      task_status: 'done',
      title: 'Team task:Organize policies',
      preview: 'See the policy.',
      created_at: '2026-08-15T00:00:30Z',
      updated_at: '2026-08-15T00:01:00Z',
    };

    render(
      <TeamCollaborationPanel
        team={team}
        agents={agents}
        conversation={conversation}
        onOpenCitation={onOpenCitation}
      />,
    );
    await user.click(screen.getByRole('button', { name: 'Expand Administration\'s reply' }));

    expect(await screen.findByRole('heading', { name: 'Policy conclusion' })).toBeTruthy();
    expect(screen.getByRole('button', { name: /Reimbursement policy/ })).toBeTruthy();
    expect(screen.getByRole('button', { name: /Download file policy.md/ })).toBeTruthy();
    expect(screen.queryByText(/blackboard_suggestions/)).toBeNull();

    await user.click(screen.getByRole('button', { name: /Reimbursement policy/ }));
    expect(onOpenCitation).toHaveBeenCalledWith(
      expect.objectContaining({ id: '1', title: 'Reimbursement policy' }),
    );
  });

  it('externalizes each member safe execution record in the collaboration card', async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes('/trace')) {
        return jsonResponse([
          {
            turn_id: 'turn-member-1',
            started_at: '2026-08-15T00:00:40Z',
            completed_at: '2026-08-15T00:01:00Z',
            lines: [
              {
                id: 'line-plan',
                kind: 'decision',
                text: 'Split retrieval and policy comparison',
                state: 'completed',
              },
              {
                id: 'line-tool',
                kind: 'tool',
                text: 'Searched the policy knowledge base',
                detail: 'Returned 3 citable results',
                state: 'completed',
              },
            ],
          },
        ]);
      }
      if (url.includes('/stream')) {
        return jsonResponse({
          status: 'completed',
          content: 'Policy comparison complete.',
          updated_at: '2026-08-15T00:01:00Z',
        });
      }
      if (url.includes('/messages')) {
        return jsonResponse([
          {
            id: 'message-traced',
            role: 'assistant',
            content: 'Policy comparison complete.',
            created_at: '2026-08-15T00:01:00Z',
          },
        ]);
      }
      return jsonResponse({});
    });
    vi.stubGlobal('fetch', fetchMock);
    const user = userEvent.setup();
    const conversation: TeamConversationRead = {
      session_id: 'session-traced',
      kind: 'member_task',
      agent_id: 'agent-admin',
      agent_name: 'Administration',
      task_id: 'task-traced',
      task_status: 'done',
      title: 'Team task:Compare policies',
      preview: 'Policy comparison complete.',
      created_at: '2026-08-15T00:00:30Z',
      updated_at: '2026-08-15T00:01:00Z',
    };

    render(
      <>
        <TeamCollaborationPanel team={team} agents={agents} conversation={conversation} />
      </>,
    );
    await user.click(screen.getByRole('button', { name: 'Expand Administration\'s reply' }));

    const record = await screen.findByRole('button', { name: /Execution Record/ });
    await user.click(record);
    expect(screen.getByText('Split retrieval and policy comparison')).toBeTruthy();
    expect(screen.getByText('Searched the policy knowledge base')).toBeTruthy();
    expect(screen.getByText('Returned 3 citable results')).toBeTruthy();
    expect(fetchMock).toHaveBeenCalledWith(
      expect.stringContaining('/session-traced/trace'),
      expect.any(Object),
    );
  });

  it('inserts collaboration exchanges at their original position in the chat timeline', () => {
    const messages: ChatMessage[] = [
      { id: 'm1', role: 'user', content: 'Start', created_at: '2026-08-15T00:00:00Z' },
      { id: 'm2', role: 'assistant', content: 'End', created_at: '2026-08-15T00:10:00Z' },
    ];
    const conversations: TeamConversationRead[] = [
      {
        session_id: 'late',
        kind: 'member_task',
        agent_id: 'agent-admin',
        agent_name: 'Administration',
        title: 'Team task: Follow-up task',
        preview: 'Complete',
        created_at: '2026-08-15T00:11:00Z',
        updated_at: '2026-08-15T00:12:00Z',
      },
      {
        session_id: 'middle',
        kind: 'member_task',
        agent_id: 'agent-admin',
        agent_name: 'Administration',
        title: 'Team task: Intermediate task',
        preview: 'Complete',
        created_at: '2026-08-15T00:05:00Z',
        updated_at: '2026-08-15T00:06:00Z',
      },
    ];

    expect(mergeTeamChatTimeline(messages, conversations).map((entry) => (
      entry.kind === 'message' ? entry.message.id : entry.conversation.session_id
    ))).toEqual(['m1', 'middle', 'm2', 'late']);
  });
});
