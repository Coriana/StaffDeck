import { describe, expect, it } from 'vitest';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

import type { ChatMessage } from '@/types';

import {
  STREAM_TERMINAL_EVENTS,
  MarkdownMessage,
  canRateMessage,
  harnessEventTraceLine,
  harnessWorkspaceArtifacts,
  knowledgeCitations,
  messageAttachments,
  normalizePersistedTraceLine,
  renderInlineMarkdown,
  reduceReplyText,
  scheduledDraftForMessage,
  shouldDeferPersistedEventToLiveStream,
  stripTrailingCitationSummary,
} from './chatHelpers';

function message(patch: Partial<ChatMessage> = {}): ChatMessage {
  return {
    id: 'msg-assistant-1',
    role: 'assistant',
    content: 'Answer [1] and [2]',
    created_at: '2026-07-27T00:00:00Z',
    metadata: {},
    ...patch,
  };
}

describe('chat history consumer contract', () => {
  it('pairs engine results by call ID and preserves failures and timing', () => {
    const started = harnessEventTraceLine('harness_action_created', {
      task_frame_id: 'f', iteration: 1, call_id: 'call-one', action: 'tool', tool_name: '',
    });
    const result = harnessEventTraceLine('harness_tool_result', {
      task_frame_id: 'f', call_id: 'call-one', is_error: true, success: false, duration_ms: 25,
      arguments: { kind: 'all' }, result: 'Error: unknown tool ""',
      error: { code: 'UNKNOWN_TOOL', message: 'Error: unknown tool ""' },
    });
    expect(result?.id).toBe(started?.id);
    expect(result?.state).toBe('failed');
    expect(result?.detail).toContain('UNKNOWN_TOOL');
    expect(result?.detail).toContain('0.03 s');
    expect(result?.output).toContain('unknown tool');
  });
  it('replaces a pending capability attempt with its actual rejection reason', () => {
    const started = harnessEventTraceLine('harness_action_created', {
      task_frame_id: 'quota', iteration: 2, action: 'tool', tool_name: 'compute_quota',
    });
    const failed = harnessEventTraceLine('harness_action_failed', {
      task_frame_id: 'quota', iteration: 2, tool_name: 'compute_quota', executed: false,
      error: { code: 'TOOL_NOT_AVAILABLE', message: 'Capability not expanded yet' },
    });
    expect(failed?.id).toBe(started?.id);
    expect(failed?.state).toBe('failed');
    expect(failed?.detail).toContain('Capability not expanded yet');
    const recovered = harnessEventTraceLine('harness_action_failed', {
      task_frame_id: 'quota', iteration: 2, tool_name: 'compute_quota',
      error: { code: 'CAPABILITY_SCHEMA_LOADED', message: 'Use real parameters' },
    });
    expect(recovered?.text).toContain('awaiting corrected arguments');
    expect(recovered?.state).toBe('completed');
  });
  it('preserves repeated deltas and applies final replacements consistently during replay', () => {
    const events = [
      ['stream_delta', 'Ha'], ['stream_delta', 'Ha'], ['stream_delta', 'HaHa!'],
      ['stream_replace', 'Hello'], ['stream_delta', 'Hello'],
      ['assistant_message_created', 'Final body'], ['stream_end', ''],
    ];
    const states: string[] = [];
    let text = '';
    events.forEach(([event, piece]) => {
      text = reduceReplyText(text, event, piece);
      states.push(text);
    });
    expect(states).toEqual(['Ha', 'HaHa', 'HaHaHaHa!', 'Hello', 'HelloHello', 'Final body', 'Final body']);
  });
  it('normalizes persisted completion labels without rewriting business tool traces', () => {
    const oldControl = { id: 'old', kind: 'tool' as const,
      text: 'Call capability mcp__staffdeck__finish_task', state: 'completed' as const };
    expect(normalizePersistedTraceLine(oldControl)).toMatchObject({
      id: 'old', kind: 'decision', text: 'Submit step result', state: 'completed',
    });
    const business = { ...oldControl, text: 'Call capability general_skill.weather' };
    expect(normalizePersistedTraceLine(business)).toBe(business);
  });

  it('keeps inline citations but removes duplicate trailing citation summaries', () => {
    const content = [
      'See the employee handbook for leave[1], see the administration manual for supplies[5].',
      '',
      '## References',
      '',
      '- [1] HR-Employee Handbook and Leave Policy: Personal leave',
      '- [5] Administration-Office Services Manual: Request Office Supplies',
      '',
      'References:[1] [5]',
    ].join('\n');

    expect(stripTrailingCitationSummary(content)).toBe(
      'See the employee handbook for leave[1], see the administration manual for supplies[5].',
    );
  });

  it('removes a trailing citation-label footer without changing the answer', () => {
    expect(stripTrailingCitationSummary('Keep citation[1].\n\nReference materials:[1] [2]')).toBe(
      'Keep citation[1].',
    );
  });

  it('preserves ordinary prose that mentions a source', () => {
    const content = 'References: Employee handbook. Consult the latest policy.';
    expect(stripTrailingCitationSummary(content)).toBe(content);
  });

  it('continues top-level process numbering across blank lines and bullet details', () => {
    const rendered = renderToStaticMarkup(
      createElement(MarkdownMessage, {
        content: [
          '## Seal approval guide',
          '',
          '1. **Start**: Log in',
          '',
          '1. **Form**: Complete these fields',
          '',
          '- Company name',
          '- Application date',
          '',
          '1. **Approval**: Submit the request',
          '',
          '- Manager approval',
          '',
          '1. **Use the seal**: Visit the office',
        ].join('\n'),
      }),
    );

    expect(rendered.match(/<ol(?: start="\d+")?>/g)).toEqual([
      '<ol>',
      '<ol start="2">',
      '<ol start="3">',
      '<ol start="4">',
    ]);
  });

  it('restarts an ordered list after regular paragraph content', () => {
    const rendered = renderToStaticMarkup(
      createElement(MarkdownMessage, {
        content: ['1. First group', '', 'This is a new paragraph.', '', '1. Second group'].join('\n'),
      }),
    );

    expect(rendered.match(/<ol(?: start="\d+")?>/g)).toEqual(['<ol>', '<ol>']);
  });

  it('renders bare HTTP links without changing existing Markdown links or inline code', () => {
    const rendered = renderToStaticMarkup(
      createElement(
        'div',
        null,
        ...renderInlineMarkdown(
          'Details at https://example.com/docs?a=1.[Website](https://example.org) `https://internal.test`',
          'test',
        ),
      ),
    );

    expect(rendered).toContain(
      '<a href="https://example.com/docs?a=1" target="_blank" rel="noreferrer">https://example.com/docs?a=1</a>.',
    );
    expect(rendered).toContain(
      '<a href="https://example.org/" target="_blank" rel="noreferrer">Website</a>',
    );
    expect(rendered).toContain('<code>https://internal.test</code>');
    expect(rendered.match(/href=/g)).toHaveLength(2);
  });

  it('makes www links clickable by adding a safe HTTPS target', () => {
    const rendered = renderToStaticMarkup(
      createElement(
        'div',
        null,
        ...renderInlineMarkdown('Visit this site: www.baidu.com.', 'test-www'),
      ),
    );

    expect(rendered).toContain(
      '<a href="https://www.baidu.com/" target="_blank" rel="noreferrer">www.baidu.com</a>.',
    );
  });

  it('does not turn unsafe or malformed Markdown targets into external links', () => {
    const rendered = renderToStaticMarkup(
      createElement(
        'div',
        null,
        ...renderInlineMarkdown(
          '[unsafe](javascript:alert(1)) [broken](https://[invalid) [safe](https://example.com/docs)',
          'test-safe-links',
        ),
      ),
    );

    expect(rendered).not.toContain('href="javascript:');
    expect(rendered).not.toContain('href="https://[invalid');
    expect(rendered).toContain(
      '<a href="https://example.com/docs" target="_blank" rel="noreferrer">safe</a>',
    );
  });

  it('renders safe Markdown images and keeps unsafe image targets as text', () => {
    const rendered = renderToStaticMarkup(
      createElement(MarkdownMessage, {
        content: [
          '![Trend](https://images.example.com/chart.png)',
          '',
          '![Unsafe image](javascript:alert(1))',
        ].join('\n'),
      }),
    );

    expect(rendered).toContain('src="https://images.example.com/chart.png"');
    expect(rendered).toContain('alt="Trend"');
    expect(rendered).toContain('referrerPolicy="no-referrer"');
    expect(rendered).toContain('aria-label="View image: Trend"');
    expect(rendered).toContain('Unsafe image');
    expect(rendered).not.toContain('Unsafe image)');
    expect(rendered).not.toContain('src="javascript:');
  });

  it('prefers inline citations, deduplicates content, and falls back to source metadata', () => {
    const item = message({
      metadata: {
        knowledge_citations: [
          { id: 'citation-2', label: '[2]', title: 'Refund policy' },
          { id: 'citation-duplicate', label: '[1]', title: 'Purchase policy' },
          { id: 'citation-1', label: '[1]', title: 'Purchase policy' },
          { id: 'citation-unused', label: '[3]', title: 'Unused policy' },
        ],
      },
    });

    expect(knowledgeCitations(item, item.content)).toEqual([
      expect.objectContaining({ id: 'citation-duplicate', label: '[1]' }),
      expect.objectContaining({ id: 'citation-2', label: '[2]' }),
    ]);
    expect(knowledgeCitations(item, 'No inline citation markers')).toEqual([
      expect.objectContaining({ id: 'citation-duplicate', label: '[1]' }),
      expect.objectContaining({ id: 'citation-2', label: '[2]' }),
      expect.objectContaining({ id: 'citation-unused', label: '[3]' }),
    ]);
  });

  it('keeps separately cited chunks even when their display titles match', () => {
    const item = message({
      metadata: {
        knowledge_citations: [
          { id: 'citation-1', chunk_id: 'chunk-1', label: '[1]', title: 'Same policy' },
          { id: 'citation-2', chunk_id: 'chunk-2', label: '[2]', title: 'Same policy' },
        ],
      },
    });

    expect(knowledgeCitations(item, item.content)).toEqual([
      expect.objectContaining({ id: 'citation-1', label: '[1]' }),
      expect.objectContaining({ id: 'citation-2', label: '[2]' }),
    ]);
  });

  it('restores scheduled drafts and attachments from persisted metadata', () => {
    const draft = {
      should_create: true,
      tenant_id: 'tenant-demo',
      agent_id: 'agent-demo',
      title: 'Daily price check',
      prompt: 'Check the A1 price',
      schedule_type: 'daily' as const,
      schedule: { time: '09:00' },
      timezone: 'Asia/Shanghai',
      confidence: 1,
    };
    const attachment = {
      id: 'attachment-1',
      filename: 'notes.txt',
      content_type: 'text/plain',
      size: 12,
      kind: 'text' as const,
      text: 'Body text',
    };
    const item = message({
      metadata: ({
        scheduled_task_draft: draft,
        attachments: [attachment, { filename: 'missing-id.txt' }],
      } as unknown) as ChatMessage['metadata'],
    });

    expect(scheduledDraftForMessage(item)).toEqual(draft);
    expect(messageAttachments(item)).toEqual([attachment]);
  });

  it('keeps only valid, unique workspace artifacts from persisted metadata', () => {
    const item = message({
      metadata: {
        harness_artifacts: [
          {
            type: 'workspace_file',
            task_frame_id: 'task-1',
            path: 'reports/result.txt',
            size: 12,
            display_name: 'Quarterly report.txt',
            description: 'Final version',
            content_type: 'text/plain',
            source: 'harness',
          },
          {
            type: 'workspace_file',
            task_frame_id: 'task-1',
            path: 'reports/result.txt',
            size: 14,
          },
          { type: 'human_handoff', handoff_id: 'handoff-1' },
          { type: 'workspace_file', task_frame_id: '', path: 'invalid.txt' },
        ],
      },
    });

    expect(harnessWorkspaceArtifacts(item)).toEqual([
      {
        type: 'workspace_file',
        task_frame_id: 'task-1',
        path: 'reports/result.txt',
        size: 12,
        display_name: 'Quarterly report.txt',
        description: 'Final version',
        content_type: 'text/plain',
        source: 'harness',
      },
    ]);
  });

  it('allows feedback only for committed assistant messages', () => {
    expect(canRateMessage(message())).toBe(true);
    expect(canRateMessage(message({ isStreaming: true }))).toBe(false);
    expect(canRateMessage(message({ isError: true }))).toBe(false);
    expect(canRateMessage(message({ id: '__streaming__' }))).toBe(false);
    expect(canRateMessage(message({ role: 'user' }))).toBe(false);
  });

  it('locks the legacy frontend terminal vocabulary', () => {
    expect([...STREAM_TERMINAL_EVENTS].sort()).toEqual([
      'complete',
      'done',
      'error',
      'error_occurred',
      'stream_cancelled',
      'stream_end',
      'stream_interrupted',
    ]);
  });

  it('replays persisted assistant and terminal events even when an old live stream owns the turn', () => {
    expect(shouldDeferPersistedEventToLiveStream('stream_delta', true)).toBe(true);
    expect(shouldDeferPersistedEventToLiveStream('assistant_message_created', true)).toBe(false);
    expect(shouldDeferPersistedEventToLiveStream('stream_end', true)).toBe(false);
    expect(shouldDeferPersistedEventToLiveStream('complete', true)).toBe(false);
    expect(shouldDeferPersistedEventToLiveStream('stream_delta', false)).toBe(false);
  });

  it('turns the Harness lifecycle into mergeable execution-record lines', () => {
    const started = harnessEventTraceLine('task_frame_started', {
      task_frame_id: 'task-weather',
      kind: 'conversation',
    });
    const action = harnessEventTraceLine('harness_action_created', {
      task_frame_id: 'task-weather',
      iteration: 1,
      action: 'tool',
      tool_name: 'general_skill.weather',
    });
    const completed = harnessEventTraceLine('harness_tool_completed', {
      task_frame_id: 'task-weather',
      iteration: 1,
      tool_name: 'general_skill.weather',
      success: true,
      result: {
        success: true,
        data: { structured_result: { temperature: 29 } },
      },
    });
    const appView = harnessEventTraceLine('harness_mcp_app_view', {
      task_frame_id: 'task-weather',
      tool_name: 'weather.card',
      mcp_app: {
        server_id: 'server-weather',
        resource_uri: 'ui://weather/card',
        tool_name: 'weather.card',
        visibility: ['model', 'app'],
        mime_type: 'text/html;profile=mcp-app',
      },
    });
    const finished = harnessEventTraceLine('task_frame_finished', {
      task_frame_id: 'task-weather',
      status: 'completed',
      action_count: 2,
    });

    expect(started).toMatchObject({
      id: 'harness_frame_task-weather',
      text: 'Start task execution',
      state: 'running',
    });
    expect(action).toMatchObject({
      id: 'harness_action_task-weather_1',
      text: 'Call capability general_skill.weather',
      state: 'running',
    });
    expect(completed).toMatchObject({
      id: 'harness_action_task-weather_1',
      text: 'Capability call completed general_skill.weather',
      state: 'completed',
      outputLanguage: 'json',
      outputTitle: 'View capability result',
    });
    expect(completed?.output).toContain('"temperature": 29');
    expect(appView).toMatchObject({
      id: 'harness_mcp_app_task-weather_weather.card',
      text: 'Display MCP App weather.card',
      state: 'completed',
      mcpApp: { resource_uri: 'ui://weather/card' },
    });
    expect(finished).toMatchObject({
      id: 'harness_frame_task-weather',
      text: 'Task execution completed',
      state: 'completed',
    });
  });

  it('renders runtime completion controls separately from business capabilities', () => {
    for (const toolName of ['mcp__staffdeck__finish_task', 'mcp__staffdeck__submit_step_result']) {
      const line = harnessEventTraceLine('harness_action_created', {
        task_frame_id: 'frame-sop', action: 'tool', tool_name: toolName,
      });
      expect(line).toMatchObject({ kind: 'decision', text: 'Submit step result' });
      expect(line?.text).not.toContain('Call capability');
    }
    expect(harnessEventTraceLine('harness_action_created', {
      action: 'finish', control: 'submit_step_result',
    })).toMatchObject({ kind: 'decision', text: 'Submit step result' });
  });

  it('keeps a switched SOP visible while it waits for user input', () => {
    const started = harnessEventTraceLine('task_frame_started', {
      task_frame_id: 'task-purchase',
      kind: 'sop',
      skill_id: 'skill_purchase_001',
      skill_name: 'Purchase flow',
      step_id: 'collect_user_name',
    });
    const finished = harnessEventTraceLine('task_frame_finished', {
      task_frame_id: 'task-purchase',
      kind: 'sop',
      skill_id: 'skill_purchase_001',
      skill_name: 'Purchase flow',
      step_id: 'collect_user_name',
      status: 'awaiting_user',
      action_count: 1,
    });

    expect(started).toMatchObject({
      id: 'harness_frame_task-purchase',
      text: 'Start SOP Purchase flow',
      state: 'running',
    });
    expect(finished).toMatchObject({
      id: 'harness_frame_task-purchase',
      kind: 'skill',
      text: 'Awaiting user input: Purchase flow',
      detail: 'Status awaiting_user · Step collect_user_name · Executed 1 action',
      state: 'running',
    });
  });
});
