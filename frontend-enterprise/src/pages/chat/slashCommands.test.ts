import { describe, expect, it } from 'vitest';

import type { ChatSlashCommand } from '@/types';

import {
  matchingSlashCommands,
  selectedSlashCommandText,
  slashCommandComposerText,
  slashCommandInput,
  slashCommandMessage,
  slashCommandQuery,
  slashMenuScrollTop,
} from './slashCommands';

const commands: ChatSlashCommand[] = [
  {
    kind: 'sop',
    target: 'refund_v1',
    label: 'Refund workflow',
    description: 'Process refunds',
    command: '/sop refund_v1',
  },
  {
    kind: 'skill',
    target: 'weather',
    label: 'Weather lookup',
    description: 'Look up live weather',
    command: '/skill weather',
  },
  {
    kind: 'tool',
    target: 'price_query',
    label: 'Price lookup',
    description: 'Look up product prices',
    command: '/tool price_query',
  },
];

describe('slash command helpers', () => {
  it('opens for slash prefixes and closes after the request text begins', () => {
    expect(slashCommandQuery('/')).toEqual({ kind: undefined, search: '' });
    expect(slashCommandQuery('/sk')).toEqual({ kind: undefined, search: 'sk' });
    expect(slashCommandQuery('/skill wea')).toEqual({ kind: 'skill', search: 'wea' });
    expect(slashCommandQuery('/skill weather Check Beijing weather')).toBeNull();
  });

  it('filters by resource kind and target text', () => {
    expect(matchingSlashCommands('/tool', commands).map((item) => item.target)).toEqual([
      'price_query',
    ]);
    expect(matchingSlashCommands('/skill weather', commands).map((item) => item.target)).toEqual([
      'weather',
    ]);
  });

  it('inserts a command with a trailing space for the task request', () => {
    expect(selectedSlashCommandText(commands[0])).toBe('/sop refund_v1 ');
  });

  it('keeps the command token separate from the editable request text', () => {
    const input = slashCommandInput(commands[0], 'refund order 1001');
    expect(input).toBe('/sop refund_v1 refund order 1001');
    expect(slashCommandComposerText(input, commands[0])).toBe('refund order 1001');
    expect(slashCommandComposerText('plain message', commands[0])).toBe('plain message');
  });

  it('restores a selected command card from a sent user message', () => {
    expect(slashCommandMessage('/Workflow:refund_v1 Check my refund', commands)).toEqual({
      command: commands[0],
      requestText: 'Check my refund',
    });
    expect(slashCommandMessage('/skill weather How is the weather in Beijing?', commands)).toEqual({
      command: commands[1],
      requestText: 'How is the weather in Beijing?',
    });
  });

  it('keeps rendering a sent command after its resource is removed', () => {
    expect(slashCommandMessage('/tool legacy_tool Run checks', [])).toEqual({
      command: {
        kind: 'tool',
        target: 'legacy_tool',
        label: 'legacy_tool',
        description: '',
        command: '/tool legacy_tool',
      },
      requestText: 'Run checks',
    });
  });

  it('keeps the keyboard-selected option inside the slash menu viewport', () => {
    expect(slashMenuScrollTop(0, 240, 252, 54)).toBe(72);
    expect(slashMenuScrollTop(120, 240, 92, 54)).toBe(86);
    expect(slashMenuScrollTop(120, 240, 180, 54)).toBe(120);
  });
});
