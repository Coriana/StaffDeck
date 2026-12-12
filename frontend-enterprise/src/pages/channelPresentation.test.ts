import { describe, expect, it } from 'vitest';

import {
  canDeleteBinding,
  canManageBinding,
  getChannelPresentation,
  ROLE_LABEL,
} from './channelPresentation';

describe('channel presentation', () => {
  it.each([
    ['wechat', 'WeChat', 'WeChat user', 'Bot ID'],
    ['wecom', 'WeCom', 'WeCom user', 'Bot ID'],
    ['feishu', 'Feishu', 'Feishu user', 'App ID'],
  ])('%s uses its actual channel labels', (channel, name, userLabel, identifierLabel) => {
    const presentation = getChannelPresentation(channel);
    expect(presentation.name).toBe(name);
    expect(presentation.userLabel).toBe(userLabel);
    expect(presentation.identifierLabel).toBe(identifierLabel);
    expect(presentation.disconnectDescription).toContain(name);
  });

  it('prefers the configured channel name for newly added channels', () => {
    const presentation = getChannelPresentation('custom', 'Internal collaboration');
    expect(presentation.name).toBe('Internal collaboration');
    expect(presentation.userLabel).toBe('Internal collaboration user');
    expect(presentation.blurb).toBe('Chat with a digital employee through Internal collaboration.');
  });
});

describe('channel binding manager roles', () => {
  it.each([
    ['admin', true],
    ['owner', true],
    ['collaborator', false],
    [null, false],
    [undefined, false],
  ])('my_role=%s can delete binding? %s', (role, expected) => {
    expect(canDeleteBinding({ my_role: (role as string | null | undefined) ?? null })).toBe(expected);
  });

  it.each([
    ['admin', true],
    ['owner', true],
    ['collaborator', true],
    [null, false],
    [undefined, false],
  ])('my_role=%s can manage binding? %s', (role, expected) => {
    expect(canManageBinding({ my_role: (role as string | null | undefined) ?? null })).toBe(expected);
  });

  it('exposes role labels for known roles', () => {
    expect(ROLE_LABEL.admin).toBe('Administrator');
    expect(ROLE_LABEL.owner).toBe('Owner');
    expect(ROLE_LABEL.collaborator).toBe('Collaborator');
  });
});
