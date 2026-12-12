// @vitest-environment jsdom

import { cleanup, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, expect, it, vi } from 'vitest';

import { checkComputerUsePermissions, getComputerUseStatus } from '@/lib/computer-use';

import ComputerUsePage from './ComputerUsePage';

vi.mock('@/components/AppHeader', () => ({ default: () => null }));
vi.mock('@/lib/computer-use', async (importOriginal) => ({
  ...await importOriginal<typeof import('@/lib/computer-use')>(),
  checkComputerUsePermissions: vi.fn(),
  getComputerUseStatus: vi.fn(),
}));

afterEach(() => {
  cleanup();
  vi.resetAllMocks();
});

function renderPage() {
  render(
    <>
      <MemoryRouter>
        <ComputerUsePage
          currentUser={{ id: 'admin', tenant_id: 'tenant_demo', username: 'admin', role: 'admin' }}
          onLogout={vi.fn()}
        />
      </MemoryRouter>
    </>,
  );
  return userEvent.setup();
}

it.each(['not_installed', 'installation_incomplete'] as const)(
  'offers a setup recheck when the app reports %s',
  async (reason) => {
    vi.mocked(getComputerUseStatus)
      .mockResolvedValueOnce({ available: false, reason })
      .mockResolvedValueOnce({ available: true, platform: 'win32' });
    const user = renderPage();

    const recheck = await screen.findByRole('button', { name: 'Check again' });
    expect(screen.queryByRole('button', { name: /Download/ })).toBeNull();
    await user.click(recheck);
    await screen.findByRole('link', { name: 'Use in chat' });
  },
);

it('takes an installed Mac directly to permission setup', async () => {
  vi.mocked(getComputerUseStatus).mockResolvedValue({ available: true, platform: 'darwin' });
  vi.mocked(checkComputerUsePermissions)
    .mockResolvedValueOnce({
      state: 'permissions_required',
      permissions: { accessibility: false, screen_recording: true },
    })
    .mockResolvedValueOnce({
      state: 'ready',
      permissions: { accessibility: true, screen_recording: true },
    });
  const user = renderPage();

  await screen.findByText('Computer Use is installed with StaffDeck');
  expect(screen.queryByRole('button', { name: 'Download StaffDeck installer' })).toBeNull();
  await user.click(screen.getByRole('button', { name: 'Check setup' }));
  await screen.findByText('System permissions required');
  expect(screen.queryByRole('button', { name: 'Download StaffDeck installer' })).toBeNull();
  await user.click(screen.getByRole('button', { name: 'Check setup' }));
  await screen.findByRole('link', { name: 'Use in chat' });
  expect(screen.queryByRole('button', { name: 'Download StaffDeck installer' })).toBeNull();
});

it('offers a configuration retry if the installed helper will not start', async () => {
  vi.mocked(getComputerUseStatus).mockResolvedValue({ available: true, platform: 'darwin' });
  vi.mocked(checkComputerUsePermissions).mockResolvedValue({ state: 'helper_unavailable' });
  const user = renderPage();

  await user.click(await screen.findByRole('button', { name: 'Check setup' }));
  expect((await screen.findByRole('alert')).textContent).toContain('Could not start the desktop helper');
  expect(screen.getByRole('button', { name: 'Check setup' })).toBeDefined();
});

it('offers a status recheck when the StaffDeck service cannot be reached', async () => {
  vi.mocked(getComputerUseStatus).mockRejectedValue(new Error('Offline'));
  renderPage();

  await screen.findByText('Could not connect to StaffDeck');
  expect(screen.getByRole('button', { name: 'Check again' })).toBeDefined();
});
