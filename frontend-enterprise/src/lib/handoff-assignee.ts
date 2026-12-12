const HANDOFF_ASSIGNEE_SEPARATOR = '::';

/**
 * Assignee option values:
 * An empty string means no assignment.
 * A user ID routes to the web console.
 * `${user_id}::${channel}` routes through a linked channel identity.
 */
export function formatHandoffAssigneeValue(
  userId?: string | null,
  channel?: string | null,
): string {
  if (!userId) return '';
  return channel && channel !== 'web'
    ? `${userId}${HANDOFF_ASSIGNEE_SEPARATOR}${channel}`
    : userId;
}

export function parseHandoffAssigneeValue(value: string): {
  userId: string;
  channel: string | null;
} {
  const trimmed = value.trim();
  if (!trimmed) return { userId: '', channel: null };
  const separatorIndex = trimmed.indexOf(HANDOFF_ASSIGNEE_SEPARATOR);
  if (separatorIndex < 0) {
    return { userId: trimmed, channel: 'web' };
  }
  const userId = trimmed.slice(0, separatorIndex).trim();
  const channel = trimmed.slice(separatorIndex + HANDOFF_ASSIGNEE_SEPARATOR.length).trim();
  if (!userId || !channel) {
    return { userId: trimmed, channel: 'web' };
  }
  return { userId, channel };
}
