import { ArrowRight, Check, ChevronDown, FileText, FileUp, Link2, LoaderCircle, NotebookPen, UserRoundPen, X } from 'lucide-react';
import { useCallback, useEffect, useRef, useState } from 'react';
import type { ChangeEvent } from 'react';

import { api, ApiError, TENANT_ID } from '@/api/client';
import { Button, Input, Switch, Textarea } from '@/components/ui';
import type { AgentProfileRead } from '@/types';
import TwinDingTalkConnection, {
  dingTalkDocumentAuthorization, type TwinDingTalkStatus,
} from './TwinDingTalkConnection';
import TwinFeishuConnection, { type TwinFeishuStatus } from './TwinFeishuConnection';
import './personal-twin.css';

type LocalMaterial = { name: string; text: string };
type CloudProvider = 'feishu' | 'dingtalk';
type TwinSource = { kind: 'local' | CloudProvider; title: string; url?: string | null; revision?: string | null };
type TwinWorkflow = { name: string; purpose: string; steps: string[] };
type TwinSkill = { name: string; purpose: string; instructions: string };
export type TwinLearningDraft = {
  profile: { focus: string; habits: string; review_with_owner: string };
  workflows: TwinWorkflow[];
  skills: TwinSkill[];
  sources: TwinSource[];
  based_on: string | null;
  auto_sync_cloud?: boolean;
  cloud_provider?: CloudProvider | null;
  discover_feishu?: boolean;
};

const MAX_FILE_CHARACTERS = 262_144;
const LEARNING_ERRORS: Record<string, string> = {
  TWIN_MODEL_REQUIRED: 'Enable a default model in Model Settings before reading materials.',
  TWIN_MATERIALS_REQUIRED: 'Choose local materials or add a Feishu document link.',
  TWIN_FEISHU_CONNECTION_REQUIRED: 'Connect your Feishu account before enabling automatic sync.',
  TWIN_FEISHU_DISCOVERY_REQUIRED: 'Authorize Feishu document discovery before starting automatic learning.',
  TWIN_FEISHU_DISCOVERY_FAILED: 'Could not find recent Feishu documents. Try again.',
  TWIN_FEISHU_NO_WORK_DOCUMENTS: 'No readable Feishu documents you created and edited were found in the last 30 days. You can add files or specify links.',
  TWIN_DINGTALK_CONNECTION_REQUIRED: 'Connect your DingTalk account first.',
  TWIN_DINGTALK_NO_WORK_DOCUMENTS: 'No readable DingTalk text documents you created were edited in the last 30 days. You can also add local files.',
  TWIN_CLOUD_SOURCES_REQUIRED: 'Save your cloud documents before enabling sync.',
  TWIN_MATERIALS_INSUFFICIENT: 'Add an example of work you completed so the model can see how you work.',
  TWIN_LEARNING_FAILED: 'Could not organize the materials. Check the default model and try again.',
  PERSONAL_TWIN_CHANGED: 'The twin changed elsewhere. Read the materials again before applying the sync.',
  PERSONAL_TWIN_ALREADY_EXISTS: 'Each account can create one personal twin.',
};

export function twinLearningError(error: unknown, fallback: string): string {
  if (error instanceof ApiError) return LEARNING_ERRORS[error.code ?? ''] || error.message;
  return fallback;
}

export function twinLearningState(agent?: AgentProfileRead) {
  const state = agent?.metadata?.personal_twin_learning as {
    sources?: TwinSource[];
    synced_at?: string;
    auto_sync_cloud?: boolean;
    cloud_provider?: CloudProvider | null;
    discover_feishu?: boolean;
  } | undefined;
  const sources = Array.isArray(state?.sources) ? state.sources : [];
  const cloudKind = sources.find((source) => source.url)?.kind;
  return {
    sources,
    provider: state?.cloud_provider ?? (cloudKind === 'feishu' || cloudKind === 'dingtalk' ? cloudKind : undefined),
    syncedAt: typeof state?.synced_at === 'string' ? state.synced_at : '',
    autoSyncCloud: state?.auto_sync_cloud === true,
    discoversFeishu: state?.discover_feishu === true,
  };
}

function parseFeishuLinks(text: string): string[] | null {
  try {
    return text.split(/\s+/).filter(Boolean).map((link) => {
      const url = new URL(link);
      if (url.protocol !== 'https:' || url.port || url.username || url.password
          || !/(^|\.)(feishu\.cn|larksuite\.com)$/.test(url.hostname)
          || !/^\/(docx|wiki)\/[A-Za-z0-9]{8,128}\/?$/.test(url.pathname)) {
        throw new Error('Invalid Feishu document link');
      }
      return url.origin + url.pathname.replace(/\/$/, '');
    });
  } catch {
    return null;
  }
}

export default function PersonalTwinLearning({
  agent, saving, onCancel, onConfirm, onExistingTwin,
}: {
  agent?: AgentProfileRead;
  saving: boolean;
  onCancel: () => void;
  onConfirm: (name: string, draft: TwinLearningDraft) => void;
  onExistingTwin?: () => void;
}) {
  const [name, setName] = useState(agent?.name ?? '');
  const [files, setFiles] = useState<LocalMaterial[]>([]);
  const [state] = useState(() => twinLearningState(agent));
  const [links, setLinks] = useState(() => state.sources.flatMap(
    (source) => source.kind === 'feishu' && source.url ? [source.url] : [],
  ));
  const [retained, setRetained] = useState(() => state.sources.filter((source) => source.kind === 'local'));
  const [provider, setProvider] = useState<CloudProvider>(state.provider ?? 'feishu');
  const [feishu, setFeishu] = useState<TwinFeishuStatus | null>(null);
  const [dingtalk, setDingTalk] = useState<TwinDingTalkStatus | null>(null);
  const [dingDocumentAuthorization, setDingDocumentAuthorization] = useState('');
  const connection = provider === 'dingtalk' ? dingtalk : feishu;
  const [autoSyncCloud, setAutoSyncCloud] = useState(state.autoSyncCloud);
  const [addingLinks, setLinkEditorOpen] = useState(false);
  const [linkInput, setLinkInput] = useState('');
  const [draft, setDraft] = useState<TwinLearningDraft | null>(null);
  const [busy, setBusy] = useState<'reading' | 'discovering' | 'opening' | 'cloud' | null>(null);
  const [error, setError] = useState('');
  const fileInput = useRef<HTMLInputElement>(null);
  const generation = useRef<AbortController | null>(null);
  const pendingLinks = addingLinks ? parseFeishuLinks(linkInput) : [];
  const canRead = pendingLinks !== null && files.length + links.length + pendingLinks.length > 0;
  const validDraft = draft && draft.profile.focus.trim() && draft.workflows.every(
    (workflow) => workflow.name.trim() && workflow.purpose.trim()
      && workflow.steps.filter((step) => step.trim()).length >= 2
      && workflow.steps.filter((step) => step.trim()).length <= 8,
  ) && draft.skills.every(
    (skill) => skill.name.trim() && skill.purpose.trim() && skill.instructions.trim(),
  );

  useEffect(() => () => generation.current?.abort(), []);
  const updateFeishuStatus = useCallback((status: TwinFeishuStatus) => {
    setFeishu(status);
    if (status.cloud) setAutoSyncCloud(status.cloud.enabled);
  }, []);
  const updateDingTalkStatus = useCallback((status: TwinDingTalkStatus) => {
    setDingTalk(status);
    if (status.cloud) setAutoSyncCloud(status.cloud.enabled);
  }, []);

  function selectProvider(next: CloudProvider) {
    setProvider(next);
    setError('');
    setLinkEditorOpen(false);
    setDingDocumentAuthorization('');
  }

  async function openFiles(event: ChangeEvent<HTMLInputElement>) {
    const selected = Array.from(event.currentTarget.files ?? []);
    event.currentTarget.value = '';
    if (!selected.length) return;
    setError('');
    setBusy('opening');
    try {
      const next = new Map(files.map((file) => [file.name, file]));
      for (const file of selected) {
        if (!/\.(txt|md|markdown)$/i.test(file.name)) {
          throw new Error('Choose a TXT or Markdown file.');
        }
        if (file.size > MAX_FILE_CHARACTERS * 4 + 3) {
          throw new Error('This file is too long. Split it into smaller text files.');
        }
        const text = new TextDecoder('utf-8', { fatal: true }).decode(await file.arrayBuffer()).trim();
        if (!text) throw new Error('The selected file has no readable text.');
        if (Array.from(text).length > MAX_FILE_CHARACTERS) {
          throw new Error('This file is too long. Split it into smaller text files.');
        }
        next.set(file.name, { name: file.name, text });
      }
      setFiles(Array.from(next.values()));
    } catch (cause) {
      setError(cause instanceof Error && cause.constructor === Error
        ? cause.message
        : 'Could not read the file. Choose a UTF-8 text file.');
    } finally {
      setBusy(null);
    }
  }

  function addLinks() {
    if (!pendingLinks?.length) return;
    setError('');
    setLinks((current) => Array.from(new Set([...current, ...pendingLinks])));
    setLinkInput('');
    setLinkEditorOpen(false);
  }

  async function toggleCloudSync(next: boolean) {
    setError('');
    const savedUrls = state.sources.flatMap((source) => source.url ? [source.url] : []);
    const usingSavedLinks = provider === 'dingtalk' ? state.provider === 'dingtalk'
      : savedUrls.length === links.length && links.every((url) => savedUrls.includes(url));
    if (!agent || (next && !usingSavedLinks)) {
      setAutoSyncCloud(next);
      return;
    }
    setBusy('cloud');
    try {
      const cloud = await api.put<NonNullable<TwinFeishuStatus['cloud']>>(
        `/api/enterprise/agents/${encodeURIComponent(agent.id)}/personal-twin/cloud`,
        { tenant_id: agent.tenant_id, enabled: next },
      );
      setAutoSyncCloud(cloud.enabled);
      if (provider === 'dingtalk') setDingTalk((current) => current ? { ...current, cloud } : current);
      else setFeishu((current) => current ? { ...current, cloud } : current);
    } catch (cause) {
      setError(twinLearningError(cause, 'Could not save cloud sync settings. Try again.'));
    } finally {
      setBusy(null);
    }
  }

  async function readMaterials(discover = false) {
    if (busy || (!discover && !canRead)) return;
    const useDingtalk = provider === 'dingtalk' && (discover || state.provider === 'dingtalk');
    const enteredLinks = discover || provider === 'dingtalk' ? [] : pendingLinks ?? [];
    const urls = provider === 'feishu' ? Array.from(new Set([...links, ...enteredLinks])) : [];
    if (enteredLinks.length) {
      setLinks(urls);
      setLinkInput('');
      setLinkEditorOpen(false);
    }
    const controller = new AbortController();
    generation.current = controller;
    setBusy(discover ? 'discovering' : 'reading');
    setError('');
    setDingDocumentAuthorization('');
    try {
      const query = agent ? `?agent_id=${encodeURIComponent(agent.id)}` : '';
      const result = await api.postWithSignal<TwinLearningDraft>(
        `/api/enterprise/agents/personal-twin/prepare${query}`,
        {
          tenant_id: agent?.tenant_id ?? TENANT_ID,
          files,
          feishu_urls: urls,
          retained_local_titles: retained.map((source) => source.title),
          auto_sync_cloud: autoSyncCloud || (discover && (useDingtalk
            ? state.provider !== 'dingtalk' : !state.discoversFeishu)),
          ...(useDingtalk ? { cloud_provider: 'dingtalk' } : discover ? { discover_feishu: true } : {}),
          locale: 'en-US',
        },
        controller.signal,
      );
      if (!controller.signal.aborted) setDraft(result);
    } catch (cause) {
      if (!controller.signal.aborted) {
        const authorization = useDingtalk ? dingTalkDocumentAuthorization(cause) : '';
        if (authorization) setDingDocumentAuthorization(authorization);
        else setError(twinLearningError(cause, 'Could not read the work materials. Try again.'));
        if (cause instanceof ApiError && cause.code === 'PERSONAL_TWIN_ALREADY_EXISTS') {
          onExistingTwin?.();
        }
      }
    } finally {
      if (!controller.signal.aborted) setBusy(null);
    }
  }

  function confirm() {
    if (!draft || !validDraft || !name.trim()) return;
    onConfirm(name.trim(), {
      ...draft,
      workflows: draft.workflows.map((workflow) => ({
        ...workflow, steps: workflow.steps.map((step) => step.trim()).filter(Boolean),
      })),
    });
  }

  const localNames = new Set(files.map((file) => file.name));
  const savedCloudSources = new Map(state.sources.map((source) => [source.url, source]));
  const cloudUrls = provider === 'dingtalk'
    ? state.sources.flatMap((source) => source.kind === 'dingtalk' && source.url ? [source.url] : [])
    : links;
  const rows = [
    ...retained.filter((source) => !localNames.has(source.title)).map((source) => ({
      key: `retained:${source.title}`, title: source.title,
      hint: 'Imported', cloud: false,
      remove: () => setRetained((current) => current.filter((item) => item !== source)),
    })),
    ...files.map((file) => ({
      key: `file:${file.name}`, title: file.name, hint: '', cloud: false,
      remove: () => {
        setFiles((current) => current.filter((item) => item !== file));
        setRetained((current) => current.filter((item) => item.title !== file.name));
      },
    })),
    ...cloudUrls.map((url) => {
      const saved = savedCloudSources.get(url);
      const latest = connection?.cloud?.documents[url];
      const changed = latest?.revision && saved && latest.revision !== saved.revision;
      return {
        key: url, title: saved?.title ?? url, cloud: true,
        hint: latest?.available === false ? 'Temporarily unavailable' : changed ? 'Updated in Feishu' : '',
        remove: provider === 'feishu' ? () => setLinks((current) => current.filter((item) => item !== url)) : undefined,
      };
    }),
  ];
  const pendingUpdate = connection?.cloud?.learning_draft;
  const automaticUpdateLabel = provider === 'dingtalk' ? 'Learn from DingTalk updates automatically' : 'Learn from Feishu updates automatically';
  return (
    <div className="grid min-w-0 gap-4">
      <div className="personal-twin-intro">
        <span className="personal-twin-intro-mark">
          <UserRoundPen size={20} aria-hidden="true" />
        </span>
        <div className="min-w-0">
          <h3>
            {draft ? 'Review what your twin learned' : 'Learn how you work'}
          </h3>
          <p>
            {draft
              ? 'Review the work, habits, and procedures your twin should use.'
              : 'Learn a work profile, SOPs, and skills from Feishu, DingTalk, or local materials.'}
          </p>
        </div>
      </div>

      {draft ? (
        <>
          {!agent && (
            <label className="personal-twin-sources grid gap-2 px-4 py-3 text-sm font-medium">
              Twin name
              <Input value={name} onChange={(event) => setName(event.target.value)} maxLength={120} />
            </label>
          )}
          <LearningReview draft={draft} onChange={setDraft} />
          <details className="personal-twin-artifact">
            <summary className="text-sm font-medium">
              <span>Sources <span className="personal-twin-source-count">{draft.sources.length}</span></span>
              <ChevronDown className="personal-twin-artifact-chevron text-muted-foreground" size={15} aria-hidden="true" />
            </summary>
            <ul className="mt-2 grid max-h-40 list-none gap-1 overflow-y-auto p-0 text-xs text-muted-foreground">
              {draft.sources.map((source, index) => (
                <li key={`${source.url ?? source.title}:${index}`} className="break-words">{source.title}</li>
              ))}
            </ul>
          </details>
          {(draft.discover_feishu || draft.cloud_provider === 'dingtalk') && (
            <div className="personal-twin-learning-setting">
              <div>
                <p className="m-0 font-medium">{automaticUpdateLabel}</p>
                <p className="m-0 mt-1 text-xs text-muted-foreground">Prepare a draft update for review when new content is available.</p>
              </div>
              <Switch
                checked={draft.auto_sync_cloud === true}
                disabled={saving}
                onCheckedChange={(enabled) => setDraft({ ...draft, auto_sync_cloud: enabled })}
                aria-label={automaticUpdateLabel}
              />
            </div>
          )}
        </>
      ) : (
        <>
          <section aria-label="Work materials" className="personal-twin-sources">
            <div className="personal-twin-sources-header">
              <h4>
                Work materials
                {rows.length > 0 && <span className="personal-twin-source-count">{rows.length}</span>}
              </h4>
              <input
                ref={fileInput}
                type="file"
                multiple
                accept=".txt,.md,.markdown"
                onChange={(event) => void openFiles(event)}
                hidden
              />
              <div className="flex flex-wrap items-center gap-2">
                <Button size="sm" variant="ghost" disabled={!!busy} onClick={() => fileInput.current?.click()}>
                  <FileUp size={16} aria-hidden="true" />
                  Add files
                </Button>
                {provider === 'feishu' && <Button
                  size="sm" variant="ghost" disabled={!!busy} aria-expanded={addingLinks}
                  onClick={() => setLinkEditorOpen(!addingLinks)}
                >
                  <Link2 size={16} aria-hidden="true" />
                  Specify links
                </Button>}
              </div>
            </div>
            <div className="personal-twin-sources-body">
              {!state.provider && (
                <fieldset className="personal-twin-providers" disabled={!!busy}>
                  <legend>Cloud document source</legend>
                  <label>
                    <input type="radio" name="twin-cloud-provider" checked={provider === 'feishu'}
                      onChange={() => selectProvider('feishu')} />
                    <span className="personal-twin-provider-option">
                      <FileText size={17} aria-hidden="true" />
                      <span>Feishu</span>
                      <Check size={15} className="personal-twin-provider-check" aria-hidden="true" />
                    </span>
                  </label>
                  <label>
                    <input type="radio" name="twin-cloud-provider" checked={provider === 'dingtalk'}
                      onChange={() => selectProvider('dingtalk')} />
                    <span className="personal-twin-provider-option">
                      <NotebookPen size={17} aria-hidden="true" />
                      <span>DingTalk</span>
                      <Check size={15} className="personal-twin-provider-check" aria-hidden="true" />
                    </span>
                  </label>
                </fieldset>
              )}
              {provider === 'dingtalk' ? (
                <TwinDingTalkConnection
                  tenantId={agent?.tenant_id ?? TENANT_ID}
                  agentId={agent?.id}
                  status={dingtalk}
                  onStatus={updateDingTalkStatus}
                  disabled={!!busy}
                  onAutoLearn={() => void readMaterials(true)}
                  reading={busy === 'discovering'}
                  documentAuthorization={dingDocumentAuthorization}
                />
              ) : (
                <TwinFeishuConnection
                  tenantId={agent?.tenant_id ?? TENANT_ID}
                  agentId={agent?.id}
                  status={feishu}
                  onStatus={updateFeishuStatus}
                  disabled={!!busy}
                  onAutoLearn={() => void readMaterials(true)}
                  reading={busy === 'discovering'}
                  manualLinks={addingLinks || links.length > 0}
                />
              )}
              {pendingUpdate && (
                <div className="personal-twin-learning-setting">
                  <span className="font-medium">{provider === 'dingtalk' ? 'DingTalk documents have updates to review' : 'A Feishu update is ready for review'}</span>
                  <Button size="sm" variant="outline" disabled={!!busy} onClick={() => setDraft(pendingUpdate)}>
                    Review update
                  </Button>
                </div>
              )}
              {addingLinks && (
                <div className="personal-twin-link-editor grid gap-2 p-3">
                  <Textarea
                    rows={2} aria-label="Feishu document links" value={linkInput}
                    aria-invalid={pendingLinks === null || undefined}
                    aria-describedby={pendingLinks === null ? 'twin-feishu-link-error' : undefined}
                    placeholder="Paste one Feishu link per line"
                    onChange={(event) => setLinkInput(event.target.value)} autoFocus
                  />
                  {pendingLinks === null && (
                    <p id="twin-feishu-link-error" className="m-0 text-xs text-destructive">
                      Add a Feishu document or Wiki link.
                    </p>
                  )}
                  <Button
                    size="sm" variant="outline" className="justify-self-end"
                    disabled={!pendingLinks?.length || !!busy}
                    onClick={addLinks}
                  >
                    Add to list
                  </Button>
                </div>
              )}
              {rows.length > 0 ? (
                <ul className="personal-twin-source-list">
                  {rows.map((row) => (
                    <li key={row.key} className="flex min-w-0 items-center gap-2 px-3 py-1.5">
                      {row.cloud ? <Link2 size={15} className="shrink-0 text-muted-foreground" aria-hidden="true" />
                        : <FileText size={15} className="shrink-0 text-muted-foreground" aria-hidden="true" />}
                      <span className="min-w-0 flex-1 truncate text-sm" title={row.title}>{row.title}</span>
                      {row.hint && <span className="text-xs text-muted-foreground">{row.hint}</span>}
                      {row.remove && <Button
                        size="icon-sm"
                        variant="ghost"
                        disabled={!!busy}
                        aria-label={`${'Remove'} ${row.title}`}
                        onClick={row.remove}
                      >
                        <X size={15} aria-hidden="true" />
                      </Button>}
                    </li>
                  ))}
                </ul>
              ) : null}
              {(cloudUrls.length > 0 || autoSyncCloud) && (
                <div className="flex items-center justify-between gap-3 border-t pt-3">
                  <div className="min-w-0">
                    <p className="m-0 text-sm font-medium">
                      {state.discoversFeishu || provider === 'dingtalk' ? automaticUpdateLabel : 'Sync cloud document status automatically'}
                    </p>
                    <p className="m-0 mt-1 text-xs leading-5 text-muted-foreground">
                      {state.discoversFeishu || provider === 'dingtalk'
                        ? 'Prepare a draft update for review when new content is available.'
                        : 'Check selected Feishu documents every hour. Review what your twin learns before applying it.'}
                    </p>
                  </div>
                  <Switch
                    checked={autoSyncCloud} onCheckedChange={(next) => void toggleCloudSync(next)}
                    disabled={!!busy || (!autoSyncCloud && !connection?.connected)}
                    aria-label={state.discoversFeishu || provider === 'dingtalk' ? automaticUpdateLabel : 'Sync cloud document status automatically'}
                  />
                </div>
              )}
            </div>
          </section>
        </>
      )}
      {error && <p role="alert" className="m-0 rounded-lg bg-red-50 px-3 py-2 text-sm text-red-900">{error}</p>}
      <div className="personal-twin-actions">
        {!draft && addingLinks && !canRead && pendingLinks !== null && (
          <p id="twin-material-selection-hint" role="status" className="m-0 mr-auto text-xs text-muted-foreground">
            Add a Feishu document link or upload a file to continue.
          </p>
        )}
        <Button variant="outline" disabled={saving} onClick={onCancel}>Cancel</Button>
        {draft ? (
          <>
            <Button variant="outline" disabled={saving} onClick={() => { setError(''); setDraft(null); }}>
              Back to materials
            </Button>
            <Button
              className="personal-twin-primary"
              disabled={saving || !validDraft || !name.trim()}
              onClick={confirm}
            >
              {saving ? 'Saving…' : agent ? 'Apply sync' : 'Create a personal twin'}
              {saving ? <LoaderCircle className="animate-spin motion-reduce:animate-none" aria-hidden="true" />
                : <ArrowRight aria-hidden="true" />}
            </Button>
          </>
        ) : (canRead || addingLinks) && (
          <Button
            className="personal-twin-primary"
            disabled={!canRead || !!busy}
            aria-describedby={!canRead
              ? pendingLinks === null ? 'twin-feishu-link-error' : 'twin-material-selection-hint'
              : undefined}
            onClick={() => void readMaterials()}
          >
            {busy === 'reading' ? 'Reading and organizing materials…' : 'Read work materials'}
            {busy === 'reading' ? <LoaderCircle className="animate-spin motion-reduce:animate-none" aria-hidden="true" />
              : <ArrowRight aria-hidden="true" />}
          </Button>
        )}
      </div>
    </div>
  );
}

function LearningReview({
  draft, onChange,
}: {
  draft: TwinLearningDraft;
  onChange: (draft: TwinLearningDraft) => void;
}) {
  const profileFields = [
    ['focus', 'Main responsibilities'],
    ['habits', 'Working and communication habits'],
    ['review_with_owner', 'When to check with the owner'],
  ] as const;
  return (
    <div className="grid min-w-0 gap-4">
      <fieldset className="personal-twin-profile">
        <legend>Work profile</legend>
        {profileFields.map(([field, label]) => (
          <label key={field} className="grid gap-1.5 text-sm font-medium">
            {label}
            <Textarea
              rows={2}
              value={draft.profile[field]}
              maxLength={2000}
              onChange={(event) => onChange({ ...draft, profile: { ...draft.profile, [field]: event.target.value } })}
            />
          </label>
        ))}
      </fieldset>
      <div className="grid min-w-0 items-start gap-4 min-[600px]:grid-cols-2">
        <section aria-label="SOP" className="grid min-w-0 gap-2">
          <h4 className="m-0 text-sm font-semibold">Reusable SOPs</h4>
          {draft.workflows.length === 0 && <p className="m-0 text-xs text-muted-foreground">No reusable procedures were found in the materials.</p>}
          {draft.workflows.map((workflow, index) => (
            <LearnedArtifact
              key={index}
              name={workflow.name}
              purpose={workflow.purpose}
              instructions={workflow.steps.join('\n')}
              instructionsLabel="Procedure steps (2–8, one per line)"
              onChange={(name, purpose, instructions) => onChange({
                ...draft,
                workflows: draft.workflows.map((item, i) => (
                  i === index ? { name, purpose, steps: instructions.split('\n') } : item
                )),
              })}
              onRemove={() => onChange({ ...draft, workflows: draft.workflows.filter((_, i) => i !== index) })}
            />
          ))}
        </section>
        <section aria-label="Skills" className="grid min-w-0 gap-2">
          <h4 className="m-0 text-sm font-semibold">Reusable skills</h4>
          {draft.skills.length === 0 && <p className="m-0 text-xs text-muted-foreground">No reusable templates or methods were found in the materials.</p>}
          {draft.skills.map((skill, index) => (
            <LearnedArtifact
              key={index}
              {...skill}
              instructionsLabel="Skill instructions"
              onChange={(name, purpose, instructions) => onChange({
                ...draft,
                skills: draft.skills.map((item, i) => i === index ? { name, purpose, instructions } : item),
              })}
              onRemove={() => onChange({ ...draft, skills: draft.skills.filter((_, i) => i !== index) })}
            />
          ))}
        </section>
      </div>
    </div>
  );
}

function LearnedArtifact({
  name, purpose, instructions, instructionsLabel, onChange, onRemove,
}: {
  name: string;
  purpose: string;
  instructions: string;
  instructionsLabel: string;
  onChange: (name: string, purpose: string, instructions: string) => void;
  onRemove: () => void;
}) {
  return (
    <details className="personal-twin-artifact">
      <summary className="text-sm font-medium">
        <span className="min-w-0 break-words">{name || 'Untitled'}</span>
        <ChevronDown className="personal-twin-artifact-chevron shrink-0 text-muted-foreground transition-transform motion-reduce:transition-none" size={15} aria-hidden="true" />
      </summary>
      <div className="mt-3 grid gap-2">
        <label className="grid gap-1 text-xs">Name
          <Input maxLength={160} value={name} onChange={(event) => onChange(event.target.value, purpose, instructions)} />
        </label>
        <label className="grid gap-1 text-xs">When to use it
          <Textarea rows={2} maxLength={2000} value={purpose} onChange={(event) => onChange(name, event.target.value, instructions)} />
        </label>
        <label className="grid gap-1 text-xs">{instructionsLabel}
          <Textarea rows={4} value={instructions} onChange={(event) => onChange(name, purpose, event.target.value)} />
        </label>
        <Button className="justify-self-end" variant="ghost" size="sm" onClick={onRemove}>Remove this item</Button>
      </div>
    </details>
  );
}
