import type { HarnessLogEntry } from '../api/harness';
import { engineLabel, hookHandlerLabel, hookPointLabel, moduleLabel, operationLabel, toolLabel } from './harnessLabels';
import { parseBackendDateTime } from './timezone';
import { staffdeckRuntimeText } from './runtimeOutput';

/** Summarize a log entry with a severity and optional detail. */

export type LogLevel = 'info' | 'success' | 'warn' | 'error' | 'muted';

export type FormattedLog = {
  title: string;
  detail?: string;
  level: LogLevel;
  /** Supplementary metrics such as duration and tokens. */
  meta?: string;
};

const str = (v: unknown, max = 160): string => {
  if (v === null || v === undefined) return '';
  const s = typeof v === 'string' ? v : JSON.stringify(v);
  return s.length > max ? `${s.slice(0, max)}…` : s;
};

const num = (v: unknown): number | undefined => (typeof v === 'number' && Number.isFinite(v) ? v : undefined);

const ms = (v: unknown): string => {
  const n = num(v);
  if (n === undefined) return '';
  return n >= 1000 ? `${(n / 1000).toFixed(1)}s` : `${Math.round(n)}ms`;
};

const STATUS_TEXT: Record<string, string> = {
  completed: 'Success',
  success: 'Success',
  failed: 'Failed',
  outcome_unknown: 'Result pending confirmation',
  denied: 'No permission',
  cancelled: 'Cancelled',
  started: 'In Progress',
  handoff: 'Needs human handling',
  interrupted: 'Interrupted',
  error: 'Error',
};

const STATUS_LEVEL: Record<string, LogLevel> = {
  completed: 'success',
  success: 'success',
  failed: 'error',
  outcome_unknown: 'warn',
  denied: 'warn',
  cancelled: 'muted',
  handoff: 'warn',
  error: 'error',
};

const PLAN_DECISION: Record<string, string> = {
  answer_only: 'Answer directly',
  run_task: 'Run task',
  run_sop: 'Follow process',
  clarify: 'Needs clarification',
  handoff: 'Hand Off to a Human',
};

const TASK_KIND: Record<string, string> = {
  conversation: 'Conversation',
  sop: 'Process',
  skill: 'Process',
  tool: 'Tools',
};

function errorMessage(v: unknown): string {
  if (!v) return '';
  if (typeof v === 'string') return v;
  if (typeof v === 'object') {
    const o = v as Record<string, unknown>;
    if (typeof o.message === 'string') return o.message;
    if (o.error && typeof o.error === 'object') return errorMessage(o.error);
  }
  return str(v);
}

export function formatLogEntry(e: HarnessLogEntry): FormattedLog {
  const entry = formatInternalLogEntry(e);
  if (e.type === 'user/message') return entry;
  return {
    ...entry,
    title: staffdeckRuntimeText(entry.title),
    detail: entry.detail && staffdeckRuntimeText(entry.detail),
    meta: entry.meta && staffdeckRuntimeText(entry.meta),
  };
}

function formatInternalLogEntry(e: HarnessLogEntry): FormattedLog {
  const d = e.data ?? {};
  switch (e.type) {
    case 'session/start':
      return { title: 'Session started', level: 'muted' };
    case 'user/message':
      return { title: `User: ${str(d.message, 200) || '(empty message)'}`, level: 'info', meta: typeof d.channel === 'string' ? d.channel : undefined };
    case 'turn/plan': {
      const decision = typeof d.decision === 'string' ? PLAN_DECISION[d.decision] ?? d.decision : '';
      return { title: `Turn plan: ${decision}${d.user_intent ? ` · ${str(d.user_intent, 80)}` : ''}`, detail: typeof d.reason === 'string' ? d.reason : undefined, level: 'info' };
    }
    case 'snapshot/compiled': {
      const sops = Array.isArray(d.sops) ? d.sops.length : undefined;
      const parts = [num(d.grants) !== undefined ? `${d.grants} capabilities` : '', sops !== undefined ? `${sops} processes` : ''].filter(Boolean);
      return { title: `Staff settings loaded${parts.length ? ` · ${parts.join(' · ')}` : ''}`, level: 'info', meta: engineLabel(typeof d.execution_engine === 'string' ? d.execution_engine : e.engine) };
    }
    case 'engine/start': {
      const thinking = d.thinking === 'disabled' ? ' · no thinking' : d.thinking === 'enabled' ? ` · thinking${typeof d.reasoning_effort === 'string' && d.reasoning_effort !== 'provider_default' ? `(${d.reasoning_effort})` : ''}` : '';
      return { title: `Execution service ready${d.model ? ` · model ${str(d.model, 60)}` : ''}${thinking}${d.pooled ? ' · Reused process' : ''}`, level: 'success', meta: d.boot_ms !== undefined ? (d.pooled ? 'no boot needed' : `Boot ${ms(d.boot_ms)}`) : undefined };
    }
    case 'engine/plan':
      return { title: 'Engine is planning this turn', level: 'muted' };
    case 'engine/plan_done':
      return { title: 'Engine finished planning', level: 'muted', meta: d.duration_ms !== undefined ? ms(d.duration_ms) : undefined };
    case 'engine/reply':
      return { title: 'Engine is generating the reply', level: 'muted' };
    case 'engine/reply_done':
      return { title: 'Engine finished the reply', level: 'muted', meta: d.duration_ms !== undefined ? ms(d.duration_ms) : undefined };
    case 'engine/frame':
      return { title: `Engine took over the task step${d.process_uses !== undefined ? ` (process reuse #${d.process_uses})` : ''}`, level: 'muted' };
    case 'engine/fallback':
      return { title: 'Previous execution service switch', detail: typeof d.detail === 'string' ? d.detail : undefined, level: 'warn' };
    case 'engine/turn':
      return { title: `Engine started turn ${d.turn ?? '?'}`, level: 'muted' };
    case 'engine/step':
      return { title: `Engine turn ${d.turn ?? '?'} · step ${d.step ?? '?'}`, level: 'muted' };
    case 'engine/request':
      return { title: `Engine sent a model request${d.model ? ` · ${str(d.model, 60)}` : ''}`, level: 'muted' };
    case 'engine/steer':
      return { title: 'Engine received new instructions and adjusted execution', level: 'info' };
    case 'engine/finish': {
      const status = typeof d.status === 'string' ? d.status : '';
      return { title: `Engine submitted result · ${STATUS_TEXT[status] ?? status}`, detail: typeof d.next_step_id === 'string' ? `Next step: ${d.next_step_id}` : undefined, level: STATUS_LEVEL[status] ?? 'success' };
    }
    case 'turn/failed':
      return { title: `Engine turn failed: ${errorMessage(d.error) || errorMessage(d.reason) || 'Unknown error'}`, level: 'error' };
    case 'turn/end': {
      const reason = d.reason && typeof d.reason === 'object' ? (d.reason as Record<string, unknown>) : {};
      const kind = typeof reason.kind === 'string' ? reason.kind : '';
      if (kind === 'error') return { title: `Engine turn error: ${errorMessage(reason.error) || 'Unknown error'}`, level: 'error' };
      return { title: `Engine turn ${d.turn ?? '?'} ended${kind ? ` · ${STATUS_TEXT[kind] ?? kind}` : ''}`, level: 'muted' };
    }
    case 'task/start': {
      const name = typeof d.skill_name === 'string' && d.skill_name ? d.skill_name : TASK_KIND[String(d.kind)] ?? String(d.kind ?? '');
      return { title: `Task started: ${name}${d.step_id ? ` · step ${d.step_id}` : ''}`, level: 'info' };
    }
    case 'task/end': {
      const status = typeof d.status === 'string' ? d.status : '';
      const name = typeof d.skill_name === 'string' && d.skill_name ? d.skill_name : TASK_KIND[String(d.kind)] ?? '';
      return { title: `Task ended: ${name} · ${STATUS_TEXT[status] ?? status}`, detail: errorMessage(d.error) || undefined, level: STATUS_LEVEL[status] ?? 'info', meta: num(d.action_count) !== undefined ? `${d.action_count} actions` : undefined };
    }
    case 'tool/route':
      return { title: `${operationLabel(String(d.operation ?? ''))} → handled by "${moduleLabel(String(d.module_id ?? ''))}"`, level: 'muted' };
    case 'tool/call': {
      const args = d.arguments && typeof d.arguments === 'object' ? (d.arguments as Record<string, unknown>) : {};
      const preview = Object.entries(args).map(([k, v]) => `${k}=${str(v, 60)}`).join('  ');
      return { title: `Call ${toolLabel(String(d.tool ?? ''))}`, detail: preview || undefined, level: 'info', meta: engineLabel(e.engine) };
    }
    case 'tool/result': {
      const status = typeof d.status === 'string' ? d.status : '';
      return { title: `${toolLabel(String(d.tool ?? ''))} · ${STATUS_TEXT[status] ?? status}`, detail: errorMessage(d.error) || undefined, level: STATUS_LEVEL[status] ?? 'info', meta: ms(d.duration_ms) || undefined };
    }
    case 'tool/denied':
      return { title: `No permission: ${operationLabel(String(d.operation ?? ''))}`, detail: typeof d.reason === 'string' ? d.reason : undefined, level: 'warn' };
    case 'hook/result':
      return { title: `${hookPointLabel(String(d.point ?? ''))} · ${hookHandlerLabel(String(d.handler ?? ''))}${d.decision ? ` · ${str(d.decision, 40)}` : ''}`, detail: typeof d.reason === 'string' ? d.reason : undefined, level: 'muted' };
    case 'hook/failed':
      return { title: `${hookPointLabel(String(d.point ?? ''))} · ${hookHandlerLabel(String(d.handler ?? ''))} failed to run`, detail: errorMessage(d.error) || undefined, level: 'error' };
    case 'llm/call': {
      const tokens = num(d.input_tokens) !== undefined || num(d.output_tokens) !== undefined ? `${d.input_tokens ?? 0}+${d.output_tokens ?? 0} tokens` : '';
      const model = typeof d.model_name === 'string' && d.model_name ? d.model_name : String(d.model ?? '');
      const failed = d.status === 'failed' || d.status === 'error';
      return { title: `Model call · ${model}${d.operation ? ` · ${d.operation}` : ''}`, level: failed ? 'error' : 'muted', meta: [ms(d.duration_ms), tokens].filter(Boolean).join(' · ') || undefined };
    }
    case 'llm/failed':
      return { title: `Model call failed · ${String(d.model ?? '')}`, detail: errorMessage(d.error) || (typeof d.message === 'string' ? d.message : undefined), level: 'error' };
    case 'knowledge/query': {
      const q = d.query && typeof d.query === 'object' ? (d.query as Record<string, unknown>).query : d.query;
      return { title: `Knowledge retrieval "${str(q, 80)}"`, level: 'info', meta: num(d.hit_count) !== undefined ? `${d.hit_count} results` : undefined };
    }
    case 'memory/recall':
      return { title: 'Recall related memories', level: 'muted', meta: num(d.hit_count ?? d.count) !== undefined ? `${d.hit_count ?? d.count}` : undefined };
    case 'assistant/message':
      return { title: `Staff: ${str(d.reply, 200) || '(empty reply)'}`, level: 'success' };
    case 'turn/complete':
      return { title: 'Turn completed', level: 'success', meta: num(d.iteration) !== undefined ? `Iteration ${d.iteration}` : undefined };
    case 'turn/cancelled':
      return { title: 'The user stopped this generation', level: 'muted' };
    case 'error':
      return { title: `Error${d.code ? ` ${d.code}` : ''}: ${str(d.message, 300)}`, level: 'error' };
    case 'handoff/created':
      return { title: `Handed off to a human${d.reason ? `: ${str(d.reason, 120)}` : ''}`, detail: typeof d.question === 'string' ? d.question : undefined, level: 'warn' };
    case 'handoff/assigned':
      return { title: `Handler assigned${d.assignee_name ? `: ${d.assignee_name}` : ''}`, level: 'info' };
    case 'handoff/notified':
      return { title: `Handler notified${d.channel ? ` (${d.channel})` : ''}`, level: 'info' };
    case 'ledger/reconciled': {
      const status = typeof d.status === 'string' ? d.status : '';
      return { title: `Call result confirmed manually: ${STATUS_TEXT[status] ?? status}`, level: 'info' };
    }
    case 'admin/config':
      return { title: `Admin saved the assembly · ${engineLabel(String(d.engine ?? ''))} · ${String(d.security_profile ?? '')}${d.pending ? ' · pending restart' : ''}`, detail: [Array.isArray(d.disabled_modules) && d.disabled_modules.length ? `Disable ${d.disabled_modules.length} modules` : '', Array.isArray(d.extra_modules) && d.extra_modules.length ? `${d.extra_modules.length} external modules` : ''].filter(Boolean).join(' · ') || undefined, level: 'info', meta: str(d.by, 24) };
    case 'admin/base_test':
      return { title: `Permission center connection test · ${d.ok ? 'Passed' : 'Failed'}`, detail: typeof d.authz_url === 'string' ? d.authz_url : undefined, level: d.ok ? 'success' : 'warn', meta: str(d.by, 24) };
    case 'admin/placement':
      return { title: `Module category · ${str(d.module_id, 60)} → ${d.sub_id ? str(d.sub_id, 60) : 'Default placement'}`, level: 'muted', meta: str(d.by, 24) };
    case 'admin/inspect':
      return { title: `External module preflight · ${str(d.spec, 80)} · ${d.ok ? 'Passed' : 'Failed'}`, detail: Array.isArray(d.modules) && d.modules.length ? `Will install: ${d.modules.join(', ')}` : undefined, level: d.ok ? 'info' : 'warn', meta: str(d.by, 24) };
    case 'admin/restart':
      return { title: 'Admin requested a runtime restart', level: 'info', meta: str(d.by, 24) };
    case 'admin/restarted':
      return { title: `Runtime restarted · ${String(d.security_profile ?? '')} · ${d.modules ?? '?'} modules`, level: 'success', meta: num(d.restart_count) !== undefined ? `Restart #${d.restart_count}` : undefined };
    case 'admin/restart_failed': {
      const err = str(d.error, 200);
      const refused = err.startsWith('Cannot switch') || err.startsWith('Assembly cannot') || err.startsWith('There is already a');
      return { title: refused ? `Pre-restart preflight failed (running assembly unaffected): ${err}` : `Restart failed, previous assembly restored: ${err}`, level: refused ? 'warn' : 'error', meta: str(d.by, 24) };
    }
    default:
      return { title: e.event_type ?? e.type, detail: str(d, 200), level: 'muted' };
  }
}

export function logTime(ts: string): string {
  const d = parseBackendDateTime(ts);
  if (Number.isNaN(d.getTime())) return ts;
  const pad = (n: number, w = 2) => String(n).padStart(w, '0');
  return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}.${pad(d.getMilliseconds(), 3)}`;
}

export function logDate(ts: string): string {
  const d = parseBackendDateTime(ts);
  if (Number.isNaN(d.getTime())) return '';
  return d.toLocaleDateString('en-US', { year: 'numeric', month: '2-digit', day: '2-digit' });
}
