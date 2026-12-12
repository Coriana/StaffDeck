import { describe, expect, it } from 'vitest';

import {
  EMPLOYEE_AVATAR_PRESETS,
  EMPLOYEE_TEMPLATES,
  employeeAvatarImage,
  employeeBlankMetadata,
  employeeMetadataFromTemplate,
  employeeProfile,
  employeeRoleName,
  isEmptyDefaultKnowledgeBase,
} from './employee';
import type { AgentProfileRead, KnowledgeBaseRead } from './types';

const EXPANDED_EMPLOYEES = [
  ['sales-advisor', 'sales-handshake', 'Sales', 'Sales Advisor', 'staffdeck-avatar-sales.png'],
  ['marketing-planner', 'marketing-spark', 'Marketing', 'Marketing Planner', 'staffdeck-avatar-marketing.png'],
  ['procurement-coordinator', 'procurement-check', 'Procurement', 'Procurement Coordinator', 'staffdeck-avatar-procurement.png'],
  ['project-manager', 'project-board', 'Project Management', 'Project Manager', 'staffdeck-avatar-project.png'],
  ['data-analyst', 'data-insight', 'Data Analysis', 'Business Analyst', 'staffdeck-avatar-data.png'],
] as const;

describe('employee metadata across language upgrades', () => {
  it('keeps a missing role out of the saved profile and preserves an explicit role matching the placeholder', () => {
    const blank = { metadata: employeeBlankMetadata() } as AgentProfileRead;
    expect(employeeRoleName(blank)).toBe('');
    const placeholder = employeeProfile(blank).roleName;
    expect(placeholder).toBe('Role not set');
    const explicit = { metadata: employeeBlankMetadata({ role_name: placeholder }) } as AgentProfileRead;
    expect(employeeRoleName(explicit)).toBe(placeholder);
  });

  it('recognizes an empty system base by tenant ID regardless of its label, but shows its documents', () => {
    const base: KnowledgeBaseRead = {
      id: 'kb_example_default', tenant_id: 'example', name: 'Legacy label', status: 'active',
      document_count: 0, bucket_count: 0, chunk_count: 0, created_at: '', updated_at: '',
    };
    expect(isEmptyDefaultKnowledgeBase(base)).toBe(true);
    expect(isEmptyDefaultKnowledgeBase({ ...base, document_count: 1 })).toBe(false);
    expect(isEmptyDefaultKnowledgeBase({ ...base, id: 'kb_custom' })).toBe(false);
  });
});

describe('expanded employee presets', () => {
  it.each(EXPANDED_EMPLOYEES)(
    'registers %s with its own avatar and template metadata',
    (roleKey, avatarPreset, categoryName, roleName, avatarFilename) => {
      const preset = EMPLOYEE_AVATAR_PRESETS.find((item) => item.key === avatarPreset);
      const template = EMPLOYEE_TEMPLATES.find((item) => item.key === roleKey);
      const metadata = employeeMetadataFromTemplate(roleKey);
      const avatarImage = employeeAvatarImage({
        avatarKind: 'preset',
        avatarImage: '',
        avatarPreset,
      });

      expect(preset?.label).toContain(categoryName);
      expect(template).toMatchObject({ roleName, avatarPreset });
      expect(metadata).toMatchObject({
        role_key: roleKey,
        role_name: roleName,
        avatar_kind: 'preset',
        avatar_preset: avatarPreset,
      });
      expect(avatarImage).toContain(avatarFilename);
    },
  );

  it('uses a distinct illustration for each expanded employee', () => {
    const images = EXPANDED_EMPLOYEES.map(([, avatarPreset]) => employeeAvatarImage({
      avatarKind: 'preset',
      avatarImage: '',
      avatarPreset,
    }));

    expect(new Set(images)).toHaveLength(EXPANDED_EMPLOYEES.length);
  });
});
