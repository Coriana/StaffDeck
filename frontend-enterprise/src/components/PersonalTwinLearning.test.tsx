// @vitest-environment jsdom

import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';

import PersonalTwinLearning from './PersonalTwinLearning';

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

it('keeps manually specified links usable as a fallback', async () => {
  const link = 'https://example.feishu.cn/wiki/Abc12345';
  const submissions: unknown[] = [];
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    let body: object = { connected: true, can_connect: true };
    if (String(input).includes('/personal-twin/prepare')) {
      submissions.push(JSON.parse(String(init?.body)));
      body = {
        profile: { focus: 'Hand over work', habits: '', review_with_owner: '' },
        sources: [{ kind: 'feishu', title: 'Handoff guide', url: link }],
        workflows: [], skills: [], based_on: null,
      };
    }
    return { ok: true, status: 200, text: async () => JSON.stringify(body) } as Response;
  }));
  render(
    <>
      <PersonalTwinLearning saving={false} onCancel={vi.fn()} onConfirm={vi.fn()} />
    </>,
  );

  expect(screen.queryByRole('textbox', { name: 'Feishu document links' })).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: 'Specify links' }));
  const pasteBox = await screen.findByRole('textbox', { name: 'Feishu document links' });
  const read = screen.getByRole<HTMLButtonElement>('button', { name: 'Read work materials' });
  expect(read.disabled).toBe(true);
  expect(screen.getByText('Add a Feishu document link or upload a file to continue.')).toBeTruthy();
  expect(submissions).toEqual([]);

  fireEvent.change(pasteBox, { target: { value: 'https://example.org/doc' } });
  expect(read.disabled).toBe(true);
  expect(pasteBox.getAttribute('aria-invalid')).toBe('true');

  fireEvent.change(pasteBox, { target: { value: `${link}?from=copy\n${link}` } });
  expect(read.disabled).toBe(false);
  fireEvent.click(read);

  expect(await screen.findByRole('heading', { name: 'Review what your twin learned' })).toBeTruthy();
  expect(submissions).toHaveLength(1);
  expect(submissions[0]).toMatchObject({ files: [], feishu_urls: [link] });
});

it('starts automatic discovery once the user grants search access, without a pasted link', async () => {
  const requests: string[] = [];
  const submissions: unknown[] = [];
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = String(input);
    requests.push(path);
    let body: object = { connected: true, can_connect: true, can_discover: false };
    if (path.includes('/feishu/connect?')) {
      body = { verification_url: 'https://accounts.feishu.cn/device/mock' };
    } else if (path.includes('/feishu/confirm?')) {
      body = { connected: true, can_connect: true, can_discover: true };
    } else if (path.includes('/personal-twin/prepare')) {
      submissions.push(JSON.parse(String(init?.body)));
      body = {
        profile: { focus: 'Hand over work', habits: '', review_with_owner: '' },
        sources: [{ kind: 'feishu', title: 'Recent handoff guide', url: 'https://example.feishu.cn/wiki/Abc12345' }],
        workflows: [], skills: [], based_on: null, discover_feishu: true, auto_sync_cloud: true,
      };
    }
    return { ok: true, status: 200, text: async () => JSON.stringify(body) } as Response;
  }));
  render(<><PersonalTwinLearning saving={false} onCancel={vi.fn()} onConfirm={vi.fn()} /></>);
  const authorize = await screen.findByRole('button', { name: 'Authorize discovery and learn' });
  expect(screen.getByText('Discovery access needed')).toBeTruthy();
  fireEvent.click(authorize);
  await screen.findByRole('link', { name: 'Authorize in Feishu' });
  expect(submissions).toEqual([]);
  expect(requests.some((path) => path.includes('discover_documents=true'))).toBe(true);
  fireEvent.click(screen.getByRole('button', { name: 'I have authorized' }));
  expect(await screen.findByRole('heading', { name: 'Review what your twin learned' })).toBeTruthy();
  expect(submissions).toHaveLength(1);
  expect(submissions[0]).toMatchObject({ discover_feishu: true, auto_sync_cloud: true, feishu_urls: [] });
});

it('reads DingTalk automatically after authorization and enables sync without any pasted link', async () => {
  const authUrl = 'https://login.dingtalk.com/oauth2/device/verify.htm?user_code=TEST';
  const permissionUrl = 'https://login.dingtalk.com/fe/old#personalAuthorization';
  const submissions: unknown[] = [];
  let pending = false;
  let authorized = false;
  let confirmations = 0;
  const state = () => ({
    connected: authorized, can_connect: true, can_discover: authorized,
    authorization_id: pending ? 'test-attempt' : null,
    authorization_state: authorized ? 'connected' : pending ? 'pending' : 'idle',
    authorization_expires_at: Math.floor(Date.now() / 1000) + 600,
    verification_url: pending && !authorized ? authUrl : null,
  });
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = String(input);
    let status = 200;
    let body: object = { connected: false, can_connect: true };
    if (path.includes('/dingtalk/connect?')) {
      pending = true;
      body = state();
    } else if (path.includes('/dingtalk/confirm?')) {
      confirmations += 1;
      body = state();
    } else if (path.includes('/dingtalk?')) {
      body = state();
    } else if (path.includes('/personal-twin/prepare')) {
      submissions.push(JSON.parse(String(init?.body)));
      if (submissions.length === 1) {
        status = 422;
        body = { detail: {
          code: 'DINGTALK_DOCUMENT_AUTH_REQUIRED', message: 'Grant permission in DingTalk to find and read cloud documents.',
          verification_url: permissionUrl,
        } };
      } else {
        body = {
          profile: { focus: 'Data handover', habits: 'Check the definitions first', review_with_owner: '' },
          sources: [{ kind: 'dingtalk', title: 'Review documents', url: 'https://alidocs.dingtalk.com/i/nodes/QAFixture123' }],
          workflows: [], skills: [], based_on: null, cloud_provider: 'dingtalk', auto_sync_cloud: true,
        };
      }
    }
    return { ok: status === 200, status, text: async () => JSON.stringify(body) } as Response;
  }));
  render(<><PersonalTwinLearning saving={false} onCancel={vi.fn()} onConfirm={vi.fn()} /></>);
  fireEvent.click(screen.getByRole('radio', { name: 'DingTalk' }));
  expect(screen.queryByRole('button', { name: 'Specify links' })).toBeNull();
  fireEvent.click(await screen.findByRole('button', { name: 'Connect DingTalk and learn' }));
  expect((await screen.findByRole('link', { name: 'Authorize in DingTalk' })).getAttribute('href')).toBe(authUrl);
  expect(submissions).toEqual([]);

  expect(screen.getByRole('timer').textContent).toMatch(/\d+:\d{2}/);
  fireEvent.click(screen.getByRole('button', { name: 'I have authorized' }));
  expect(await screen.findByText('Approval has not arrived yet. Confirm it in DingTalk and StaffDeck will keep checking.')).toBeTruthy();
  expect(confirmations).toBe(1);
  expect(submissions).toEqual([]);

  authorized = true;
  fireEvent.click(screen.getByRole('button', { name: 'I have authorized' }));
  expect((await screen.findByRole('link', { name: 'Allow document access in DingTalk' })).getAttribute('href'))
    .toBe(permissionUrl);
  fireEvent.click(screen.getByRole('button', { name: 'Continue reading' }));
  expect(await screen.findByRole('heading', { name: 'Review what your twin learned' })).toBeTruthy();
  expect(submissions).toHaveLength(2);
  expect(submissions[1]).toMatchObject({ cloud_provider: 'dingtalk', auto_sync_cloud: true, feishu_urls: [] });
  expect(screen.getByRole('switch', { name: 'Learn from DingTalk updates automatically' }).getAttribute('aria-checked')).toBe('true');
});

it('shows a progress indicator and the organization rejection after manual confirmation', async () => {
  const authUrl = 'https://login.dingtalk.com/oauth2/device/verify.htm?user_code=TEST';
  const pending = {
    connected: false, can_connect: true, authorization_id: 'organization-test',
    authorization_state: 'pending', verification_url: authUrl,
  };
  const rejection = 'Your organization has not enabled DingTalk CLI access. Ask an administrator to enable it, or reconnect and select an organization that has it enabled.';
  const failed = {
    ...pending, verification_url: null, authorization_state: 'failed',
    code: 'DINGTALK_ORG_ACCESS_REQUIRED', message: rejection,
  };
  let clickedConnect = false;
  let done = false;
  let finishConfirm: (() => void) | undefined;
  const respond = (body: object) => ({ ok: true, status: 200, text: async () => JSON.stringify(body) }) as Response;
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
    const path = String(input);
    if (path.includes('/dingtalk/connect?')) {
      clickedConnect = true;
      return respond(pending);
    }
    if (path.includes('/dingtalk/confirm?')) {
      return new Promise<Response>((resolve) => {
        finishConfirm = () => {
          done = true;
          resolve(respond(failed));
        };
      });
    }
    return respond(done ? failed : clickedConnect ? pending : { connected: false, can_connect: true });
  }));
  render(<><PersonalTwinLearning saving={false} onCancel={vi.fn()} onConfirm={vi.fn()} /></>);
  fireEvent.click(screen.getByRole('radio', { name: 'DingTalk' }));
  fireEvent.click(await screen.findByRole('button', { name: 'Connect DingTalk and learn' }));
  fireEvent.click(await screen.findByRole('button', { name: 'I have authorized' }));

  expect(screen.getByRole<HTMLButtonElement>('button', { name: 'Checking…' }).disabled).toBe(true);
  expect(screen.getByRole('status').textContent).toContain('Checking authorization…');
  expect(finishConfirm).toBeDefined();
  finishConfirm?.();

  expect((await screen.findByRole('alert')).textContent).toBe(rejection);
  expect(screen.getByRole('button', { name: 'Reconnect DingTalk' })).toBeTruthy();
  expect(screen.queryByText('Link expired')).toBeNull();
});
