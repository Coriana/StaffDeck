import { IdcardOutlined } from '../icons';
import { X as XIcon } from 'lucide-react';
import { useEffect, useId, useMemo, useState } from 'react';
import {
  Button as UIButton,
  Dialog,
  DialogContent,
  DialogTitle,
  Input,
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
  Switch,
  Textarea,
  notify,
} from '@/components/ui';
import { SELECT_TRIGGER_CLASS } from '@/lib/enterprise-ui';
import { parseTags } from '@/lib/utils';
import { api, TENANT_ID } from '../api/client';
import type { EnterpriseAuthUser } from '../auth';
import { employeeDisplayName, employeeProfile, employeeRoleName } from '../employee';
import type { AgentProfileRead } from '../types';
import EmployeeAvatar from './EmployeeAvatar';
import { useEmployeeDetails } from '../hooks/useEmployeeDetails';

type EmployeeProfileFormValues = {
  name: string;
  roleName: string;
  onboardedAt: string;
  description: string;
  personaPrompt: string;
  systemPromptSummary: string;
  workStyles: string[];
  expertiseTags: string[];
  workModes: string[];
  harnessMaxActions: number;
  status: 'active' | 'archived';
  publishedToGallery: boolean;
};

const STYLE_OPTIONS = ['Goal-oriented', 'Evidence-based', 'Traceable actions', 'Organized', 'Process-oriented', 'Risk-aware', 'Prompt follow-up'];
const EXPERTISE_OPTIONS = ['Business Q&A', 'SOP Execution', 'Tool Use', 'Code Search', 'Expense Verification', 'Task Follow-Up', 'Knowledge Maintenance'];
const WORK_MODE_OPTIONS = ['Clarify requirements', 'Gather missing details', 'Run SOPs', 'Find references', 'Run and review', 'Ask before acting', 'Hand off to a human when needed'];

const BLANK_FORM: EmployeeProfileFormValues = {
  name: '',
  roleName: '',
  onboardedAt: '',
  description: '',
  personaPrompt: '',
  systemPromptSummary: '',
  workStyles: [],
  expertiseTags: [],
  workModes: [],
  harnessMaxActions: 32,
  status: 'active',
  publishedToGallery: false,
};

export default function EmployeeProfileEditor({
  agent: inputAgent,
  open,
  onClose,
  onSaved,
  currentUser,
}: {
  agent?: AgentProfileRead | null;
  open: boolean;
  onClose: () => void;
  onSaved?: (agent: AgentProfileRead) => void;
  currentUser?: EnterpriseAuthUser;
}) {
  const agent = useEmployeeDetails(inputAgent, open);
  const [form, setForm] = useState<EmployeeProfileFormValues>(BLANK_FORM);
  const [saving, setSaving] = useState(false);
  const profile = useMemo(() => employeeProfile(agent), [agent]);

  const update = (patch: Partial<EmployeeProfileFormValues>) => setForm((prev) => ({ ...prev, ...patch }));

  useEffect(() => {
    if (!open || !agent) return;
    setForm({
      name: employeeDisplayName(agent),
      roleName: employeeRoleName(agent),
      onboardedAt: profile.onboardedAt === '-' ? new Date().toISOString().slice(0, 10) : profile.onboardedAt,
      description: agent.description || '',
      personaPrompt: agent.persona_prompt || '',
      systemPromptSummary: typeof agent.metadata?.system_prompt_summary === 'string' ? agent.metadata.system_prompt_summary : '',
      workStyles: profile.workStyles,
      expertiseTags: profile.expertiseTags,
      workModes: profile.workModes,
      harnessMaxActions: Math.max(1, Math.min(100, agent.harness_max_actions || 32)),
      status: agent.status === 'archived' ? 'archived' : 'active',
      publishedToGallery: agent.metadata?.published_to_gallery === true,
    });
  }, [agent, open, profile]);

  async function save() {
    if (!agent) return;
    if (!form.name.trim()) {
      notify.error('Enter a name for the digital employee');
      return;
    }
    setSaving(true);
    try {
      const wasPublished = agent.metadata?.published_to_gallery === true;
      const metadata: Record<string, unknown> = {
        ...(agent.metadata || {}),
        blank_onboarding: false,
        role_name: form.roleName.trim(),
        onboarded_at: form.onboardedAt || new Date().toISOString().slice(0, 10),
        system_prompt_summary: form.systemPromptSummary.trim(),
        work_styles: compactTags(form.workStyles),
        expertise_tags: compactTags(form.expertiseTags),
        work_modes: compactTags(form.workModes),
        published_to_gallery: form.publishedToGallery,
      };
      if (form.publishedToGallery && !wasPublished) {
        metadata.gallery_published_at = new Date().toISOString();
        metadata.gallery_published_by = currentUser?.username;
      }
      if (!form.publishedToGallery) {
        delete metadata.gallery_published_at;
        delete metadata.gallery_published_by;
      }

      const saved = await api.put<AgentProfileRead>(`/api/enterprise/agents/${agent.id}`, {
        tenant_id: TENANT_ID,
        name: form.name.trim(),
        description: form.description.trim(),
        ...(agent.metadata?.personal_twin === true ? {} : { persona_prompt: form.personaPrompt.trim() }),
        status: form.status,
        harness_max_actions: Math.max(1, Math.min(100, form.harnessMaxActions || 32)),
        metadata,
      });
      notify.success('Employee profile updated');
      onSaved?.(saved);
      onClose();
      window.dispatchEvent(new Event('ultrarag-enterprise-agent-scope-refresh'));
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Failed to save digital employee profile');
    } finally {
      setSaving(false);
    }
  }

  return (
    <Dialog open={open} onOpenChange={(next) => { if (!next && !saving) onClose(); }}>
      <DialogContent
        aria-describedby={undefined}
        className="employee-profile-modal flex max-h-[calc(100dvh-4rem)] w-[calc(100%-2rem)] flex-col gap-[16px] overflow-hidden rounded-[14px] px-[20px] py-[16px] sm:max-w-[860px]"
      >
        <DialogTitle className="px-[12px] text-[14px] font-normal leading-none text-[#757f9c]">
          {agent ? `Edit Digital Employee Profile: ${employeeDisplayName(agent)}` : 'Edit Digital Employee Profile'}
        </DialogTitle>

        <div className="min-h-0 flex-1 overflow-y-auto px-[12px]">
          <div className="employee-profile-editor">
            <div className="employee-profile-preview">
              <EmployeeAvatar agent={agent} size={92} />
              <div>
                <span className="m-0 block text-[12px] text-muted-foreground">Digital Employee Profile</span>
                <h4 className="mt-[4px] mb-[6px] text-[18px] font-semibold text-[#18181a]">{agent ? employeeDisplayName(agent) : 'Digital Employee'}</h4>
                <span className="m-0 block text-[12px] text-muted-foreground">{profile.roleName}</span>
              </div>
              <span className="employee-profile-preview-icon"><IdcardOutlined /></span>
            </div>

            <div className="employee-profile-form flex flex-col gap-[14px]">
              <div className="employee-profile-form-grid">
                <LabeledField label="Digital Employee Name">
                  <Input value={form.name} placeholder="For example: Default Employee" onChange={(event) => update({ name: event.target.value })} />
                </LabeledField>
                <LabeledField label="Role">
                  <Input value={form.roleName} placeholder="For example: R&D" onChange={(event) => update({ roleName: event.target.value })} />
                </LabeledField>
                <LabeledField label="Start Date">
                  <Input type="date" value={form.onboardedAt} onChange={(event) => update({ onboardedAt: event.target.value })} />
                </LabeledField>
                <LabeledField label="Work Status">
                  <Select value={form.status} onValueChange={(value) => update({ status: value as 'active' | 'archived' })}>
                    <SelectTrigger className={`${SELECT_TRIGGER_CLASS} w-full`}>
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="active">Online</SelectItem>
                      <SelectItem value="archived">Offline</SelectItem>
                    </SelectContent>
                  </Select>
                </LabeledField>
              </div>

              <LabeledField label="Role Description">
                <Textarea rows={3} value={form.description} placeholder="Summarize this employee’s role boundaries, service style, and execution priorities." onChange={(event) => update({ description: event.target.value })} />
              </LabeledField>
              <LabeledField label="Dashboard Summary">
                <Textarea rows={2} value={form.systemPromptSummary} placeholder="System prompt summary shown at the top of the digital employee profile" onChange={(event) => update({ systemPromptSummary: event.target.value })} />
              </LabeledField>
              {agent?.metadata?.personal_twin !== true && (
                <LabeledField label="Role instructions">
                  <Textarea rows={4} value={form.personaPrompt} placeholder="The employee’s role, persona, response style, and execution boundaries in conversations." onChange={(event) => update({ personaPrompt: event.target.value })} />
                </LabeledField>
              )}
              <LabeledField label="Default Model">
                <div className="flex min-h-10 items-center rounded-[10px] border border-[#e3e7f1] bg-[#f7f8fa] px-3 text-[13px] text-[#59627a]">
                  Uses the default model selected in Models
                </div>
                <span className="text-[11px] text-muted-foreground">Changing the default model affects all employees immediately.</span>
              </LabeledField>

              <div className="rounded-[14px] border border-[#e3e7f1] bg-[#fafbfc] p-[14px]">
                <LabeledField label="Maximum actions per turn">
                  <Input
                    type="number"
                    min={1}
                    max={100}
                    step={1}
                    value={form.harnessMaxActions}
                    onChange={(event) => {
                      const next = Number(event.target.value);
                      update({ harnessMaxActions: Number.isFinite(next) ? next : 32 });
                    }}
                  />
                </LabeledField>
                <p className="m-0 mt-[6px] text-[11px] leading-[1.5] text-muted-foreground">
                  Limits this employee's model actions and capability calls in one conversation turn to 1–100. Unfinished work continues in a later turn after the limit is reached.
                </p>
              </div>

              <div className="employee-profile-form-grid is-tags">
                <TagsField label="Focus Areas" value={form.expertiseTags} options={EXPERTISE_OPTIONS} onChange={(next) => update({ expertiseTags: next })} />
                <TagsField label="Work Style" value={form.workStyles} options={STYLE_OPTIONS} onChange={(next) => update({ workStyles: next })} />
                <TagsField label="Work Mode" value={form.workModes} options={WORK_MODE_OPTIONS} onChange={(next) => update({ workModes: next })} />
              </div>

              {agent?.metadata?.personal_twin !== true && (
                <div className="employee-profile-publish">
                  <div>
                    <strong className="text-[13px] text-[#18181a]">Publish to Marketplace</strong>
                    <p className="m-0 mt-[4px] text-[12px] text-muted-foreground">
                      When enabled, other accounts can select this employee in Chat and the Employee Gallery.
                    </p>
                  </div>
                  <Switch aria-label="Publish to Marketplace" checked={form.publishedToGallery} onCheckedChange={(next) => update({ publishedToGallery: next })} />
                </div>
              )}
            </div>
          </div>
        </div>

        <div className="flex items-center justify-end gap-[8px] px-[12px]">
          <UIButton
            variant="outline"
            disabled={saving}
            onClick={onClose}
            className="h-[32px] w-[80px] rounded-[10px] border-[#e3e7f1] bg-white px-[12px] text-[14px] font-normal text-[#464c5e] hover:border-[#e3e7f1] hover:bg-[#f6f6f6] hover:text-[#18181a]"
          >
            Cancel
          </UIButton>
          <UIButton
            disabled={saving}
            onClick={() => void save()}
            className="h-[32px] w-[80px] rounded-[10px] bg-[#18181a] px-[12px] text-[14px] font-normal text-white hover:bg-[#303030]"
          >
            Save
          </UIButton>
        </div>
      </DialogContent>
    </Dialog>
  );
}

function LabeledField({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <label className="flex flex-col gap-[6px]">
      <span className="text-[12px] font-medium text-[#464c5e]">{label}</span>
      {children}
    </label>
  );
}

function TagsField({
  label,
  value,
  options,
  onChange,
}: {
  label: string;
  value: string[];
  options: string[];
  onChange: (next: string[]) => void;
}) {
  const inputId = useId();
  const [draft, setDraft] = useState('');
  const addTags = (raw: string) => {
    const parts = parseTags(raw);
    if (parts.length) onChange(Array.from(new Set([...value, ...parts])));
    setDraft('');
  };
  const removeTag = (tag: string) => onChange(value.filter((item) => item !== tag));
  const suggestions = options.filter((item) => !value.includes(item));

  return (
    <div className="flex flex-col gap-[8px]">
      <label htmlFor={inputId} className="text-[12px] font-medium text-[#464c5e]">{label}</label>
      <div className="flex min-h-[34px] flex-wrap items-center gap-[6px] rounded-[10px] border-[0.5px] border-[#e3e7f1] bg-white px-[8px] py-[5px] transition-colors focus-within:border-[#18181a]">
        {value.map((tag) => (
          <span
            key={tag}
            className="inline-flex items-center gap-[4px] rounded-[6px] bg-[#f2f3f7] px-[8px] py-[2px] text-[12px] text-[#18181a]"
          >
            {tag}
            <button
              type="button"
              aria-label={`Remove ${tag}`}
              onClick={() => removeTag(tag)}
              className="grid place-items-center text-[#858b9c] hover:text-[#18181a]"
            >
              <XIcon className="size-[12px]" />
            </button>
          </span>
        ))}
        <input
          id={inputId}
          autoComplete="off"
          data-1p-ignore="true"
          data-lpignore="true"
          data-bwignore="true"
          value={draft}
          placeholder={value.length ? '' : 'Press Enter to add'}
          onChange={(event) => setDraft(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === 'Enter' || event.key === ',' || event.key === '\uFF0C') {
              event.preventDefault();
              addTags(draft);
            } else if (event.key === 'Backspace' && !draft && value.length) {
              removeTag(value[value.length - 1]);
            }
          }}
          onBlur={() => draft.trim() && addTags(draft)}
          className="h-[22px] min-w-[80px] flex-1 bg-transparent text-[12px] text-[#17191f] outline-none placeholder:text-[#c0c6d4]"
        />
      </div>
      {suggestions.length > 0 && (
        <div className="flex flex-wrap gap-[6px]">
          {suggestions.map((item) => (
            <button
              key={item}
              type="button"
              onClick={() => addTags(item)}
              className="rounded-[6px] border-[0.5px] border-[#e3e7f1] px-[8px] py-[2px] text-[12px] text-[#858b9c] hover:border-[#18181a] hover:text-[#18181a]"
            >
              + {item}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

function compactTags(values: string[] | undefined): string[] {
  return Array.from(new Set((values || []).map((item) => item.trim()).filter(Boolean))).slice(0, 12);
}
