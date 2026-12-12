import { useEffect, useRef, useState, type ReactNode } from 'react';

import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from '@/components/ui';
import { Button as UIButton } from '@/components/ui/button';
import { notify } from '@/components/ui/app-toast';
import { cn } from '@/lib/utils';
import { KeyRound } from 'lucide-react';

import IconChevronDown from '../assets/icons/chevron-down.svg?react';
import IconEdit from '../assets/icons/edit.svg?react';
import IconLogout from '../assets/icons/logout.svg?react';
import { api } from '../api/client';
import {
  getEnterpriseAuthSession,
  setEnterpriseAuthSession,
  type EnterpriseAuthUser,
} from '../auth';
import AccountApiKeyDialog from './AccountApiKeyDialog';
import { APP_BASE, appPath } from '@/lib/app-path';

/** Allow only HTTP(S), image data and blob URLs for avatars. */
function safeImageUrl(value: string): string {
  const text = value.trim();
  if (!text) return '';
  try {
    const parsed = new URL(appPath(text), window.location.origin);
    if (parsed.protocol === 'http:' || parsed.protocol === 'https:') return parsed.href;
    if (parsed.protocol === 'blob:') return parsed.href;
    if (parsed.protocol === 'data:' && /^data:image\//i.test(text)) return text;
  } catch {
    // Ignore invalid URLs.
  }
  return '';
}

export type AppHeaderProps = {
  /**
   * Page-specific content rendered on the left side of the header. When
   * provided it takes precedence over the `title` / `description` fields.
   */
  left?: ReactNode;
  /** Convenience field for the left slot's title line. Ignored when `left` is set. */
  title?: ReactNode;
  /** Convenience field for the left slot's description line. Ignored when `left` is set. */
  description?: ReactNode;
  /**
   * Custom content for the right side of the header. When provided it fully
   * replaces the default user avatar / logout dropdown (used e.g. on the
   * signed-out login page which shows a theme toggle + login button instead).
   */
  right?: ReactNode;
  /** Called when the logout menu item is clicked. */
  onLogout?: () => void;
  /** Current user's display name, used for the avatar initial. */
  userName?: string;
  className?: string;
};

/**
 * Global page header. The right side shows a user avatar button whose dropdown
 * holds the logout action; the left side is provided per-page via the `left`
 * slot, or via the `title` / `description` convenience fields. When `left` is
 * passed it is rendered as-is and the convenience fields are ignored.
 * Pass `right` to override the default avatar with page-specific actions.
 */
export default function AppHeader({
  left,
  title,
  description,
  right,
  onLogout,
  userName,
  className,
}: AppHeaderProps) {
  const [user, setUser] = useState(() => getEnterpriseAuthSession()?.user);
  const [uploadPreviewUrl, setUploadPreviewUrl] = useState('');
  const uploadPreviewUrlRef = useRef('');
  const [avatarBlobUrl, setAvatarBlobUrl] = useState('');
  const avatarBlobUrlRef = useRef('');
  const [avatarSaving, setAvatarSaving] = useState(false);
  const [apiKeyOpen, setApiKeyOpen] = useState(false);
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  const displayName = user?.display_name || user?.username || '';
  const initial = (displayName || userName || '').trim()?.[0]?.toUpperCase();
  const isAdmin = user?.role === 'admin';
  // avatar_url is a resource pointer. Render the preview or downloaded blob.
  const avatarUrl = uploadPreviewUrl || avatarBlobUrl;
  // Reject executable URL schemes.
  const safeAvatarUrl = safeImageUrl(avatarUrl);

  // Revoke the current object URL on replacement, removal or unmount.
  function replaceTrackedUrl(ref: { current: string }, set: (v: string) => void, next: string) {
    const prev = ref.current;
    if (prev && prev !== next) URL.revokeObjectURL(prev);
    ref.current = next;
    set(next);
  }

  function replaceUploadPreview(next: string) {
    replaceTrackedUrl(uploadPreviewUrlRef, setUploadPreviewUrl, next);
  }

  function replaceAvatarBlob(next: string) {
    replaceTrackedUrl(avatarBlobUrlRef, setAvatarBlobUrl, next);
  }

  function clearUploadPreview() {
    replaceUploadPreview('');
    if (fileInputRef.current) fileInputRef.current.value = '';
  }

  // Fetch avatar bytes with authentication rather than embedding them in login responses.
  async function loadAvatar() {
    const session = getEnterpriseAuthSession();
    if (!session?.token || !session.user?.avatar_url) {
      replaceAvatarBlob('');
      return;
    }
    try {
      const apiBase = import.meta.env.VITE_API_BASE_URL || APP_BASE;
      const response = await fetch(`${apiBase}/api/auth/me/avatar`, {
        headers: { Authorization: `Bearer ${session.token}` },
      });
      if (!response.ok) {
        replaceAvatarBlob('');
        return;
      }
      const blob = await response.blob();
      replaceAvatarBlob(URL.createObjectURL(blob));
    } catch {
      // Fall back to initials.
    }
  }

  const avatarPointer = user?.avatar_url || '';
  const userId = user?.id || '';
  useEffect(() => {
    void loadAvatar();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [avatarPointer, userId]);

  useEffect(
    () => () => {
      if (uploadPreviewUrlRef.current) URL.revokeObjectURL(uploadPreviewUrlRef.current);
      if (avatarBlobUrlRef.current) URL.revokeObjectURL(avatarBlobUrlRef.current);
    },
    [],
  );

  async function refreshSessionUser() {
    const session = getEnterpriseAuthSession();
    if (!session?.token) return;
    try {
      const fresh = await api.get<EnterpriseAuthUser>('/api/auth/me');
      setEnterpriseAuthSession({ token: session.token, user: fresh });
      setUser(fresh);
    } catch {
      // The avatar was saved. Refresh the session on the next sign-in.
    }
  }

  // Preview immediately, upload on selection and restore the old avatar on failure.
  async function pickAvatar(file: File | null) {
    if (!file || avatarSaving) return;
    clearUploadPreview();
    const objectUrl = URL.createObjectURL(file);
    replaceUploadPreview(objectUrl);
    setAvatarSaving(true);
    try {
      const session = getEnterpriseAuthSession();
      const form = new FormData();
      form.append('file', file);
      const apiBase = import.meta.env.VITE_API_BASE_URL || APP_BASE;
      const response = await fetch(`${apiBase}/api/auth/me/avatar`, {
        method: 'PUT',
        headers: session?.token ? { Authorization: `Bearer ${session.token}` } : {},
        body: form,
      });
      if (!response.ok) throw new Error('Failed to upload avatar');
      notify.success('Avatar updated');
      await refreshSessionUser();
      // Overwriting a file preserves the pointer, so explicitly reload the image.
      await loadAvatar();
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Failed to upload avatar');
    } finally {
      setAvatarSaving(false);
      clearUploadPreview();
    }
  }

  async function removeAvatar() {
    if (avatarSaving) return;
    setAvatarSaving(true);
    try {
      await api.delete('/api/auth/me/avatar');
      notify.success('Avatar removed');
      await refreshSessionUser();
      await loadAvatar();
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Failed to remove avatar');
    } finally {
      setAvatarSaving(false);
    }
  }

  const leftContent = left ?? (
    (title !== undefined || description !== undefined) ? (
      <div className="flex min-h-[40px] flex-col justify-center gap-[4px]">
        {title !== undefined && (
          <p className="text-[16px] font-medium leading-[normal] text-[#464c5e]">{title}</p>
        )}
        {description !== undefined && (
          <p className="text-[14px] leading-[normal] text-[#757f9c]">{description}</p>
        )}
      </div>
    ) : null
  );

  return (
    <header className={cn('flex w-full items-start gap-[16px]', className)}>
      <div className="min-w-0 flex-1">{leftContent}</div>
      <div className="flex h-[32px] shrink-0 items-center gap-[8px]">
        {right !== undefined ? right : (
          <DropdownMenu>
            <DropdownMenuTrigger
              aria-label="Account menu"
              className="flex h-[32px] shrink-0 items-center gap-[8px] rounded-[10px] pl-[4px] pr-[8px] outline-none"
            >
              <span className="grid size-[32px] shrink-0 place-items-center overflow-hidden rounded-full bg-[#eef1fb] text-[14px] font-medium leading-none text-[#7e96dc]">
                {safeAvatarUrl ? (
                  <img src={safeAvatarUrl} alt="" className="size-full object-cover" />
                ) : (
                  (initial ?? '--')
                )}
              </span>
              <IconChevronDown className="size-[14px] shrink-0 text-[#757F9C]" />
            </DropdownMenuTrigger>
            <DropdownMenuContent
              align="end"
              className="w-fit min-w-0 rounded-[14px] border-0 bg-white p-[6px] shadow-[0px_16px_15px_rgba(0,0,0,0.1)] ring-0 [--accent:#F6F6F6] [--accent-foreground:#18181A]"
            >
              {user && (
                <>
                  <div className="flex max-w-[240px] flex-col gap-[10px] px-[12px] pt-[8px] pb-[12px]">
                    <div className="flex items-center gap-[10px]">
                      <div className="relative shrink-0">
                        <button
                          type="button"
                          title="Change Avatar"
                          aria-label="Change Avatar"
                          onClick={() => {
                            // Allow selecting the same file again.
                            if (fileInputRef.current) fileInputRef.current.value = '';
                            fileInputRef.current?.click();
                          }}
                          className={cn(
                            'block size-[40px] overflow-hidden rounded-full transition-opacity',
                            avatarSaving && 'pointer-events-none opacity-60',
                          )}
                        >
                          {safeAvatarUrl ? (
                            <img
                              src={safeAvatarUrl}
                              alt=""
                              className="size-full object-cover"
                            />
                          ) : (
                            <span className="grid size-full place-items-center bg-[#eef1fb] text-[16px] font-medium leading-none text-[#7e96dc]">
                              {initial ?? '--'}
                            </span>
                          )}
                        </button>
                        {avatarSaving && (
                          <span className="pointer-events-none absolute inset-0 grid place-items-center">
                            <span className="size-[18px] animate-spin rounded-full border-2 border-white/40 border-t-white" />
                          </span>
                        )}
                        {!avatarSaving && (
                          <span className="pointer-events-none absolute -bottom-[2px] -right-[2px] grid size-[16px] place-items-center rounded-full bg-[#18181a] text-white">
                            <IconEdit className="size-[9px]" />
                          </span>
                        )}
                      </div>
                      <div className="flex min-w-0 flex-col gap-[2px]">
                        <span className="truncate text-[14px] font-medium text-[#18181a]">
                          {displayName}
                        </span>
                        {user.username && user.username !== displayName && (
                          <span className="truncate text-[12px] text-[#858b9c]">
                            @{user.username}
                          </span>
                        )}
                      </div>
                    </div>
                    <div className="flex items-center justify-between gap-[12px]">
                      <div className="flex items-center gap-[10px]">
                        <span
                          className={cn(
                            'inline-flex items-center rounded-full px-[12px] py-[4px] text-[10px] leading-none whitespace-nowrap',
                            isAdmin
                              ? 'bg-[#e8f0ff] text-[#1a71ff]'
                              : 'bg-[#f2f3f7] text-[#858b9c]',
                          )}
                        >
                          {isAdmin ? 'Administrator' : 'Member'}
                        </span>
                        {user.avatar_url && (
                          <button
                            type="button"
                            onClick={() => void removeAvatar()}
                            disabled={avatarSaving}
                            className="text-[11px] text-[#a0a8bd] transition-colors hover:text-[#d20b0b] disabled:opacity-50"
                          >
                            Remove Avatar
                          </button>
                        )}
                      </div>
                      {isAdmin && (
                        <span className="max-w-[150px] truncate text-[11px] text-[#a0a8bd]">
                          {user.tenant_id}
                        </span>
                      )}
                    </div>
                  </div>
                  <div className="mx-[6px] mb-[6px] h-px bg-[#eef0f4]" />
                </>
              )}
              {user && (
                <DropdownMenuItem
                  onSelect={() => setApiKeyOpen(true)}
                  className="h-[36px] cursor-pointer gap-2 rounded-[10px] px-[12px] text-[14px] text-[#464C5E]"
                >
                  <KeyRound className="size-[16px]" />
                  Full-access API Key
                </DropdownMenuItem>
              )}
              <DropdownMenuItem
                onSelect={() => onLogout?.()}
                className="h-[36px] cursor-pointer gap-2 rounded-[10px] px-[12px] text-[14px] text-[#464C5E]"
              >
                <IconLogout className="size-[16px]" />
                Log out
              </DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
        )}
      </div>
      {/* Keep the file input mounted when the dropdown closes.
          Upload on selection and roll back a failed preview. */}
      <input
        ref={fileInputRef}
        type="file"
        accept="image/*"
        className="hidden"
        onChange={(event) => pickAvatar(event.target.files?.[0] || null)}
      />
      <AccountApiKeyDialog
        account={user ?? null}
        open={apiKeyOpen}
        onClose={() => setApiKeyOpen(false)}
      />
    </header>
  );
}
