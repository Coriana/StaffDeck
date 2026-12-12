// @vitest-environment jsdom

import { cleanup, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it } from 'vitest';

import { ENTERPRISE_AUTH_STORAGE_KEY } from '@/auth';

import AppHeader from './AppHeader';

describe('AppHeader', () => {
  afterEach(() => {
    cleanup();
    window.localStorage.clear();
  });

  it('allows simple page titles to opt into centered controls', () => {
    const { container } = render(
      <AppHeader title="Model" right={<span>controls</span>} className="items-center" />,
    );
    const header = container.querySelector('header');

    expect(header?.classList.contains('items-center')).toBe(true);
    expect(header?.classList.contains('items-start')).toBe(false);
  });

  it('places the current user full-access key in the global account menu', async () => {
    window.localStorage.setItem(ENTERPRISE_AUTH_STORAGE_KEY, JSON.stringify({
      token: 'session-token',
      user: {
        id: 'user_member',
        tenant_id: 'tenant_demo',
        username: 'member',
        display_name: 'Avery',
        role: 'member',
      },
    }));
    const user = userEvent.setup();
    render(<AppHeader title="Accounts" />);

    await user.click(screen.getByRole('button', { name: 'Account menu' }));

    expect(await screen.findByText('Full-access API Key')).toBeTruthy();
    expect(screen.getByText('Avery')).toBeTruthy();
  });
});
