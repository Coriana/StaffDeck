import { BookOpen, Check, Copy, RefreshCw, X } from 'lucide-react';
import { useState, type ReactNode } from 'react';

import { Button } from '@/components/ui/button';
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogTitle,
  DialogTrigger,
} from '@/components/ui/dialog';
import {
  MAC_COMPUTER_USE_PERMISSIONS,
  type ComputerUseStatus,
  type MacComputerUsePermissions,
} from '@/lib/computer-use';
import { cn } from '@/lib/utils';

function tutorialPlatform(platform: ComputerUseStatus['platform']) {
  if (platform === 'darwin' || platform === 'win32' || platform === 'linux') return platform;
  const userAgent = globalThis.navigator?.userAgent ?? '';
  if (userAgent.includes('Macintosh') && !userAgent.includes('Mobile/')) return 'darwin';
  if (userAgent.includes('Windows')) return 'win32';
  if (userAgent.includes('Linux') && !userAgent.includes('Android')) return 'linux';
}

function GuideStep({
  number,
  title,
  status,
  children,
}: {
  number: number;
  title: string;
  status?: ReactNode;
  children: ReactNode;
}) {
  return (
    <li className="grid grid-cols-[28px_minmax(0,1fr)] gap-3 py-3.5 first:pt-0">
      <span className="grid size-7 place-items-center rounded-full bg-[#fae8d4] text-xs font-semibold text-[#654121]" aria-hidden="true">
        {number}
      </span>
      <div className="min-w-0 space-y-2">
        <div className="flex min-h-7 flex-wrap items-center gap-x-2.5 gap-y-1">
          <h3 className="text-sm font-semibold text-[#192c46]">{title}</h3>
          {status}
        </div>
        {children}
      </div>
    </li>
  );
}

const MAC_PERMISSION_STEPS = {
  accessibility: {
    title: 'Enable Accessibility',
    instruction: 'Turn on the switch for the current StaffDeck Computer Use helper. If it is missing, click the plus button at the bottom and add it as shown above. Use Touch ID or your Mac login password if prompted.',
  },
  screen_recording: {
    title: 'Enable Screen & System Audio Recording',
    instruction: 'Enable the current helper in the Screen & System Audio Recording list. If the helper is missing, use the plus button below that list. If prompted, quit and reopen it.',
  },
} as const;

const SETUP_PLATFORMS = [
  { id: 'darwin', label: 'macOS', title: 'Mac setup guide' },
  { id: 'win32', label: 'Windows', title: 'Windows setup guide' },
  { id: 'linux', label: 'Linux', title: 'Linux setup guide' },
] as const;

export function computerUsePermissionLabel(granted: boolean | undefined) {
  if (granted === undefined) return 'Pending check';
  return granted ? 'Enabled' : 'Not enabled';
}

export default function ComputerUseSetupGuide({
  setup,
  permissions,
  statusLabel,
  diagnostic,
  busy,
  onCheck,
}: {
  setup: ComputerUseStatus | null;
  permissions: MacComputerUsePermissions | undefined;
  statusLabel: string;
  diagnostic: string | null;
  busy: boolean;
  onCheck: () => void;
}) {
  const [open, setOpen] = useState(false);
  const [copyState, setCopyState] = useState<'idle' | 'copied' | 'failed'>('idle');
  const [selectedPlatform, setSelectedPlatform] = useState<ComputerUseStatus['platform']>();
  const localPlatform = tutorialPlatform(setup?.platform);
  const platform = SETUP_PLATFORMS.find(({ id }) => id === (selectedPlatform ?? localPlatform))
    ?? SETUP_PLATFORMS[0];
  const mac = platform.id === 'darwin';
  const viewingLocalPlatform = platform.id === localPlatform;
  const canCheckPermissions = viewingLocalPlatform && mac && setup?.available;
  const directory = viewingLocalPlatform && mac ? setup?.helper_directory : undefined;
  const localPermissions = viewingLocalPlatform && mac ? permissions : undefined;

  async function copyDirectory() {
    if (!directory) return;
    try {
      await navigator.clipboard.writeText(directory);
      setCopyState('copied');
    } catch {
      setCopyState('failed');
    }
  }

  return (
    <Dialog
      open={open}
      onOpenChange={(nextOpen) => {
        setOpen(nextOpen);
        if (nextOpen) {
          setCopyState('idle');
          setSelectedPlatform(undefined);
        }
      }}
    >
      <DialogTrigger asChild>
        <Button type="button" variant="outline" className="computer-use-secondary-action">
          <BookOpen size={16} aria-hidden="true" />
          Setup guide
        </Button>
      </DialogTrigger>
      <DialogContent
        showCloseButton={false}
        onEscapeKeyDown={() => setOpen(false)}
        className="flex max-h-[calc(100dvh-24px)] max-w-[calc(100%-24px)] flex-col gap-0 overflow-hidden rounded-2xl bg-white p-0 text-[#40536d] sm:max-w-[690px]"
      >
        <header className="relative shrink-0 bg-[#142136] px-5 pt-5 pb-4 text-white sm:px-6">
          <div className="flex items-center gap-3 pr-9">
            <span className="grid size-10 shrink-0 place-items-center rounded-xl bg-[#ffca91] text-[#243048]" aria-hidden="true">
              <BookOpen size={20} />
            </span>
            <div>
              <DialogTitle className="text-lg font-semibold text-white">
                {platform.title}
              </DialogTitle>
              <DialogDescription className="mt-1 text-xs leading-relaxed text-[#b8c9df]">
                {mac ? 'Set permissions for the current StaffDeck Computer Use helper.' : 'Install and open StaffDeck on the computer you want to control.'}
              </DialogDescription>
            </div>
          </div>
          <DialogClose asChild>
            <Button type="button" variant="ghost" size="icon" aria-label="Close" className="absolute top-3.5 right-3.5 text-[#d5e0ef] hover:bg-white/10 hover:text-white focus-visible:outline-2 focus-visible:outline-[#ffca91]">
              <X size={18} aria-hidden="true" />
            </Button>
          </DialogClose>
        </header>

        <div className="flex shrink-0 flex-wrap gap-1.5 border-b border-[#e1eaf5] bg-[#f5f8fc] px-5 py-2.5 sm:px-6" role="group" aria-label="Setup steps by operating system">
          {SETUP_PLATFORMS.map((item) => (
            <button
              type="button"
              key={item.id}
              aria-pressed={platform.id === item.id}
              onClick={() => setSelectedPlatform(item.id)}
              className={cn(
                'rounded-[8px] px-3 py-1.5 text-xs font-medium focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[#385d88]',
                platform.id === item.id ? 'bg-[#20344f] text-white' : 'text-[#496483] hover:bg-[#e7edf6]',
              )}
            >
              {item.label}
            </button>
          ))}
        </div>
        <div key={platform.id} className="min-h-0 overflow-y-auto px-5 py-4 sm:px-6">
          {mac ? (
            <>
              <ol className="m-0 list-none divide-y divide-[#e5edf6] p-0 leading-relaxed">
                <GuideStep number={1} title="Find the current helper">
                  {directory ? (
                    <div className="space-y-2 rounded-[10px] border border-[#e1eaf5] bg-[#f3f7fc] p-2.5">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <span className="text-xs font-medium text-[#344863]">Current helper permission folder</span>
                        <Button type="button" variant="outline" size="sm" className="gap-1.5 text-[#233955]" onClick={() => void copyDirectory()}>
                          {copyState === 'copied' ? <Check size={14} aria-hidden="true" /> : <Copy size={14} aria-hidden="true" />}
                          {copyState === 'copied' ? 'Helper folder copied' : 'Copy helper folder'}
                        </Button>
                      </div>
                      <code className="block select-all break-all text-xs text-[#334d70]">{directory}</code>
                      <p className="text-xs text-[#526887]">This folder belongs to the helper from this StaffDeck installation.</p>
                      {copyState !== 'idle' && (
                        <p role="status" className="text-xs text-[#526887]">
                          {copyState === 'failed' ? 'Select and copy the folder path above.' : 'The folder path is ready to paste into the file picker.'}
                        </p>
                      )}
                    </div>
                  ) : (
                    <p>{canCheckPermissions
                      ? 'Click Check setup below. When the current helper starts, its permission folder appears here.'
                      : 'Open StaffDeck on the Mac you want to control. Check the setup from this page to find that Mac\'s helper folder.'}</p>
                  )}
                  <p>In the file picker, press Shift–Command–G, paste the helper folder path, and press Return. Select StaffDeck Computer Use.app and click Open.</p>
                </GuideStep>
                {MAC_COMPUTER_USE_PERMISSIONS.map(([key, label], index) => {
                  const step = MAC_PERMISSION_STEPS[key];
                  const granted = localPermissions?.[key];
                  return (
                    <GuideStep
                      key={key}
                      number={index + 2}
                      title={step.title}
                      status={viewingLocalPlatform ? (
                        <span className={cn(
                          'rounded-full px-2 py-0.5 text-[11px] font-medium',
                          granted === true && 'bg-[#e6f2ee] text-[#265f50]',
                          granted === false && 'bg-[#fbedde] text-[#825022]',
                          granted === undefined && 'bg-[#edf2f9] text-[#465c7b]',
                        )}>
                          {computerUsePermissionLabel(granted)}
                        </span>
                      ) : undefined}
                    >
                      <p className="text-xs font-medium text-[#2f496c]">
                        System Settings <span aria-hidden="true">›</span> {'Privacy & Security'} <span aria-hidden="true">›</span> {label}
                      </p>
                      <p>{step.instruction}</p>
                    </GuideStep>
                  );
                })}
                <GuideStep number={4} title="Check again in StaffDeck">
                  <p>{canCheckPermissions
                    ? 'Click Check setup below. When both permissions are enabled, return to the tool page and click Use in chat.'
                    : 'Open StaffDeck on the Mac you want to control. Return to the Computer Use page in Tool Marketplace and click Check setup.'}</p>
                </GuideStep>
              </ol>
              <details className="rounded-[10px] border border-[#e1eaf5] bg-[#f7f9fd] px-3 py-2 text-sm">
                <summary className="cursor-pointer font-medium text-[#233955]">Why is a permission missing even though the switch is on?</summary>
                <p className="mt-2 leading-relaxed">The switch may belong to an older helper with the same name. Once you confirm the old helper is no longer in use, select its entry and click minus. Use plus to add StaffDeck Computer Use from the running helper folder above, turn on its switch, and check again. Update only the permission marked Off.</p>
              </details>
            </>
          ) : platform.id === 'win32' ? (
            <ol className="m-0 list-none divide-y divide-[#e5edf6] p-0 leading-relaxed">
              <GuideStep number={1} title="Install and open StaffDeck">
                <p>Run the StaffDeck Windows installer on the computer you want to control. Sign in to the Windows desktop and open StaffDeck from Start.</p>
              </GuideStep>
              <GuideStep number={2} title="Open the target window">
                <p>Open the target app and keep the Windows desktop unlocked. In Tool Marketplace, open Computer Use and click Use in chat. Approve the first request to access the app in chat.</p>
              </GuideStep>
            </ol>
          ) : (
            <ol className="m-0 list-none divide-y divide-[#e5edf6] p-0 leading-relaxed">
              <GuideStep number={1} title="Sign in to an X11 desktop">
                <p>Choose X11 or Xorg on the Linux sign-in screen. Run the command below in a desktop terminal to confirm that it prints x11.</p>
                <code className="block select-all rounded-lg bg-[#f1f5fb] px-3 py-2 text-xs text-[#334d70]">echo "$XDG_SESSION_TYPE"</code>
              </GuideStep>
              <GuideStep number={2} title="Open StaffDeck from that desktop">
                <p>Install the StaffDeck package for Linux and open it from the same X11 desktop. Select Computer Use in Tool Marketplace, then approve a window when prompted in your personal chat.</p>
              </GuideStep>
            </ol>
          )}
        </div>

        {viewingLocalPlatform && diagnostic && (
          <p role="alert" className="shrink-0 border-t border-[#f0dac1] bg-[#fff6eb] px-5 py-2 text-xs leading-relaxed text-[#814821] sm:px-6">
            {diagnostic}
          </p>
        )}
        <footer className="flex shrink-0 flex-wrap items-center justify-between gap-x-3 gap-y-2 border-t border-[#e1eaf5] bg-[#f5f8fc] px-5 py-3 sm:px-6">
          {viewingLocalPlatform && <span role="status" className="text-xs font-medium text-[#526887]">{statusLabel}</span>}
          <div className="ml-auto flex max-w-full flex-wrap items-center gap-2">
            <DialogClose asChild>
              <Button type="button" variant="outline">Close</Button>
            </DialogClose>
            {viewingLocalPlatform && (!setup?.available || canCheckPermissions) && (
              <Button type="button" className="bg-[#ffca91] text-[#26364e] hover:bg-[#ffdbb6]" onClick={onCheck} disabled={busy}>
                <RefreshCw size={14} className={busy ? 'animate-spin' : undefined} aria-hidden="true" />
                {canCheckPermissions ? 'Check setup' : 'Check again'}
              </Button>
            )}
          </div>
        </footer>
      </DialogContent>
    </Dialog>
  );
}
