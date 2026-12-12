import type { ChannelBindingRead } from '../types';

export type ChannelPresentation = {
  name: string;
  identifierLabel: string;
  userLabel: string;
  blurb: string;
  disconnectDescription: string;
};

const BUILT_IN_CHANNELS: Record<string, ChannelPresentation> = {
  wechat: {
    name: 'WeChat',
    identifierLabel: 'Bot ID',
    userLabel: 'WeChat user',
    blurb: 'Connect by scanning a QR code. WeChat users can chat with your employees directly.',
    disconnectDescription: 'Disconnecting takes the WeChat integration offline and requires scanning the QR code again to restore it. Conversation history is retained. Disconnect now?',
  },
  wecom: {
    name: 'WeCom',
    identifierLabel: 'Bot ID',
    userLabel: 'WeCom user',
    blurb: 'Connect with credentials from a WeCom bot.',
    disconnectDescription: 'Disconnecting stops the WeCom integration and requires reconfiguring credentials to restore it. Conversation history is retained. Disconnect now?',
  },
  wechat_kf: {
    name: 'WeChat Customer Service',
    identifierLabel: 'Customer Service Account ID',
    userLabel: 'WeChat Customer Service User',
    blurb: 'Connect external customer inquiries through the WeChat Customer Service API and reply automatically with a digital employee.',
    disconnectDescription: 'After disconnecting, WeChat Customer Service will stop receiving and replying to inquiries. Conversation history will be retained. Disconnect now?',
  },
  feishu: {
    name: 'Feishu',
    identifierLabel: 'App ID',
    userLabel: 'Feishu user',
    blurb: 'Connect employees through a Feishu app long connection.',
    disconnectDescription: 'Disconnecting stops the Feishu integration and requires reconfiguring application credentials to restore it. Conversation history is retained. Disconnect now?',
  },
  dingtalk: {
    name: 'DingTalk',
    identifierLabel: 'Client ID',
    userLabel: 'DingTalk user',
    blurb: 'Enter DingTalk Stream application credentials to connect the digital employee through a persistent connection.',
    disconnectDescription: 'Disconnecting stops the DingTalk integration and requires reconfiguring application credentials to restore it. Conversation history is retained. Disconnect now?',
  },
};

export function getChannelPresentation(channel: string, configuredName?: string): ChannelPresentation {
  const key = channel.trim().toLowerCase();
  const preset = BUILT_IN_CHANNELS[key];
  const name = configuredName?.trim() || preset?.name || (key || 'Channels');
  return {
    name,
    identifierLabel: preset?.identifierLabel || 'Channel identifier',
    userLabel: preset?.userLabel || `${name} user`,
    blurb: preset?.blurb || `Chat with a digital employee through ${name}.`,
    disconnectDescription:
      preset?.disconnectDescription ||
      `Disconnecting stops the ${name} integration and requires reconfiguring the channel to restore it. Conversation history is retained. Disconnect now?`,
  };
}

export const ROLE_LABEL: Record<string, string> = {
  admin: 'Administrator',
  owner: 'Owner',
  collaborator: 'Collaborator',
};

/** Only creators and administrators can delete bindings or manage collaborators. */
export function canDeleteBinding(binding: Pick<ChannelBindingRead, 'my_role'>): boolean {
  return binding.my_role === 'owner' || binding.my_role === 'admin';
}

/** Collaborators may also edit credentials, manage employees and enable the channel. */
export function canManageBinding(binding: Pick<ChannelBindingRead, 'my_role'>): boolean {
  return (
    binding.my_role === 'owner' ||
    binding.my_role === 'admin' ||
    binding.my_role === 'collaborator'
  );
}
