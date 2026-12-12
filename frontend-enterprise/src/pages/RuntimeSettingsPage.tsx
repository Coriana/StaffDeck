import { SaveOutlined } from '../icons';
import { useEffect, useState, type ReactNode } from 'react';
import { Button as UIButton, Card, CardContent, CardHeader, CardTitle, Input, Switch, Textarea, notify } from '@/components/ui';
import { api, TENANT_ID } from '../api/client';
import type { EnterpriseAuthUser } from '../auth';
import AccountApiKeyDialog from '../components/AccountApiKeyDialog';
import type { UIConfigRead } from '../types';
import { BrainCircuit, KeyRound, RotateCcw, ShieldCheck } from 'lucide-react';

type UiConfigForm = {
  show_thinking_trace: boolean;
  show_skill_trace: boolean;
  show_tool_trace: boolean;
  reflection_max_rounds: string;
  agent_loop_max_actions: string;
  context_token_budget: string;
  context_compaction_trigger_ratio: string;
  context_recent_round_limit: string;
  context_long_summary_token_budget: string;
  context_medium_summary_token_budget: string;
  context_allowed_roles: Array<'user' | 'assistant'>;
  context_long_summary_prefix: string;
  context_medium_summary_prefix: string;
  sandbox_enabled: boolean;
  harness_storage_path: string;
  sandbox_network_mode: 'all' | 'allowlist' | 'deny';
  sandbox_allowed_domains: string;
};

const DEFAULT_UI_CONFIG: UiConfigForm = {
  show_thinking_trace: true,
  show_skill_trace: true,
  show_tool_trace: true,
  reflection_max_rounds: '1',
  agent_loop_max_actions: '32',
  context_token_budget: '32000',
  context_compaction_trigger_ratio: '0.70',
  context_recent_round_limit: '6',
  context_long_summary_token_budget: '4000',
  context_medium_summary_token_budget: '4000',
  context_allowed_roles: ['user', 'assistant'],
  context_long_summary_prefix: 'Earlier context:',
  context_medium_summary_prefix: 'Recent context:',
  sandbox_enabled: false,
  harness_storage_path: '',
  sandbox_network_mode: 'all',
  sandbox_allowed_domains: '',
};

function formatDateOnly(value: string): string {
  const normalized = /(?:z|[+-]\d{2}:?\d{2})$/i.test(value) ? value : `${value}Z`;
  const date = new Date(normalized);
  return Number.isNaN(date.getTime()) ? value.slice(0, 10) : date.toISOString().slice(0, 10);
}

export default function RuntimeSettingsPage({ currentUser }: { currentUser: EnterpriseAuthUser }) {
  const [form, setForm] = useState<UiConfigForm>(DEFAULT_UI_CONFIG);
  const [loading, setLoading] = useState(false);
  const [updatedAt, setUpdatedAt] = useState('');
  const [setupMessage, setSetupMessage] = useState('');
  const [effectiveStoragePath, setEffectiveStoragePath] = useState('');
  const [apiKeyOpen, setApiKeyOpen] = useState(false);
  const [restarting, setRestarting] = useState(false);
  const [sandboxStatus, setSandboxStatus] = useState<Pick<UIConfigRead, 'sandbox_status' | 'sandbox_status_message' | 'sandbox_status_remediation'>>({});
  const update = (patch: Partial<UiConfigForm>) => setForm((prev) => ({ ...prev, ...patch }));

  useEffect(() => {
    api.get<UIConfigRead>(`/api/enterprise/ui-config?tenant_id=${TENANT_ID}`)
      .then((row) => {
        setForm({
          show_thinking_trace: row.show_thinking_trace,
          show_skill_trace: row.show_skill_trace,
          show_tool_trace: row.show_tool_trace,
          reflection_max_rounds: String(row.reflection_max_rounds),
          agent_loop_max_actions: String(row.agent_loop_max_actions),
          context_token_budget: String(row.context_token_budget),
          context_compaction_trigger_ratio: String(row.context_compaction_trigger_ratio),
          context_recent_round_limit: String(row.context_recent_round_limit),
          context_long_summary_token_budget: String(row.context_long_summary_token_budget),
          context_medium_summary_token_budget: String(row.context_medium_summary_token_budget),
          context_allowed_roles: row.context_allowed_roles,
          context_long_summary_prefix: row.context_long_summary_prefix,
          context_medium_summary_prefix: row.context_medium_summary_prefix,
          sandbox_enabled: row.sandbox_enabled,
          harness_storage_path: row.harness_storage_path || '',
          sandbox_network_mode: row.sandbox_network_mode || 'all',
          sandbox_allowed_domains: (row.sandbox_allowed_domains || []).join('\n'),
        });
        setUpdatedAt(row.updated_at);
        setEffectiveStoragePath(row.effective_harness_storage_path || '');
        setSetupMessage(row.sandbox_setup_instructions || '');
        setSandboxStatus({ sandbox_status: row.sandbox_status, sandbox_status_message: row.sandbox_status_message, sandbox_status_remediation: row.sandbox_status_remediation });
      })
      .catch((error) => notify.error(error.message));
  }, []);

  async function save() {
    const reflectionMaxRounds = Number(form.reflection_max_rounds);
    const agentLoopMaxActions = Number(form.agent_loop_max_actions);
    if (Number.isNaN(reflectionMaxRounds) || Number.isNaN(agentLoopMaxActions)) {
      notify.error('Reflection rounds and maximum actions per turn must be numbers.');
      return;
    }
    const contextError = validateContextSettings(form);
    if (contextError) {
      notify.error(contextError);
      return;
    }
    setLoading(true);
    try {
      const row = await api.put<UIConfigRead>('/api/enterprise/ui-config', {
        tenant_id: TENANT_ID,
        show_thinking_trace: form.show_thinking_trace,
        show_skill_trace: form.show_skill_trace,
        show_tool_trace: form.show_tool_trace,
        reflection_max_rounds: reflectionMaxRounds,
        agent_loop_max_actions: agentLoopMaxActions,
        context_token_budget: Number(form.context_token_budget),
        context_compaction_trigger_ratio: Number(form.context_compaction_trigger_ratio),
        context_recent_round_limit: Number(form.context_recent_round_limit),
        context_long_summary_token_budget: Number(form.context_long_summary_token_budget),
        context_medium_summary_token_budget: Number(form.context_medium_summary_token_budget),
        context_allowed_roles: form.context_allowed_roles,
        context_long_summary_prefix: form.context_long_summary_prefix.trim(),
        context_medium_summary_prefix: form.context_medium_summary_prefix.trim(),
        sandbox_enabled: form.sandbox_enabled,
        harness_storage_path: form.harness_storage_path.trim(),
        sandbox_network_mode: form.sandbox_network_mode,
        sandbox_allowed_domains: form.sandbox_allowed_domains.split(/[\n,]/).map((item) => item.trim()).filter(Boolean),
      });
      setUpdatedAt(row.updated_at);
      setEffectiveStoragePath(row.effective_harness_storage_path || '');
      if (row.restart_scheduled) {
        setRestarting(true);
        notify.success('Sandbox settings saved. StaffDeck is restarting.');
        await waitForApplicationRestart();
        window.location.reload();
        return;
      }
      notify.success('Runtime settings saved');
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Failed to Save');
    } finally {
      setLoading(false);
    }
  }

  return (
    <>
      <div className="page-title">
        <div><h3>Runtime settings</h3><p className="text-[12px] text-muted-foreground">These settings apply to every digital employee in this tenant.</p></div>
        <UIButton disabled={loading || restarting} onClick={() => void save()}>
          {restarting ? <RotateCcw className="size-[15px] animate-spin" /> : <SaveOutlined />}
          {restarting ? 'Waiting for the application to restart' : 'Save Settings'}
        </UIButton>
      </div>
      <Card className="editor-card settings-card">
        <CardHeader><CardTitle>Execution trace and agent loop</CardTitle></CardHeader>
        <CardContent className="flex flex-col gap-[16px]">
          <SwitchRow label="Show thinking status" checked={form.show_thinking_trace} onChange={(next) => update({ show_thinking_trace: next })} />
          <SwitchRow label="Show skill execution" checked={form.show_skill_trace} onChange={(next) => update({ show_skill_trace: next })} />
          <SwitchRow label="Show tool calls" checked={form.show_tool_trace} onChange={(next) => update({ show_tool_trace: next })} />
          <LabeledField label="Reflection Rounds" hint="Each round lets the model review skill and tool results. Set to 0 to disable reflection."><Input type="number" min={0} max={5} step={1} value={form.reflection_max_rounds} onChange={(e) => update({ reflection_max_rounds: e.target.value })} /></LabeledField>
          <LabeledField label="Maximum Actions per Turn" hint="Limits consecutive decisions and tool calls for a single user input to prevent infinite loops."><Input type="number" min={1} max={100} step={1} value={form.agent_loop_max_actions} onChange={(e) => update({ agent_loop_max_actions: e.target.value })} /></LabeledField>
        </CardContent>
      </Card>
      <Card className="editor-card settings-card overflow-hidden">
        <CardHeader className="border-b border-[#edf0f5] bg-[linear-gradient(110deg,#f8fbff_0%,#ffffff_52%,#f6f9ff_100%)]">
          <div className="flex flex-wrap items-center justify-between gap-[12px]">
            <div>
              <CardTitle className="flex items-center gap-[8px]">
                <span className="flex size-[28px] items-center justify-center rounded-[9px] bg-[#eaf2ff] text-[#1a71ff]">
                  <BrainCircuit className="size-[15px]" />
                </span>
                Conversation Context and Automatic Compaction
              </CardTitle>
              <p className="mt-[7px] text-[11px] leading-[17px] text-muted-foreground">
                Applies immediately across the tenant; individual conversations and team-member tasks share these settings.
              </p>
            </div>
            <UIButton
              type="button"
              variant="outline"
              className="h-[32px] gap-[6px] text-[11px]"
              onClick={() => update({
                context_token_budget: DEFAULT_UI_CONFIG.context_token_budget,
                context_compaction_trigger_ratio: DEFAULT_UI_CONFIG.context_compaction_trigger_ratio,
                context_recent_round_limit: DEFAULT_UI_CONFIG.context_recent_round_limit,
                context_long_summary_token_budget: DEFAULT_UI_CONFIG.context_long_summary_token_budget,
                context_medium_summary_token_budget: DEFAULT_UI_CONFIG.context_medium_summary_token_budget,
                context_allowed_roles: DEFAULT_UI_CONFIG.context_allowed_roles,
                context_long_summary_prefix: DEFAULT_UI_CONFIG.context_long_summary_prefix,
                context_medium_summary_prefix: DEFAULT_UI_CONFIG.context_medium_summary_prefix,
              })}
            >
              <RotateCcw className="size-[13px]" />
              Restore Context Defaults
            </UIButton>
          </div>
        </CardHeader>
        <CardContent className="flex flex-col gap-[18px] pt-[18px]">
          <div className="rounded-[11px] border border-[#dce8fb] bg-[#f7faff] px-[13px] py-[11px] text-[11px] leading-[18px] text-[#52637d]">
            When the conversation reaches the trigger ratio, StaffDeck summarizes older messages and keeps the latest turns in full. For example, a ratio of 0.70 starts compaction at 70% of the token budget. Keeping more history can increase model costs.
          </div>
          <div className="grid gap-[14px] md:grid-cols-2">
            <LabeledField label="Context Token Budget" hint="Target limit for the complete conversation context, from 512 to 262144.">
              <Input type="number" min={512} max={262144} step={512} value={form.context_token_budget} onChange={(event) => update({ context_token_budget: event.target.value })} />
            </LabeledField>
            <LabeledField label="Compaction Trigger Ratio" hint="Start compaction after reaching this share of the budget, from 0.10 to 0.95.">
              <Input type="number" min={0.1} max={0.95} step={0.05} value={form.context_compaction_trigger_ratio} onChange={(event) => update({ context_compaction_trigger_ratio: event.target.value })} />
            </LabeledField>
            <LabeledField label="Recent Turns to Keep" hint="Keep the last 1 to 50 turns in full.">
              <Input type="number" min={1} max={50} step={1} value={form.context_recent_round_limit} onChange={(event) => update({ context_recent_round_limit: event.target.value })} />
            </LabeledField>
            <div className="grid grid-cols-2 gap-[10px]">
              <LabeledField label="Long-term Summary Budget" hint="Tokens">
                <Input type="number" min={128} max={32768} step={128} value={form.context_long_summary_token_budget} onChange={(event) => update({ context_long_summary_token_budget: event.target.value })} />
              </LabeledField>
              <LabeledField label="Recent Summary Budget" hint="Tokens">
                <Input type="number" min={128} max={32768} step={128} value={form.context_medium_summary_token_budget} onChange={(event) => update({ context_medium_summary_token_budget: event.target.value })} />
              </LabeledField>
            </div>
          </div>
          <div className="rounded-[11px] border border-[#e6e9f0] bg-[#fbfbfc] px-[13px] py-[12px]">
            <p className="text-[12px] font-medium text-[#464c5e]">Roles Included in Conversation History</p>
            <p className="mt-[3px] text-[11px] leading-[16px] text-muted-foreground">Keep at least one role; images enter context only with user messages.</p>
            <div className="mt-[10px] grid gap-[8px] sm:grid-cols-2">
              <SwitchRow label="User Messages" checked={form.context_allowed_roles.includes('user')} onChange={(checked) => update({ context_allowed_roles: toggleContextRole(form.context_allowed_roles, 'user', checked) })} />
              <SwitchRow label="Digital Employee Replies" checked={form.context_allowed_roles.includes('assistant')} onChange={(checked) => update({ context_allowed_roles: toggleContextRole(form.context_allowed_roles, 'assistant', checked) })} />
            </div>
          </div>
          <div className="grid gap-[14px] md:grid-cols-2">
            <LabeledField label="Long-term Summary Prefix" hint="Used when injecting long-term summary messages, up to 200 characters.">
              <Textarea rows={3} maxLength={200} value={form.context_long_summary_prefix} onChange={(event) => update({ context_long_summary_prefix: event.target.value })} />
            </LabeledField>
            <LabeledField label="Recent Summary Prefix" hint="Used when injecting recent summary messages, up to 200 characters.">
              <Textarea rows={3} maxLength={200} value={form.context_medium_summary_prefix} onChange={(event) => update({ context_medium_summary_prefix: event.target.value })} />
            </LabeledField>
          </div>
        </CardContent>
      </Card>
      <Card className="editor-card settings-card">
        <CardHeader><CardTitle className="flex items-center gap-[8px]"><ShieldCheck className="size-[16px]" />Execution isolation and file storage</CardTitle></CardHeader>
        <CardContent className="flex flex-col gap-[16px]">
          <SwitchRow label="Enable SRT sandbox" checked={form.sandbox_enabled} onChange={(next) => update({ sandbox_enabled: next })} hint="Only administrators can change this setting. Saving after enabling or disabling it restarts StaffDeck automatically. Disabled by default." />
          <div className={`whitespace-pre-line rounded-md border px-[12px] py-[10px] text-[12px] leading-[18px] ${sandboxStatus.sandbox_status === 'ready' ? 'border-emerald-200 bg-emerald-50 text-emerald-900' : sandboxStatus.sandbox_status === 'degraded' ? 'border-red-300 bg-red-50 text-red-900' : sandboxStatus.sandbox_status === 'disabled' ? 'border-slate-200 bg-slate-50 text-slate-700' : 'border-amber-200 bg-amber-50 text-amber-900'}`}>
            <div className="font-medium">Sandbox status: {sandboxStatus.sandbox_status === 'ready' ? 'Available' : sandboxStatus.sandbox_status === 'degraded' ? 'Running without isolation (high risk)' : sandboxStatus.sandbox_status === 'disabled' ? 'Disabled' : 'Unavailable'}</div>
            {sandboxStatus.sandbox_status_message && <div>{sandboxStatus.sandbox_status_message}</div>}
            {sandboxStatus.sandbox_status_remediation && <div>{sandboxStatus.sandbox_status_remediation}</div>}
          </div>
          {setupMessage && <div className="whitespace-pre-line rounded-md border border-amber-200 bg-amber-50 px-[12px] py-[10px] text-[12px] leading-[18px] text-amber-900">{setupMessage}</div>}
          {!form.sandbox_enabled && <LabeledField label="File storage directory" hint={`When the sandbox is disabled, StaffDeck saves attachments, task files and generated artifacts here. Leave blank to use the default directory${effectiveStoragePath ? `: ${effectiveStoragePath}` : ''}.`}><Input value={form.harness_storage_path} onChange={(e) => update({ harness_storage_path: e.target.value })} placeholder={effectiveStoragePath || '/data/staffdeck-files'} /></LabeledField>}
          {form.sandbox_enabled && <LabeledField label="Network access" hint="Applies to all Harness/SRT runs. Default networking follows the runtime environment, allowlist permits only listed domains, and deny all blocks external network access.">
            <select className="h-[36px] rounded-md border border-input bg-background px-[10px] text-[13px]" value={form.sandbox_network_mode} onChange={(e) => update({ sandbox_network_mode: e.target.value as UiConfigForm['sandbox_network_mode'] })}>
              <option value="all">Default network access</option><option value="allowlist">Allowlist</option><option value="deny">Deny all</option>
            </select>
          </LabeledField>}
          {form.sandbox_enabled && form.sandbox_network_mode === 'allowlist' && <LabeledField label="Allowed domains" hint="Enter one domain per line. Wildcards such as *.example.com are supported."><Textarea rows={4} value={form.sandbox_allowed_domains} onChange={(e) => update({ sandbox_allowed_domains: e.target.value })} placeholder="api.example.com\n*.internal.example.com" /></LabeledField>}
          <p className="text-[11px] leading-[16px] text-muted-foreground">When the sandbox is disabled, commands remain restricted by the TaskFrame workspace, runtime, and output-size limits, but OS-level SRT isolation is not used.</p>
          {updatedAt && <span className="text-[12px] text-muted-foreground">Last updated: {formatDateOnly(updatedAt)}</span>}
        </CardContent>
      </Card>
      <Card className="editor-card settings-card">
        <CardHeader><CardTitle className="flex items-center gap-[8px]"><KeyRound className="size-[16px]" />Full-access API Key</CardTitle></CardHeader>
        <CardContent className="flex items-center justify-between gap-[20px]">
          <div><p className="text-[13px] font-medium text-[#2f3442]">Full administrator-account access</p><p className="mt-[4px] text-[11px] leading-[17px] text-muted-foreground">Used by the API to query digital employees and resources accessible to the current account. The plaintext key is shown only once when created or rotated.</p></div>
          <UIButton variant="outline" onClick={() => setApiKeyOpen(true)}><KeyRound className="size-[15px]" />Manage keys</UIButton>
        </CardContent>
      </Card>
      <AccountApiKeyDialog account={currentUser} open={apiKeyOpen} onClose={() => setApiKeyOpen(false)} />
    </>
  );
}

export function validateContextSettings(form: UiConfigForm): string | null {
  const tokenBudget = Number(form.context_token_budget);
  const triggerRatio = Number(form.context_compaction_trigger_ratio);
  const recentRoundLimit = Number(form.context_recent_round_limit);
  const longSummaryBudget = Number(form.context_long_summary_token_budget);
  const mediumSummaryBudget = Number(form.context_medium_summary_token_budget);
  const integerValues = [tokenBudget, recentRoundLimit, longSummaryBudget, mediumSummaryBudget];
  if (![...integerValues, triggerRatio].every(Number.isFinite)) {
    return 'Context compaction settings must be numeric';
  }
  if (!integerValues.every(Number.isInteger)) {
    return 'Token budgets and retained rounds must be integers';
  }
  if (tokenBudget < 512 || tokenBudget > 262_144) {
    return 'Context token budget must be between 512 and 262144';
  }
  if (triggerRatio < 0.1 || triggerRatio > 0.95) {
    return 'Compaction trigger ratio must be between 0.10 and 0.95';
  }
  if (recentRoundLimit < 1 || recentRoundLimit > 50) {
    return 'Recent conversation rounds must be between 1 and 50';
  }
  if (
    longSummaryBudget < 128
    || longSummaryBudget > 32_768
    || mediumSummaryBudget < 128
    || mediumSummaryBudget > 32_768
  ) {
    return 'Long-term and recent summary budgets must be between 128 and 32768';
  }
  if (longSummaryBudget + mediumSummaryBudget > tokenBudget) {
    return 'The combined summary budgets cannot exceed the context budget';
  }
  if (form.context_allowed_roles.length === 0) {
    return 'Keep at least one conversation-history role';
  }
  if (!form.context_long_summary_prefix.trim() || !form.context_medium_summary_prefix.trim()) {
    return 'Summary prefixes cannot be empty';
  }
  return null;
}

function toggleContextRole(
  roles: UiConfigForm['context_allowed_roles'],
  role: UiConfigForm['context_allowed_roles'][number],
  checked: boolean,
): UiConfigForm['context_allowed_roles'] {
  if (checked) return roles.includes(role) ? roles : [...roles, role];
  return roles.filter((item) => item !== role);
}

function LabeledField({ label, hint, children }: { label: string; hint?: string; children: ReactNode }) {
  return <label className="flex flex-col gap-[6px]"><span className="text-[12px] font-medium text-[#464c5e]">{label}</span>{hint && <span className="text-[11px] leading-[16px] text-muted-foreground">{hint}</span>}{children}</label>;
}

function SwitchRow({ label, hint, checked, onChange }: { label: string; hint?: string; checked: boolean; onChange: (next: boolean) => void }) {
  return <label className="flex items-center justify-between gap-[16px]"><span><span className="block text-[12px] font-medium text-[#464c5e]">{label}</span>{hint && <span className="mt-[3px] block text-[11px] leading-[16px] text-muted-foreground">{hint}</span>}</span><Switch checked={checked} onCheckedChange={onChange} /></label>;
}

async function waitForApplicationRestart(): Promise<void> {
  await new Promise((resolve) => window.setTimeout(resolve, 1800));
  for (let attempt = 0; attempt < 60; attempt += 1) {
    try {
      await api.get('/api/health');
      return;
    } catch {
      await new Promise((resolve) => window.setTimeout(resolve, 1000));
    }
  }
  throw new Error('StaffDeck restart timed out. Refresh the page manually in a moment.');
}
