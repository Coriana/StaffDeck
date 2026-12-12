import { ArrowLeft, ArrowRight, Camera, Keyboard, Monitor, MousePointer2, RefreshCw } from 'lucide-react';
import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';

import type { EnterpriseAuthUser } from '@/auth';
import AppHeader from '@/components/AppHeader';
import { Button } from '@/components/ui/button';
import { EnterpriseRoute } from '@/enums/routes';
import {
  checkComputerUsePermissions,
  COMPUTER_USE_CATALOG_ENTRY,
  getComputerUseStatus,
  MAC_COMPUTER_USE_PERMISSIONS,
  type ComputerUsePermissionCheck,
  type ComputerUseSetupIssue,
  type ComputerUseStatus,
} from '@/lib/computer-use';
import { cn } from '@/lib/utils';

import ComputerUseSetupGuide, { computerUsePermissionLabel } from './ComputerUseSetupGuide';
import './computer-use.css';

const SETUP_ISSUES: Record<ComputerUseSetupIssue, { title: string; detail: string }> = {
  local_only: {
    title: 'Open StaffDeck on this computer',
    detail: 'This page is connected to a remote server. Open StaffDeck on the computer you want to control, then open Tool Marketplace.',
  },
  not_installed: {
    title: 'Computer Use was not detected',
    detail: 'Install StaffDeck with Computer Use included, then open Tool Marketplace in the app.',
  },
  installation_incomplete: {
    title: 'Desktop tool files are incomplete',
    detail: 'Reinstall the app using the StaffDeck installer, then check again.',
  },
  unsupported_platform: {
    title: 'Computer Use is unavailable on this system',
    detail: 'Open StaffDeck on macOS, Windows, or a Linux computer running X11.',
  },
  macos_version: {
    title: 'macOS 14 or later is required',
    detail: 'Update macOS, then reopen StaffDeck and check the setup.',
  },
  x11_required: {
    title: 'An X11 desktop session is required',
    detail: 'Sign out, select X11 or Xorg on the login screen, then open StaffDeck again.',
  },
};

const CHECK_ERRORS = {
  desktop_unavailable: 'The desktop session is unavailable. Unlock your Mac and check again from the desktop.',
  helper_unavailable: 'Could not start the desktop helper. Restart StaffDeck and check again.',
  helper_timeout: 'The desktop helper took too long to respond. Keep your Mac desktop unlocked and click Check setup again.',
} as const;

export default function ComputerUsePage({
  currentUser,
  onLogout,
}: {
  currentUser: EnterpriseAuthUser;
  onLogout: () => void;
}) {
  const [setup, setSetup] = useState<ComputerUseStatus | null>(null);
  const [statusFailed, setStatusFailed] = useState(false);
  const [statusAttempt, setStatusAttempt] = useState(0);
  const [permissionCheck, setPermissionCheck] = useState<ComputerUsePermissionCheck | null>(null);
  const [checkingPermissions, setCheckingPermissions] = useState(false);

  useEffect(() => {
    let active = true;
    void getComputerUseStatus({ includeHelperDirectory: true }).then((status) => {
      if (active) setSetup(status);
    }).catch(() => {
      if (active) setStatusFailed(true);
    });
    return () => { active = false; };
  }, [statusAttempt]);

  function refreshStatus() {
    setSetup(null);
    setStatusFailed(false);
    setPermissionCheck(null);
    setStatusAttempt((attempt) => attempt + 1);
  }

  async function checkPermissions() {
    setCheckingPermissions(true);
    try {
      const result = await checkComputerUsePermissions();
      setPermissionCheck(result);
      if ('permissions' in result) {
        setSetup((current) => current && { ...current, helper_directory: result.helper_directory });
      }
    } catch {
      setPermissionCheck({ state: 'helper_unavailable' });
    } finally {
      setCheckingPermissions(false);
    }
  }

  const available = setup?.available === true;
  const issue = setup && !available ? setup.reason ?? 'not_installed' : undefined;
  const mac = available && setup.platform === 'darwin';
  const ready = available && (!mac || permissionCheck?.state === 'ready');
  const permissions = permissionCheck && 'permissions' in permissionCheck
    ? permissionCheck.permissions
    : undefined;
  const diagnostic = permissionCheck && !('permissions' in permissionCheck)
    ? CHECK_ERRORS[permissionCheck.state]
    : null;

  const statusLabel = statusFailed
    ? 'Could not connect to StaffDeck'
    : issue
      ? SETUP_ISSUES[issue].title
      : ready
        ? mac ? 'Desktop tool is ready' : 'Desktop component detected'
        : checkingPermissions
          ? 'Checking setup'
          : permissionCheck
            ? diagnostic ? 'Setup check failed' : 'System permissions required'
            : mac ? 'Computer Use is installed with StaffDeck' : 'Detecting the desktop tool';

  return (
    <div className="min-h-full px-8 py-8 max-[900px]:px-4">
      <AppHeader title="Tool Marketplace" userName={currentUser.username} onLogout={onLogout} />
      <main className="computer-use-layout mx-auto mt-6 w-full max-w-[1100px]">
        <Link to="/enterprise/platform/tools" className="mb-4 inline-flex min-h-8 items-center gap-2 rounded text-sm font-medium text-[#52627a] hover:text-[#16243a] focus-visible:outline-2 focus-visible:outline-offset-4">
          <ArrowLeft size={16} aria-hidden="true" />
          Back to Tool Marketplace
        </Link>

        <div className="computer-use-surface">
          <section className="computer-use-hero" aria-labelledby="computer-use-title">
            <div className="computer-use-hero-copy">
              <p className="computer-use-eyebrow">
                <Monitor size={15} aria-hidden="true" />
                {COMPUTER_USE_CATALOG_ENTRY.meta}
              </p>
              <h1 id="computer-use-title">StaffDeck<br />Computer Use</h1>
              <p className="computer-use-intro">Let your digital employee inspect windows, click controls, and enter text on this computer.</p>
              <div className="computer-use-launch">
                {ready && (
                  <Button asChild className="computer-use-launch-button">
                    <Link to={EnterpriseRoute.Chat} state={{ composerTool: COMPUTER_USE_CATALOG_ENTRY.id }}>
                      Use in chat<ArrowRight size={16} aria-hidden="true" />
                    </Link>
                  </Button>
                )}
                {mac && !ready && (
                  <Button type="button" className="computer-use-launch-button" disabled={checkingPermissions} onClick={() => void checkPermissions()}>
                    {checkingPermissions ? 'Checking setup' : 'Check setup'}
                    <RefreshCw size={15} className={checkingPermissions ? 'animate-spin' : undefined} aria-hidden="true" />
                  </Button>
                )}
                {(statusFailed || issue) && (
                  <Button type="button" className="computer-use-launch-button" onClick={refreshStatus}>
                    Check again<RefreshCw size={15} aria-hidden="true" />
                  </Button>
                )}
                <ComputerUseSetupGuide
                  setup={setup}
                  permissions={permissions}
                  statusLabel={statusLabel}
                  diagnostic={diagnostic}
                  busy={checkingPermissions || (!setup && !statusFailed)}
                  onCheck={mac ? () => void checkPermissions() : refreshStatus}
                />
                <span className="computer-use-status" role="status">
                  <span className={cn(
                    'computer-use-status-dot',
                    ready && 'is-ready',
                    (issue || statusFailed || (mac && !ready)) && 'needs-setup',
                  )} aria-hidden="true" />
                  {statusLabel}
                </span>
              </div>
            </div>

            <div className="computer-use-stage" aria-hidden="true">
              <div className="computer-use-window-back" />
              <div className="computer-use-window">
                <div className="computer-use-window-bar"><i /><i /><i /></div>
                <div className="computer-use-window-body">
                  <div className="computer-use-window-nav"><i /><i /><i /></div>
                  <div className="computer-use-window-content">
                    <div className="computer-use-window-rule" />
                    <div className="computer-use-window-rule is-short" />
                    <div className="computer-use-window-target"><MousePointer2 size={22} /></div>
                  </div>
                </div>
              </div>
              <div className="computer-use-stage-key"><Keyboard size={19} /></div>
              <div className="computer-use-stage-camera"><Camera size={20} /></div>
            </div>
          </section>

          {(statusFailed || issue || (mac && !ready)) && (
            <div className="computer-use-setup">
              {statusFailed && <p role="alert">Make sure StaffDeck is running, then check again.</p>}
              {issue && <p className="max-w-[72ch] leading-relaxed">{SETUP_ISSUES[issue].detail}</p>}
              {mac && !ready && (
                <>
                  <div className="computer-use-permissions">
                    <h2>Set up Mac permissions</h2>
                    <dl>
                      {MAC_COMPUTER_USE_PERMISSIONS.map(([key, label]) => {
                        const granted = permissions?.[key];
                        return (
                          <div key={key}>
                            <dt>{label}</dt>
                            <dd className={cn(granted === true && 'is-granted', granted === false && 'needs-setup')}>
                              {computerUsePermissionLabel(granted)}
                            </dd>
                          </div>
                        );
                      })}
                    </dl>
                  </div>
                  {diagnostic && <p role="alert" className="computer-use-setup-note">{diagnostic}</p>}
                  {permissionCheck?.state === 'permissions_required' && (
                    <p className="computer-use-setup-note">
                      Follow the setup guide to enable the missing permissions. If the switch is already on, use the guide to add the current helper again and recheck.
                    </p>
                  )}
                </>
              )}
            </div>
          )}
        </div>
      </main>
    </div>
  );
}
