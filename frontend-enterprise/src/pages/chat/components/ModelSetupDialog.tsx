import { useEffect, useState, type ReactNode } from 'react';
import { AlertCircle, CheckCircle2, ExternalLink, FlaskConical, Settings2 } from 'lucide-react';

import { api } from '@/api/client';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  Input,
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui';
import { Button } from '@/components/ui/button';
import { notify } from '@/components/ui/app-toast';
import type { ModelConfigRead } from '@/types';

type ModelSetupDialogProps = {
  open: boolean;
  tenantId: string;
  canConfigure: boolean;
  onOpenChange: (open: boolean) => void;
  onConfigured: (model: ModelConfigRead) => void;
};

type ModelSetupForm = {
  name: string;
  apiProtocol: 'openai_chat_completions' | 'openai_responses' | 'anthropic_messages' | 'gemini_generate_content';
  baseUrl: string;
  model: string;
  apiKey: string;
  temperature: string;
  maxOutputTokens: string;
};

type TestResult = {
  success: boolean;
  message: string;
} | null;

const INITIAL_FORM: ModelSetupForm = {
  name: 'Default Model',
  apiProtocol: 'openai_chat_completions',
  baseUrl: '',
  model: '',
  apiKey: '',
  temperature: '0.2',
  maxOutputTokens: '8192',
};

export default function ModelSetupDialog({
  open,
  tenantId,
  canConfigure,
  onOpenChange,
  onConfigured,
}: ModelSetupDialogProps) {
  const [form, setForm] = useState<ModelSetupForm>(INITIAL_FORM);
  const [savedModelId, setSavedModelId] = useState('');
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState<TestResult>(null);
  const [availableProtocols, setAvailableProtocols] = useState<ModelSetupForm['apiProtocol'][]>(['openai_chat_completions']);

  useEffect(() => {
    if (!open) return;
    setForm(INITIAL_FORM);
    setSavedModelId('');
    setTesting(false);
    setTestResult(null);
    void api
      .get<{ protocols: ModelSetupForm['apiProtocol'][] }>(`/api/enterprise/model-configs/protocols?tenant_id=${encodeURIComponent(tenantId)}`)
      .then((result) => setAvailableProtocols(result.protocols));
  }, [open, tenantId]);

  const updateForm = <K extends keyof ModelSetupForm>(key: K, value: ModelSetupForm[K]) => {
    setForm((current) => ({ ...current, [key]: value }));
    setTestResult(null);
  };

  async function saveAndTest() {
    const name = form.name.trim();
    const model = form.model.trim();
    if (!name || !model) {
      notify.error('Enter a configuration name and Model');
      return;
    }
    const temperature = Number(form.temperature);
    const maxOutputTokens = Number(form.maxOutputTokens);
    if (!Number.isFinite(temperature) || !Number.isFinite(maxOutputTokens)) {
      notify.error('Temperature and Max Tokens must be numeric');
      return;
    }

    setTesting(true);
    setTestResult(null);
    try {
      const payload = {
        tenant_id: tenantId,
        name,
        api_protocol: form.apiProtocol,
        base_url: form.baseUrl.trim() || undefined,
        api_key: form.apiKey || undefined,
        model,
        temperature,
        max_output_tokens: maxOutputTokens,
        is_default: true,
        enabled: true,
      };
      const saved = savedModelId
        ? await api.put<ModelConfigRead>(
          `/api/enterprise/model-configs/${savedModelId}?verify_before_save=true`,
          payload,
        )
        : await api.post<ModelConfigRead>(
          '/api/enterprise/model-configs?verify_before_save=true',
          payload,
        );
      setSavedModelId(saved.id);
      setTestResult({ success: true, message: 'Model connection succeeded.' });
      onConfigured(saved);
    } catch (error) {
      setTestResult({
        success: false,
        message: error instanceof Error ? error.message : 'Model saving or connection test failed. Check the configuration and try again.',
      });
    } finally {
      setTesting(false);
    }
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[calc(100dvh-32px)] overflow-y-auto sm:max-w-[680px]">
        <DialogHeader>
          <div className="mb-[8px] grid size-[40px] place-items-center rounded-[8px] bg-[#f2f6ff] text-[#1a71ff]">
            <Settings2 className="size-[20px]" />
          </div>
          <DialogTitle>Model Configuration Required</DialogTitle>
          <DialogDescription>
            No usable model is available. After the configuration passes the connection test, you can send chats and run tasks.
          </DialogDescription>
        </DialogHeader>

        {canConfigure ? (
          <div className="grid gap-[14px] py-[4px] sm:grid-cols-2">
            <LabeledField label="Configuration Name">
              <Input value={form.name} onChange={(event) => updateForm('name', event.target.value)} />
            </LabeledField>
            <LabeledField label="API Protocol">
              <Select
                value={form.apiProtocol}
                onValueChange={(value) => updateForm('apiProtocol', value as ModelSetupForm['apiProtocol'])}
              >
                <SelectTrigger><SelectValue /></SelectTrigger>
                <SelectContent>
                  {availableProtocols.includes('openai_chat_completions') && (
                    <SelectItem value="openai_chat_completions">OpenAI Chat Completions</SelectItem>
                  )}
                  {availableProtocols.includes('openai_responses') && (
                    <SelectItem value="openai_responses">OpenAI Responses API</SelectItem>
                  )}
                  {availableProtocols.includes('anthropic_messages') && (
                    <SelectItem value="anthropic_messages">Anthropic Messages</SelectItem>
                  )}
                  {availableProtocols.includes('gemini_generate_content') && (
                    <SelectItem value="gemini_generate_content">Gemini Generate Content</SelectItem>
                  )}
                </SelectContent>
              </Select>
            </LabeledField>
            <LabeledField label="Base URL">
              <Input
                value={form.baseUrl}
                placeholder={form.apiProtocol === 'openai_chat_completions' || form.apiProtocol === 'openai_responses'
                  ? 'e.g. https://llm-center.modelbest.cn/llm/v1'
                  : 'e.g. https://llm-center.modelbest.cn/llm'}
                onChange={(event) => updateForm('baseUrl', event.target.value)}
              />
            </LabeledField>
            <LabeledField label="Model">
              <Input
                value={form.model}
                placeholder="For example, gpt-4o"
                onChange={(event) => updateForm('model', event.target.value)}
              />
            </LabeledField>
            <LabeledField label="API Key">
              <Input
                type="password"
                value={form.apiKey}
                placeholder={savedModelId ? 'Leave blank to keep unchanged' : 'sk-...'}
                onChange={(event) => updateForm('apiKey', event.target.value)}
              />
            </LabeledField>
            <div className="grid grid-cols-2 gap-[12px]">
              <LabeledField label="Temperature">
                <Input
                  type="number"
                  min={0}
                  max={2}
                  step={0.1}
                  value={form.temperature}
                  onChange={(event) => updateForm('temperature', event.target.value)}
                />
              </LabeledField>
              <LabeledField label="Max Tokens">
                <Input
                  type="number"
                  min={128}
                  max={32000}
                  value={form.maxOutputTokens}
                  onChange={(event) => updateForm('maxOutputTokens', event.target.value)}
                />
              </LabeledField>
            </div>
          </div>
        ) : (
          <div className="flex items-start gap-[10px] rounded-[8px] border border-[#f0d9a8] bg-[#fffaf0] p-[12px] text-[13px] text-[#7b5c16]">
            <AlertCircle className="mt-[1px] size-[16px] shrink-0" />
            <span>This account does not have model management permission. Contact an administrator to configure and test the model.</span>
          </div>
        )}

        {testResult && (
          <div
            className={testResult.success
              ? 'flex items-start gap-[10px] rounded-[8px] border border-[#b7e4c7] bg-[#f0fbf4] p-[12px] text-[13px] text-[#247447]'
              : 'flex items-start gap-[10px] rounded-[8px] border border-[#f2c4c4] bg-[#fff5f5] p-[12px] text-[13px] text-[#b42318]'}
          >
            {testResult.success
              ? <CheckCircle2 className="mt-[1px] size-[16px] shrink-0" />
              : <AlertCircle className="mt-[1px] size-[16px] shrink-0" />}
            <span className="min-w-0 wrap-break-word">{testResult.message}</span>
          </div>
        )}

        <DialogFooter className={`gap-[8px] ${canConfigure ? 'sm:justify-between' : 'sm:justify-end'}`}>
          {canConfigure && (
            <Button
              type="button"
              variant="outline"
              onClick={() => window.open('/enterprise/models', '_blank', 'noopener,noreferrer')}
            >
              <ExternalLink className="size-[15px]" />
              Open Model Management
            </Button>
          )}
          <div className="flex justify-end gap-[8px]">
            <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
              {testResult?.success ? 'Back to Chat' : 'Configure Later'}
            </Button>
            {canConfigure && !testResult?.success && (
              <Button type="button" disabled={testing} onClick={() => void saveAndTest()}>
                <FlaskConical className="size-[15px]" />
                {testing ? 'Testing' : savedModelId ? 'Save and Test Again' : 'Save and Test'}
              </Button>
            )}
          </div>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function LabeledField({ label, children }: { label: string; children: ReactNode }) {
  return (
    <label className="flex min-w-0 flex-col gap-[6px]">
      <span className="text-[12px] font-medium text-[#464c5e]">{label}</span>
      {children}
    </label>
  );
}
