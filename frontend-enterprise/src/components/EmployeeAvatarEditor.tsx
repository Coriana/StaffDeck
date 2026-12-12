import { CheckOutlined, UploadOutlined } from '../icons';
import {
  Button,
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  notify,
} from '@/components/ui';
import { useEffect, useRef, useState } from 'react';
import { api, TENANT_ID } from '../api/client';
import {
  EMPLOYEE_AVATAR_PRESETS,
  employeeDisplayName,
  employeeProfile,
  type EmployeeProfile,
} from '../employee';
import type { AgentProfileRead } from '../types';
import EmployeeAvatar from './EmployeeAvatar';
import { useEmployeeDetails } from '../hooks/useEmployeeDetails';

const MAX_INPUT_IMAGE_BYTES = 5 * 1024 * 1024;
const AVATAR_CANVAS_SIZE = 360;

type AvatarDraft = Pick<EmployeeProfile, 'avatarKind' | 'avatarImage' | 'avatarPreset' | 'avatarText' | 'avatarTone'>;

export default function EmployeeAvatarEditor({
  agent: inputAgent,
  open,
  onClose,
  onSaved,
}: {
  agent?: AgentProfileRead | null;
  open: boolean;
  onClose: () => void;
  onSaved?: (agent: AgentProfileRead) => void;
}) {
  const agent = useEmployeeDetails(inputAgent, open);
  const inputRef = useRef<HTMLInputElement | null>(null);
  const [mode, setMode] = useState<'preset' | 'upload'>('preset');
  const [selectedPreset, setSelectedPreset] = useState(EMPLOYEE_AVATAR_PRESETS[0].key);
  const [uploadedImage, setUploadedImage] = useState('');
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    if (!open || !agent) return;
    const profile = employeeProfile(agent);
    setMode(profile.avatarKind);
    setSelectedPreset(profile.avatarPreset || EMPLOYEE_AVATAR_PRESETS[0].key);
    setUploadedImage(profile.avatarImage || '');
  }, [agent, open]);

  const selected = EMPLOYEE_AVATAR_PRESETS.find((item) => item.key === selectedPreset) || EMPLOYEE_AVATAR_PRESETS[0];
  const profile: AvatarDraft = mode === 'upload' && uploadedImage
    ? {
      avatarKind: 'upload',
      avatarImage: uploadedImage,
      avatarPreset: selected.key,
      avatarText: selected.text,
      avatarTone: selected.tone,
    }
    : {
      avatarKind: 'preset',
      avatarImage: '',
      avatarPreset: selected.key,
      avatarText: selected.text,
      avatarTone: selected.tone,
    };

  async function handleUpload(file: File | undefined) {
    if (!file) return;
    try {
      const dataUrl = await fileToAvatarDataUrl(file);
      setUploadedImage(dataUrl);
      setMode('upload');
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Failed to Load Avatar');
    } finally {
      if (inputRef.current) inputRef.current.value = '';
    }
  }

  async function save() {
    if (!agent) return;
    setSaving(true);
    try {
      const metadata = { ...(agent.metadata || {}) };
      metadata.avatar_kind = profile.avatarKind;
      metadata.avatar_preset = profile.avatarPreset;
      metadata.avatar_text = profile.avatarText;
      metadata.avatar_tone = profile.avatarTone;
      if (profile.avatarKind === 'upload' && profile.avatarImage) {
        metadata.avatar_image = profile.avatarImage;
      } else {
        delete metadata.avatar_image;
      }

      const saved = await api.put<AgentProfileRead>(`/api/enterprise/agents/${agent.id}`, {
        tenant_id: TENANT_ID,
        metadata,
      });
      notify.success('Employee Avatar Updated');
      onSaved?.(saved);
      onClose();
      window.dispatchEvent(new Event('ultrarag-enterprise-agent-scope-refresh'));
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Failed to save avatar');
    } finally {
      setSaving(false);
    }
  }

  return (
    <Dialog open={open} onOpenChange={(next) => { if (!next && !saving) onClose(); }}>
      <DialogContent
        aria-describedby={undefined}
        className="flex max-h-[calc(100dvh-4rem)] w-[calc(100%-2rem)] flex-col gap-4 overflow-hidden rounded-[14px] px-5 py-4 sm:max-w-[680px]"
      >
        <DialogHeader className="px-3">
          <DialogTitle className="text-sm font-normal leading-none text-[#757f9c]">
            {agent ? `Settingsavatar: ${employeeDisplayName(agent)}` : 'Set Avatar'}
          </DialogTitle>
        </DialogHeader>

        <div className="min-h-0 flex-1 space-y-[18px] overflow-y-auto px-3">
          <div className="grid grid-cols-[auto_minmax(0,1fr)] items-center gap-[18px] rounded-2xl border border-border bg-[linear-gradient(135deg,color-mix(in_srgb,var(--accent-soft)_34%,transparent),transparent_58%),var(--surface-subtle)] p-[18px]">
            <EmployeeAvatar profile={profile} width={104} height={122} />
            <div>
              <strong className="block text-sm text-foreground">{mode === 'upload' ? 'Custom Avatar' : selected.label}</strong>
              <p className="mt-1 text-xs text-muted-foreground">
                The avatar appears in My Employees, Employee Profile, and the employee picker in Chat.
              </p>
            </div>
          </div>

          <section className="space-y-3">
            <div className="flex items-baseline justify-between gap-3">
              <strong className="text-[13px] text-foreground">Default Avatar</strong>
              <span className="text-xs text-muted-foreground">Select a default avatar suitable for the role.</span>
            </div>
            <div className="grid grid-cols-3 gap-2.5">
              {EMPLOYEE_AVATAR_PRESETS.map((preset) => {
                const active = mode === 'preset' && selectedPreset === preset.key;
                return (
                  <button
                    key={preset.key}
                    type="button"
                    data-active={active}
                    onClick={() => {
                      setSelectedPreset(preset.key);
                      setMode('preset');
                    }}
                    className="grid min-h-[88px] min-w-0 grid-cols-[auto_minmax(0,1fr)_auto] items-center gap-2.5 rounded-[14px] border border-border bg-(--surface) p-3 text-left text-foreground transition-all hover:-translate-y-px hover:border-[color-mix(in_srgb,var(--accent)_45%,var(--border))] hover:shadow-[0_14px_30px_rgba(30,24,16,0.08)] data-[active=true]:-translate-y-px data-[active=true]:border-[color-mix(in_srgb,var(--accent)_45%,var(--border))] data-[active=true]:shadow-[0_14px_30px_rgba(30,24,16,0.08)]"
                  >
                    <EmployeeAvatar
                      profile={{
                        avatarKind: 'preset',
                        avatarImage: '',
                        avatarPreset: preset.key,
                        avatarText: preset.text,
                        avatarTone: preset.tone,
                      }}
                      size={52}
                    />
                    <span className="min-w-0 truncate text-left font-[760]">{preset.label}</span>
                    {active && <CheckOutlined className="text-accent" />}
                  </button>
                );
              })}
            </div>
          </section>

          <button
            type="button"
            onClick={() => inputRef.current?.click()}
            className="flex w-full items-center gap-3.5 rounded-2xl border border-dashed border-[color-mix(in_srgb,var(--accent)_30%,var(--border))] bg-[linear-gradient(135deg,color-mix(in_srgb,var(--accent-soft)_26%,transparent),transparent_62%),var(--surface-subtle)] px-4 py-3.5 text-left transition-all hover:border-[color-mix(in_srgb,var(--accent)_52%,var(--border))] hover:shadow-[0_12px_28px_rgba(30,24,16,0.07)] focus-visible:border-[color-mix(in_srgb,var(--accent)_60%,var(--border))] focus-visible:shadow-[0_0_0_3px_color-mix(in_srgb,var(--accent)_20%,transparent)] focus-visible:outline-none"
          >
            <input
              ref={inputRef}
              type="file"
              accept="image/*"
              className="hidden"
              onChange={(event) => void handleUpload(event.target.files?.[0])}
            />
            <span className="inline-flex size-10 shrink-0 items-center justify-center rounded-xl bg-[color-mix(in_srgb,var(--accent)_12%,var(--surface))] text-lg text-accent">
              <UploadOutlined />
            </span>
            <span className="grid min-w-0 gap-0.5">
              <span className="text-sm font-semibold text-foreground">Upload Custom Avatar</span>
              <span className="text-xs text-muted-foreground">Common image formats are supported and automatically cropped to a square avatar.</span>
            </span>
          </button>
        </div>

        <DialogFooter className="gap-2 px-3 py-0 sm:justify-end">
          <Button
            variant="outline"
            disabled={saving}
            onClick={onClose}
            className="h-8 w-[92px] rounded-[10px] border-[#e3e7f1] bg-white px-3 text-sm font-normal text-[#464c5e] hover:border-[#e3e7f1] hover:bg-[#f6f6f6] hover:text-[#18181a]"
          >
            Cancel
          </Button>
          <Button
            disabled={saving}
            onClick={() => void save()}
            className="h-8 w-[92px] rounded-[10px] bg-[#18181a] px-3 text-sm font-normal text-white hover:bg-[#303030]"
          >
            Save Avatar
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function readFileAsDataUrl(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = () => reject(new Error('Failed to Load Avatar'));
    reader.onload = () => resolve(String(reader.result || ''));
    reader.readAsDataURL(file);
  });
}

function loadImage(dataUrl: string): Promise<HTMLImageElement> {
  return new Promise((resolve, reject) => {
    const image = new Image();
    image.onerror = () => reject(new Error('Unable to Parse avatar image'));
    image.onload = () => resolve(image);
    image.src = dataUrl;
  });
}

async function fileToAvatarDataUrl(file: File): Promise<string> {
  if (!file.type.startsWith('image/')) {
    throw new Error('Select image file');
  }
  if (file.size > MAX_INPUT_IMAGE_BYTES) {
    throw new Error('Avatar images cannot exceed 5 MB');
  }

  const image = await loadImage(await readFileAsDataUrl(file));
  const canvas = document.createElement('canvas');
  canvas.width = AVATAR_CANVAS_SIZE;
  canvas.height = AVATAR_CANVAS_SIZE;
  const context = canvas.getContext('2d');
  if (!context) throw new Error('This browser cannot process avatar images.');

  const side = Math.min(image.width, image.height);
  const sx = Math.max(0, (image.width - side) / 2);
  const sy = Math.max(0, (image.height - side) / 2);
  context.fillStyle = '#f7f4ee';
  context.fillRect(0, 0, AVATAR_CANVAS_SIZE, AVATAR_CANVAS_SIZE);
  context.drawImage(image, sx, sy, side, side, 0, 0, AVATAR_CANVAS_SIZE, AVATAR_CANVAS_SIZE);

  const png = canvas.toDataURL('image/png');
  return png.length < 650_000 ? png : canvas.toDataURL('image/jpeg', 0.86);
}
