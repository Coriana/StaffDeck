import {
  employeeDisplayName,
  employeeDisplayNameWithCreator,
} from '@/employee';
import { toTeamScope } from '@/lib/agent-scope-storage';
import type { AgentProfileRead, ChatSession } from '@/types';

export type SessionFilterOption = {
  value: string;
  label: string;
};

/** For display only: older session summaries may lack the team's name and kind. */
export function teamSessionName(session: ChatSession): string | undefined {
  if (!session.team_id) return undefined;
  if (session.team_name) return session.team_name;
  if (session.team_conversation_kind !== undefined) return undefined;
  return session.title?.match(/^Team (.+) · TL Chat$/s)?.[1];
}

export function buildSessionFilterOptions(
  agents: readonly AgentProfileRead[],
  sessions: readonly ChatSession[],
  activeDraftAgentId = '',
): SessionFilterOption[] {
  const counts = new Map<string, number>();
  const teamCounts = new Map<string, { name?: string; count: number }>();
  sessions.forEach((session) => {
    if (session.agent_id && !session.team_id) {
      counts.set(session.agent_id, (counts.get(session.agent_id) || 0) + 1);
    }
    if (session.team_id) {
      const entry = teamCounts.get(session.team_id);
      const name = session.team_name || entry?.name || teamSessionName(session);
      teamCounts.set(session.team_id, { name, count: (entry?.count || 0) + 1 });
    }
  });

  const rows = agents
    .filter((agent) => (counts.get(agent.id) || 0) > 0 || agent.id === activeDraftAgentId)
    .sort((left, right) => (
      employeeDisplayName(left).localeCompare(employeeDisplayName(right), 'en-US')
    ));

  const teamRows = [...teamCounts.entries()]
    .map(([teamId, entry]) => ({
      value: toTeamScope(teamId),
      label: `${entry.name || 'Team'} · ${entry.count}`,
    }))
    .sort((left, right) => left.label.localeCompare(right.label, 'en-US'));

  return [
    { value: 'all', label: `All Chats · ${sessions.length}` },
    ...rows.map((agent) => {
      const count = counts.get(agent.id) || 0;
      return {
        value: agent.id,
        // Keep an active zero-session draft selectable without exposing a noisy “· 0” item.
        label: count > 0
          ? `${employeeDisplayNameWithCreator(agent)} · ${count}`
          : employeeDisplayNameWithCreator(agent),
      };
    }),
    ...teamRows,
  ];
}
