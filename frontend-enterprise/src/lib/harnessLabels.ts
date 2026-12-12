/**
 * Labels for the runtime and module pages.
 *
 * Map stable backend operation, slot, module and hook identifiers to readable labels.
 * Show identifiers only when technical details are enabled.
 */

export const ENGINE_LABEL: Record<string, string> = {
  harness_v3: 'StaffDeck execution service',
  harness_v2: 'Previous execution service',
};

export const ENGINE_LONG_LABEL: Record<string, string> = {
  harness_v3: 'StaffDeck execution service',
  harness_v2: 'Previous execution service',
};

export function engineLabel(engine: string | null | undefined, long = false): string {
  if (!engine) return '—';
  return (long ? ENGINE_LONG_LABEL : ENGINE_LABEL)[engine] ?? engine;
}

export const PROFILE_LABEL: Record<string, { short: string; long: string; hint: string }> = {
  OSS_LOCAL: {
    short: 'Community edition · local permissions',
    long: 'Community edition · local permissions',
    hint: 'Decides who can use what based on tenant, role, staff ownership and bindings.',
  },
  BUSINESS_BASE: {
    short: 'Enterprise edition · unified permission center',
    long: 'Enterprise edition · unified permission center',
    hint: 'Decided centrally by the enterprise permission center; when the permission center is unavailable, access is denied, never allowed through.',
  },
};

export function profileLabel(profile: string | null | undefined): { short: string; long: string; hint: string } {
  if (!profile) return { short: '—', long: '—', hint: '' };
  return PROFILE_LABEL[profile] ?? { short: profile, long: profile, hint: '' };
}

export const KIND_META: Record<string, { label: string; tone: string; hint: string }> = {
  A: { label: 'Replaceable', tone: 'bg-[#e8f1ff] text-[#2f6fdb]', hint: 'Can be swapped for another implementation, e.g. a third-party service' },
  C: { label: 'Configurable', tone: 'bg-[#fff4e5] text-[#c2740c]', hint: 'Change behavior by configuring staff, processes, skills and so on, without code changes' },
  T: { label: 'Platform service', tone: 'bg-[#eaf7ef] text-[#1f9d55]', hint: 'Fixed service provided by the platform, not replaceable' },
  K: { label: 'Core', tone: 'bg-[#f0eef9] text-[#6a4fc7]', hint: 'Core part of the platform, always present' },
};

const OPERATION_LABEL: Record<string, string> = {
  'knowledge.search': 'Search knowledge base',
  'general_skill.consume': 'Read skill',
  'tool.invoke': 'Call Tool',
  'mcp.invoke': 'Call MCP service',
  'a2a.invoke': 'Agent collaboration',
  'sandbox.execute': 'Run commands / files',
  'artifact.publish': 'Publish artifacts',
  'memory.read': 'Read memory',
  'memory.write': 'Write memory',
  'hook.contribute': 'Hook into the conversation flow',
  'handoff.request': 'Hand off to a human',
  'handoff.assign': 'Assign handler',
  'handoff.reply': 'Receive human reply',
  'team.delegate': 'Delegate to team member',
  'runtime.turn': 'Handle conversation',
  'staff.use': 'Use digital staff',
  'staff.manage': 'Manage digital staff',
  'model.use': 'Use model',
  'sop.execute': 'Execution Flow',
  'sop.read': 'Read process',
  'sop.advance': 'Advance workflow',
  'sop.resume': 'Resume process',
  'channel.receive': 'Receive channel messages',
  'channel.send': 'Send channel messages',
  'event.observe': 'Record runtime events',
};

/** Describe a versioned operation. */
export function operationLabel(op: string): string {
  const base = op.split('/')[0];
  return OPERATION_LABEL[base] ?? base;
}

const TOOL_LABEL: Record<string, string> = {
  knowledge_search: 'Search knowledge base',
  capability_describe: 'View available capabilities',
  capability_search: 'Find capabilities',
  general_skill_read: 'Read skill',
  tool_invoke: 'Call Tool',
  sandbox_execute: 'Run commands / files',
  finish_task: 'Submit result',
  submit_step_result: 'Submit step result',
  exec_command: 'Run command',
  read_file: 'Read file',
  write_file: 'Write file',
  list_directory: 'List directory',
  run_skill_script: 'Run skill script',
};

/** Resolve tool names recorded by the runtime. */
export function toolLabel(name: string): string {
  if (name.includes(':')) return operationLabel(name.slice(name.indexOf(':') + 1));
  if (TOOL_LABEL[name]) return TOOL_LABEL[name];
  if (name.startsWith('general_skill.')) return `Skill · ${name.slice('general_skill.'.length)}`;
  if (name.startsWith('mcp.')) return `MCP service · ${name.slice(4)}`;
  return name;
}

/** Operations the model can invoke directly. */
export function proxyToolLabel(name: string): string {
  return TOOL_LABEL[name] ?? name;
}

const HOOK_POINT_LABEL: Record<string, string> = {
  pre_step: 'Before answering',
  pre_tool: 'Before capability call',
  post_tool: 'After capability call',
  turn_stopping: 'Before answer ends',
};

const HOOK_HANDLER_LABEL: Record<string, string> = {
  persona: 'Load persona',
  'memory.recall': 'Recall related memories',
  'sop.execution_slice': 'Load current process step',
  'activation.allowlist': 'Restrict capabilities for this turn',
  'capability.pep': 'Check permissions',
  'ledger.record': 'Record invocation',
  'citations.collect': 'Collect citations',
  'sop.output_supervisor': 'Check output against the process',
  'handoff.detect': 'Decide whether to hand off to a human',
};

export function hookPointLabel(point: string): string {
  return HOOK_POINT_LABEL[point] ?? point;
}

export function hookHandlerLabel(handler: string): string {
  return HOOK_HANDLER_LABEL[handler] ?? handler;
}

/** Describe the hook stage and handler. */
export function hookLabel(entry: string): string {
  const [point, handler] = entry.split(':');
  if (!handler) return hookHandlerLabel(point);
  return `${hookPointLabel(point)} · ${hookHandlerLabel(handler)}`;
}

const SLOT_LABEL: Record<string, string> = {
  'runtime.engine': 'Execution engine',
  'runtime.kernel': 'Runtime kernel',
  'security.pep': 'Permission control',
  'tenant.staff': 'Tenant staff',
  'staff.sop': 'Staff processes',
  'staff.capability': 'Employee Capabilities',
  'staff.model_route': 'Staff models',
  'staff.team': 'Staff teams',
  'staff.interaction': 'Conversation hooks',
  'staff.channel': 'Staff channels',
  'staff.ingress': 'Request ingress',
  'sop.slot.knowledge': 'Process · knowledge',
  'sop.slot.skill': 'Process · skill',
  'sop.slot.action': 'Process · action',
  'sop.slot.control': 'Process · control',
  'handoff.assignment': 'Hand off to a human · assignment',
  'handoff.notifier': 'Hand off to a human · notification',
  'handoff.reply_endpoint': 'Hand off to a human · reply',
  'knowledge.import.source': 'Knowledge import sources',
  'event.observer': 'Runtime events',
};

export function slotLabel(slot: string): string {
  return SLOT_LABEL[slot] ?? slot;
}

const RESOURCE_TYPE_LABEL: Record<string, string> = {
  knowledge_base: 'Knowledge Base',
  general_skill: 'Skills',
  tool: 'Tools',
  capability: 'Capabilities',
  handoff: 'Hand Off to a Human',
  skill: 'Process',
  agent: 'Digital Employee',
  mcp_server: 'MCP Service',
};

export function resourceTypeLabel(type: string): string {
  return RESOURCE_TYPE_LABEL[type] ?? type;
}

const MODEL_ROLE_LABEL: Record<string, string> = {
  default: 'Default',
  router: 'Router',
  step: 'Step',
};

export function modelRoleLabel(role: string): string {
  return MODEL_ROLE_LABEL[role] ?? role;
}

/** Module names used in conversation traces. */
const MODULE_LABEL: Record<string, string> = {
  'knowledge.local': 'Knowledge base retrieval',
  'general_skill.local': 'General skill',
  'tool.local': 'Business tool invocation',
  'sandbox.local': 'Controlled execution environment',
  'engine.harness_v3': 'StaffDeck execution service',
  'engine.harness_v2': 'Previous execution service',
};

export function moduleLabel(moduleId: string): string {
  return MODULE_LABEL[moduleId] ?? moduleId;
}

export const LEDGER_STATUS_LABEL: Record<string, { text: string; className: string; hint?: string }> = {
  completed: { text: 'Success', className: 'bg-[#e9f7ef] text-[#2cb360]' },
  failed: { text: 'Failed', className: 'bg-[#fce7e7] text-[#d20b0b]' },
  outcome_unknown: { text: 'Pending confirmation', className: 'bg-[#fff4e5] text-[#c2740c]', hint: 'The call was sent but no result confirmation was received' },
  denied: { text: 'No permission', className: 'bg-[#f3f4f6] text-[#757f9c]' },
  cancelled: { text: 'Cancelled', className: 'bg-[#f3f4f6] text-[#757f9c]' },
  started: { text: 'In Progress', className: 'bg-[#e8f1ff] text-[#2f6fdb]' },
};

export const PLACEMENT_SOURCE_LABEL: Record<string, string> = {
  override: 'Set by admin',
  taxonomy: 'Platform preset',
  manifest: 'Module\'s own category',
  slot: 'Grouped by slot',
  none: 'Uncategorized',
};

export function placementSourceLabel(source: string | undefined): string {
  return PLACEMENT_SOURCE_LABEL[source ?? 'none'] ?? source ?? '';
}

export const TECH_MODE_STORAGE_KEY = 'staffdeck_harness_tech_mode';

export function readTechMode(): boolean {
  try {
    return window.localStorage.getItem(TECH_MODE_STORAGE_KEY) === '1';
  } catch {
    return false;
  }
}

export function writeTechMode(on: boolean): void {
  try {
    window.localStorage.setItem(TECH_MODE_STORAGE_KEY, on ? '1' : '0');
  } catch {
    /* ignore */
  }
}
