// @vitest-environment jsdom

import { cleanup, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';
import { afterEach, expect, it, vi } from 'vitest';

import TwinFeishuConnection, { type TwinFeishuStatus } from './TwinFeishuConnection';

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

it('sets up personal document access before there is a twin or a bot binding', async () => {
  let configured = false;
  let setupCalls = 0;
  const calls: string[] = [];
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
    const path = String(input);
    calls.push(path);
    let body: object;
    if (path.includes('/feishu/setup?')) {
      configured = ++setupCalls === 2;
      body = configured ? { status: 'configured' } : {
        status: 'pending_user', verification_url: 'https://open.feishu.cn/app/mock',
      };
    } else if (path.includes('/feishu/connect?')) {
      body = { verification_url: 'https://accounts.feishu.cn/device/mock' };
    } else if (path.includes('/feishu/confirm?')) {
      body = { connected: true, can_connect: true, name: 'Test account' };
    } else {
      body = { connected: false, can_connect: configured, code: configured ? undefined : 'FEISHU_AUTH_REQUIRED' };
    }
    return { ok: true, status: 200, text: async () => JSON.stringify(body) } as Response;
  }));

  function Creation() {
    const [status, setStatus] = useState<TwinFeishuStatus | null>(null);
    return <TwinFeishuConnection tenantId="tenant_demo" status={status} disabled={false} onStatus={setStatus} />;
  }

  const user = userEvent.setup();
  render(<><Creation /></>);
  await user.click(await screen.findByRole('button', { name: 'Set up my Feishu connection' }));
  const openSetup = await screen.findByRole('link', { name: 'Finish setup in Feishu' });
  expect(openSetup.getAttribute('href')).toBe('https://open.feishu.cn/app/mock');
  await user.click(screen.getByRole('button', { name: 'I have finished setup' }));
  await user.click(await screen.findByRole('button', { name: 'Authorize document access' }));
  await screen.findByRole('link', { name: 'Authorize in Feishu' });
  await user.click(screen.getByRole('button', { name: 'I have authorized' }));
  expect(await screen.findByText('Authorized · Test account')).toBeTruthy();
  expect(calls.every((path) => path.includes('/personal-twin/feishu') && !path.includes('agent_id='))).toBe(true);
  expect(screen.queryByRole('link', { name: 'Configure a Feishu app' })).toBeNull();
});
