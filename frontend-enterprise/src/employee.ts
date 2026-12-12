import type { AgentProfileRead, AgentResourceBindingRead, AgentResourceType, KnowledgeBaseRead } from './types';
import { formatCount } from '@/lib/utils';
import {
  isEmployeeOwnedBy,
  isEnterpriseAdmin,
  isGalleryEmployee,
  type EnterpriseAuthUser,
} from './auth';

import avatarAfterSales from './assets/staffdeck/staffdeck-avatar-after-sales.png';
import avatarCommerce from './assets/staffdeck/staffdeck-avatar-commerce.png';
import avatarData from './assets/staffdeck/staffdeck-avatar-data.png';
import avatarDefault from './assets/staffdeck/staffdeck-avatar-default.png';
import avatarKnowledge from './assets/staffdeck/staffdeck-avatar-knowledge.png';
import avatarMarketing from './assets/staffdeck/staffdeck-avatar-marketing.png';
import avatarOps from './assets/staffdeck/staffdeck-avatar-ops.png';
import avatarOverall from './assets/staffdeck/staffdeck-avatar-overall.png';
import avatarProcurement from './assets/staffdeck/staffdeck-avatar-procurement.png';
import avatarProject from './assets/staffdeck/staffdeck-avatar-project.png';
import avatarQuality from './assets/staffdeck/staffdeck-avatar-quality.png';
import avatarSales from './assets/staffdeck/staffdeck-avatar-sales.png';
import avatarService from './assets/staffdeck/staffdeck-avatar-service.png';

export type EmployeeProfile = {
  roleKey: string;
  roleName: string;
  avatarText: string;
  avatarTone: string;
  avatarKind: 'preset' | 'upload';
  avatarPreset: string;
  avatarImage: string;
  onboardedAt: string;
  workStyles: string[];
  expertiseTags: string[];
  workModes: string[];
};

export type EmployeeAvatarPreset = {
  key: string;
  label: string;
  text: string;
  tone: string;
};

export type EmployeeTemplate = {
  key: string;
  roleName: string;
  avatarText: string;
  avatarTone: string;
  avatarPreset: string;
  description: string;
  workStyles: string[];
  expertiseTags: string[];
  workModes: string[];
};

type EmployeeAgentLike = {
  id?: string;
  name?: string;
  is_overall?: boolean;
  metadata?: Record<string, unknown>;
};

export const EMPLOYEE_AVATAR_PRESETS: EmployeeAvatarPreset[] = [
  { key: 'service-orbit', label: 'R&D Employee', text: 'R', tone: 'teal' },
  { key: 'after-sales-seal', label: 'Administrative Employee', text: 'A', tone: 'copper' },
  { key: 'knowledge-node', label: 'Knowledge Operations Employee', text: 'K', tone: 'olive' },
  { key: 'commerce-compass', label: 'Finance Employee', text: 'F', tone: 'blue' },
  { key: 'ops-grid', label: 'HR Employee', text: 'H', tone: 'ink' },
  { key: 'quality-star', label: 'Legal Employee', text: 'L', tone: 'gold' },
  { key: 'sales-handshake', label: 'Sales Employee', text: 'S', tone: 'cobalt' },
  { key: 'marketing-spark', label: 'Marketing Employee', text: 'M', tone: 'coral' },
  { key: 'procurement-check', label: 'Procurement Employee', text: 'P', tone: 'forest' },
  { key: 'project-board', label: 'Project Management Employee', text: 'P', tone: 'charcoal' },
  { key: 'data-insight', label: 'Data Analysis Employee', text: 'D', tone: 'navy' },
];

export const DEFAULT_AVATAR_PRESET = 'service-orbit';

const PRESET_AVATAR_IMAGES: Record<string, string> = {
  'service-orbit': avatarService,
  'after-sales-seal': avatarAfterSales,
  'knowledge-node': avatarKnowledge,
  'commerce-compass': avatarCommerce,
  'ops-grid': avatarOps,
  'quality-star': avatarQuality,
  'sales-handshake': avatarSales,
  'marketing-spark': avatarMarketing,
  'procurement-check': avatarProcurement,
  'project-board': avatarProject,
  'data-insight': avatarData,
  overall: avatarOverall,
};

type AvatarSource = Pick<EmployeeProfile, 'avatarKind' | 'avatarImage' | 'avatarPreset'>;

export function isUploadedAvatar(profile: AvatarSource): boolean {
  return profile.avatarKind === 'upload' && Boolean(profile.avatarImage);
}

/** Resolve the image URL for an employee avatar (uploaded image or preset illustration). */
export function employeeAvatarImage(profile: AvatarSource): string {
  if (isUploadedAvatar(profile)) return profile.avatarImage;
  return PRESET_AVATAR_IMAGES[profile.avatarPreset || DEFAULT_AVATAR_PRESET] || avatarDefault;
}

export const EMPLOYEE_TEMPLATES: EmployeeTemplate[] = [
  {
    key: 'service-specialist',
    roleName: 'R&D',
    avatarText: 'R',
    avatarTone: 'teal',
    avatarPreset: 'service-orbit',
    description: 'Finds technical references, breaks down coding tasks, runs SOPs and documents deliveries.',
    workStyles: ['Goal-oriented', 'Evidence-based', 'Traceable actions'],
    expertiseTags: ['R&D Collaboration', 'Code Search', 'SOP Execution'],
    workModes: ['Clarify requirements', 'Find references', 'Track implementation'],
  },
  {
    key: 'after-sales',
    roleName: 'Administration',
    avatarText: 'A',
    avatarTone: 'copper',
    avatarPreset: 'after-sales-seal',
    description: 'Takes meeting notes, files documents, follows up across teams and shares results.',
    workStyles: ['Process-oriented', 'Prompt follow-up', 'Traceable actions'],
    expertiseTags: ['Document Management', 'Meeting Notes', 'Task Follow-Up'],
    workModes: ['Confirm tasks', 'Plan next steps', 'Share results'],
  },
  {
    key: 'knowledge-operator',
    roleName: 'Knowledge Operations',
    avatarText: 'K',
    avatarTone: 'olive',
    avatarPreset: 'knowledge-node',
    description: 'Searches the knowledge base, organizes documents, checks facts and saves verified answers for reuse.',
    workStyles: ['Evidence-based', 'Organized', 'Continuous learning'],
    expertiseTags: ['Knowledge Retrieval', 'Document Management', 'Information Design'],
    workModes: ['Find references', 'Organize documents', 'Answer questions'],
  },
  {
    key: 'commerce-guide',
    roleName: 'Finance',
    avatarText: 'F',
    avatarTone: 'blue',
    avatarPreset: 'commerce-compass',
    description: 'Checks expense claims, explains budget rules, finds financial guidance and flags risks.',
    workStyles: ['Evidence-based', 'Consistent', 'Risk-aware'],
    expertiseTags: ['Expense Verification', 'Budget Rules', 'Data Review'],
    workModes: ['Check policy', 'Verify documents', 'Explain findings'],
  },
  {
    key: 'sales-advisor',
    roleName: 'Sales Advisor',
    avatarText: 'S',
    avatarTone: 'cobalt',
    avatarPreset: 'sales-handshake',
    description: 'Helps sales teams clarify customer needs, prepare communications and agree on next steps. Asks for human confirmation before making commitments or acting on incomplete information.',
    workStyles: ['Clear Goals', 'Careful Commitments'],
    expertiseTags: ['Requirements Clarification', 'Opportunity Advancement', 'Customer Communication'],
    workModes: ['Q&A', 'Process Guidance'],
  },
  {
    key: 'marketing-planner',
    roleName: 'Marketing Planner',
    avatarText: 'M',
    avatarTone: 'coral',
    avatarPreset: 'marketing-spark',
    description: 'Turns campaign goals, audiences and channels into content briefs and publishing checklists. Flags unsupported claims, unlicensed assets and commitments that need approval.',
    workStyles: ['Audience-focused', 'Fact-conscious'],
    expertiseTags: ['Content Planning', 'Campaign Brief', 'Publication Checks'],
    workModes: ['Q&A', 'Content Planning'],
  },
  {
    key: 'procurement-coordinator',
    roleName: 'Procurement Coordinator',
    avatarText: 'P',
    avatarTone: 'forest',
    avatarPreset: 'procurement-check',
    description: 'Documents purchasing requirements, compares suppliers against the same criteria and prepares approval materials. Leaves decisions and commitments to authorized buyers and approvers.',
    workStyles: ['Compliance First', 'Traceable Information'],
    expertiseTags: ['Procurement Requirements', 'Supplier Comparison', 'Approval Preparation'],
    workModes: ['Q&A', 'Process Guidance'],
  },
  {
    key: 'project-manager',
    roleName: 'Project Manager',
    avatarText: 'P',
    avatarTone: 'charcoal',
    avatarPreset: 'project-board',
    description: 'Turns goals, milestones, responsibilities and risks into a delivery checklist. Flags cross-team conflicts and scope changes that need escalation.',
    workStyles: ['Action-oriented', 'Transparent Risks'],
    expertiseTags: ['Milestones', 'Risk Tracking', 'Collaborative Delivery'],
    workModes: ['Q&A', 'Project Structuring'],
  },
  {
    key: 'data-analyst',
    roleName: 'Business Analyst',
    avatarText: 'D',
    avatarTone: 'navy',
    avatarPreset: 'data-insight',
    description: 'Helps teams define metrics, time periods and comparisons. Separates facts, calculations and assumptions so others can verify the analysis.',
    workStyles: ['Rigorous Definitions', 'Traceable Conclusions'],
    expertiseTags: ['Metric Definitions', 'Trend Analysis', 'Business Review'],
    workModes: ['Q&A', 'Analysis Framework'],
  },
];

export function staffdeckDisplayText(value: string): string {
  return value;
}

export function isDefaultEmployeeAgent(agent?: EmployeeAgentLike | null): boolean {
  if (!agent || agent.is_overall) return false;
  const metadata = agent.metadata || {};
  return metadata.is_default_employee === true;
}

export function preferredEmployeeAgent<T extends EmployeeAgentLike>(agents: T[]): T | undefined {
  return agents.find(isDefaultEmployeeAgent) || agents.find((item) => !item.is_overall);
}

export type EmployeeVisibilityOptions = {
  activeOnly?: boolean;
  excludeAgentId?: string;
  includeDefault?: boolean;
  includeOverall?: boolean;
};

function directoryAccess(agent: AgentProfileRead): Record<string, boolean> | null {
  const value = agent.metadata?.directory_access;
  return value && typeof value === 'object' ? value as Record<string, boolean> : null;
}

export function canAccessEmployeeAgent(
  agent: AgentProfileRead,
  user?: EnterpriseAuthUser | null,
  options: EmployeeVisibilityOptions = {},
): boolean {
  if (options.excludeAgentId && agent.id === options.excludeAgentId) return false;
  if (options.activeOnly && agent.status !== 'active') return false;

  const includeOverall = options.includeOverall ?? false;
  const access = directoryAccess(agent);
  if (access) return (!agent.is_overall || includeOverall) && access.can_view === true;
  if (isEnterpriseAdmin(user)) return includeOverall || !agent.is_overall;
  if (agent.is_overall) return false;

  const includeDefault = options.includeDefault ?? false;
  return (
    (includeDefault && isDefaultEmployeeAgent(agent))
    || isEmployeeOwnedBy(agent, user)
    || isGalleryEmployee(agent)
  );
}

export function isEmployeeUsedByCurrentUser(agent: AgentProfileRead): boolean {
  const metadata = agent.metadata || {};
  return metadata.used_by_current_user === true || metadata.chat_used_by_current_user === true;
}

export function canSelectCurrentEmployeeAgent(
  agent: AgentProfileRead,
  user?: EnterpriseAuthUser | null,
  options: EmployeeVisibilityOptions = {},
): boolean {
  if (options.excludeAgentId && agent.id === options.excludeAgentId) return false;
  if (options.activeOnly && agent.status !== 'active') return false;

  const includeOverall = options.includeOverall ?? false;
  const access = directoryAccess(agent);
  if (access) return (!agent.is_overall || includeOverall) && access.can_use === true
    && (!access.public || access.owned || access.shared || isEmployeeUsedByCurrentUser(agent));
  if (isEnterpriseAdmin(user)) {
    if (agent.is_overall) return includeOverall;
    if (isGalleryEmployee(agent) && !isEmployeeOwnedBy(agent, user)) {
      return isEmployeeUsedByCurrentUser(agent);
    }
    return true;
  }
  if (agent.is_overall) return false;

  const includeDefault = options.includeDefault ?? false;
  return (
    (includeDefault && isDefaultEmployeeAgent(agent))
    || isEmployeeOwnedBy(agent, user)
    || (isGalleryEmployee(agent) && isEmployeeUsedByCurrentUser(agent))
  );
}

export function canManageEmployeeAgent(
  agent: AgentProfileRead,
  user?: EnterpriseAuthUser | null,
): boolean {
  const access = directoryAccess(agent);
  if (access) return access.can_manage === true;
  if (agent.is_overall) return isEnterpriseAdmin(user);
  return isEnterpriseAdmin(user) || isEmployeeOwnedBy(agent, user);
}

export function isMyEmployeeAgent(
  agent: AgentProfileRead,
  user?: EnterpriseAuthUser | null,
): boolean {
  return !agent.is_overall && isEmployeeOwnedBy(agent, user);
}

export function visibleEmployeeAgents(
  rows: AgentProfileRead[],
  user?: EnterpriseAuthUser | null,
  options: EmployeeVisibilityOptions = {},
): AgentProfileRead[] {
  return rows.filter((agent) => canAccessEmployeeAgent(agent, user, options));
}

export function currentEmployeeAgents(
  rows: AgentProfileRead[],
  user?: EnterpriseAuthUser | null,
  options: EmployeeVisibilityOptions = {},
): AgentProfileRead[] {
  return rows.filter((agent) => canSelectCurrentEmployeeAgent(agent, user, options));
}

export function openGalleryAgent(rows: AgentProfileRead[]): AgentProfileRead | undefined {
  return rows.find((agent) => agent.is_overall);
}

export function openGalleryAgentId(rows: AgentProfileRead[]): string {
  return openGalleryAgent(rows)?.id || '';
}

export function openGalleryImportSourceOptions(
  rows: AgentProfileRead[],
  label: string,
): Array<{ value: string; label: string }> {
  const agentId = openGalleryAgentId(rows);
  return agentId ? [{ value: agentId, label }] : [];
}

function asStringArray(value: unknown): string[] {
  return Array.isArray(value) ? value.map(String).filter(Boolean) : [];
}

function stringFromMeta(metadata: Record<string, unknown>, key: string): string {
  const value = metadata[key];
  return typeof value === 'string' ? value : '';
}

function firstString(...values: unknown[]): string {
  for (const value of values) {
    if (typeof value === 'string' && value.trim()) return value.trim();
  }
  return '';
}

export function creatorNameFromMetadata(
  metadata?: Record<string, unknown> | null,
  fallback = '',
): string {
  const meta = metadata || {};
  const creator = firstString(
    meta.creator_name,
    meta.created_by,
    meta.created_by_display_name,
    meta.created_by_username,
    meta.owner_display_name,
    meta.owner_username,
    meta.gallery_published_by,
    meta.created_by_user_id,
    meta.owner_user_id,
  );
  if (!creator) return fallback;
  const normalized = creator.trim();
  return normalized || fallback;
}

export function displayNameWithCreator(name: string, creator?: string): string {
  const cleanName = name.trim() || 'Untitled';
  const cleanCreator = (creator || '').trim();
  if (!cleanCreator) return cleanName;
  return `${cleanName} @${cleanCreator}`;
}

export function employeeRoleName(agent?: AgentProfileRead | null): string {
  const metadata = agent?.metadata || {};
  return stringFromMeta(metadata, 'role_name')
    || EMPLOYEE_TEMPLATES.find((item) => item.key === metadata.role_key)?.roleName
    || '';
}

export function employeeProfile(agent?: AgentProfileRead | null): EmployeeProfile {
  const metadata = agent?.metadata || {};
  const template = EMPLOYEE_TEMPLATES.find((item) => item.key === metadata.role_key);
  const preset = EMPLOYEE_AVATAR_PRESETS.find((item) => item.key === metadata.avatar_preset)
    || (template ? EMPLOYEE_AVATAR_PRESETS.find((item) => item.key === template.avatarPreset) : undefined)
    || EMPLOYEE_AVATAR_PRESETS[0];
  const isOverall = Boolean(agent?.is_overall);
  const avatarKind = stringFromMeta(metadata, 'avatar_kind') === 'upload' && (stringFromMeta(metadata, 'avatar_image') || stringFromMeta(metadata, 'avatar_resource_url'))
    ? 'upload'
    : 'preset';
  return {
    roleKey: stringFromMeta(metadata, 'role_key') || template?.key || '',
    roleName: isOverall ? 'Marketplace' : employeeRoleName(agent) || 'Role not set',
    avatarText: isOverall ? 'M' : stringFromMeta(metadata, 'avatar_text') || preset.text || template?.avatarText || 'E',
    avatarTone: isOverall ? 'overall' : stringFromMeta(metadata, 'avatar_tone') || preset.tone || template?.avatarTone || 'teal',
    avatarKind: isOverall ? 'preset' : avatarKind,
    avatarPreset: isOverall ? 'overall' : stringFromMeta(metadata, 'avatar_preset') || preset.key,
    avatarImage: isOverall ? '' : stringFromMeta(metadata, 'avatar_image') || stringFromMeta(metadata, 'avatar_resource_url'),
    onboardedAt: stringFromMeta(metadata, 'onboarded_at') || agent?.created_at?.slice(0, 10) || '-',
    workStyles: asStringArray(metadata.work_styles),
    expertiseTags: asStringArray(metadata.expertise_tags),
    workModes: asStringArray(metadata.work_modes),
  };
}

export function employeeDisplayName(agent?: AgentProfileRead | null): string {
  if (!agent) return 'Digital Employee';
  if (agent.is_overall) return 'Marketplace';
  return agent.name || 'Digital Employee';
}

export function employeeCreatorName(agent?: AgentProfileRead | null): string {
  return creatorNameFromMetadata(agent?.metadata);
}

export function employeeDisplayNameWithCreator(agent?: AgentProfileRead | null): string {
  return displayNameWithCreator(employeeDisplayName(agent), employeeCreatorName(agent));
}

export function resourceCreatorName(resource?: { metadata?: Record<string, unknown> } | null): string {
  return creatorNameFromMetadata(resource?.metadata);
}

export function isEmptyDefaultKnowledgeBase(item: KnowledgeBaseRead): boolean {
  if (item.document_count || item.bucket_count || item.chunk_count) return false;
  if (item.metadata?.created_from_document_upload && !item.metadata.source_document_id) return true;
  // Older installations may still display the original label for the same system base.
  return item.id === `kb_${item.tenant_id}_default` || item.name === 'Default Knowledge Base';
}

export function knowledgeBaseCounts(item: KnowledgeBaseRead): string {
  return [
    formatCount(item.document_count, 'document'),
    formatCount(item.bucket_count, 'index', 'indexes'),
    formatCount(item.chunk_count, 'citation'),
  ].join(' / ');
}

export function resourceDisplayNameWithCreator(
  name: string,
  resource?: { metadata?: Record<string, unknown> } | null,
): string {
  return displayNameWithCreator(name, resourceCreatorName(resource));
}

export function resourceCount(resources: AgentResourceBindingRead[] | undefined, type: AgentResourceBindingRead['resource_type']): number {
  return (resources || []).filter((item) => (
    item.resource_type === type
    && item.status !== 'deleted'
    && item.status !== 'inactive'
  )).length;
}

/** Employees selectable in the chat sidebar: active employees visible to the current user. */
export function visibleChatEmployees(
  rows: AgentProfileRead[],
  user?: EnterpriseAuthUser | null,
): AgentProfileRead[] {
  return currentEmployeeAgents(rows, user, { activeOnly: true });
}

export function agentResourceCount(agent: AgentProfileRead, resourceType: AgentResourceType): number {
  const counts = agent.metadata?.resource_counts as Record<string, number> | undefined;
  if (agent.metadata?.directory_summary && counts) return counts[resourceType] || 0;
  return (agent.resources || []).filter((resource) => (
    resource.resource_type === resourceType
    && resource.status !== 'deleted'
    && resource.status !== 'inactive'
  )).length;
}

export function activeResourceCount(resources: AgentResourceBindingRead[] | undefined): number {
  return (resources || []).filter((item) => item.status === 'active').length;
}

export function employeeMetadataFromTemplate(templateKey: string, currentMetadata: Record<string, unknown> = {}): Record<string, unknown> {
  const template = EMPLOYEE_TEMPLATES.find((item) => item.key === templateKey) || EMPLOYEE_TEMPLATES[0];
  return {
    ...currentMetadata,
    role_key: template.key,
    role_name: template.roleName,
    avatar_text: template.avatarText,
    avatar_tone: template.avatarTone,
    avatar_kind: 'preset',
    avatar_preset: template.avatarPreset,
    onboarded_at: currentMetadata.onboarded_at || new Date().toISOString().slice(0, 10),
    work_styles: template.workStyles,
    expertise_tags: template.expertiseTags,
    work_modes: template.workModes,
  };
}

export function employeeBlankMetadata(currentMetadata: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    ...currentMetadata,
    blank_onboarding: true,
    role_key: stringFromMeta(currentMetadata, 'role_key'),
    role_name: stringFromMeta(currentMetadata, 'role_name'),
    avatar_text: stringFromMeta(currentMetadata, 'avatar_text') || 'E',
    avatar_tone: stringFromMeta(currentMetadata, 'avatar_tone') || 'teal',
    avatar_kind: stringFromMeta(currentMetadata, 'avatar_kind') || 'preset',
    avatar_preset: stringFromMeta(currentMetadata, 'avatar_preset') || EMPLOYEE_AVATAR_PRESETS[0].key,
    onboarded_at: currentMetadata.onboarded_at || new Date().toISOString().slice(0, 10),
    work_styles: asStringArray(currentMetadata.work_styles),
    expertise_tags: asStringArray(currentMetadata.expertise_tags),
    work_modes: asStringArray(currentMetadata.work_modes),
  };
}
