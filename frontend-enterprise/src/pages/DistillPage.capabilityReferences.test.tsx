// @vitest-environment jsdom

import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';


import { EditableCapabilityReferencesLine } from './DistillPage';

describe('SOP capability references', () => {
  it('hides unavailable resources unless the node already references them', async () => {
    const user = userEvent.setup();

    render(
      <>
        <EditableCapabilityReferencesLine
          label="SOP Skills"
          values={[]}
          requiredValues={[]}
          options={[
            {
              value: 'skill_active',
              label: 'Available Skills',
              unavailableReason: undefined,
            },
            {
              value: 'skill_archived',
              label: 'Disabled Skill',
              unavailableReason: 'Skill is not enabled',
            },
          ]}
          emptyText="No skill selected"
          onChange={vi.fn()}
          onRequiredChange={vi.fn()}
        />
      </>,
    );

    await user.click(screen.getByRole('button', { name: /Select/ }));

    expect(screen.getByText('Available Skills')).toBeTruthy();
    expect(screen.queryByText('Disabled Skill')).toBeNull();
  });

  it('removes an unavailable optional reference with one state update', async () => {
    const user = userEvent.setup();
    const onChange = vi.fn();
    const onRequiredChange = vi.fn();

    render(
      <>
        <EditableCapabilityReferencesLine
          label="SOP Tools"
          values={['tool_missing']}
          requiredValues={[]}
          options={[]}
          emptyText="No tool selected"
          onChange={onChange}
          onRequiredChange={onRequiredChange}
        />
      </>,
    );

    await user.click(screen.getByRole('button', { name: /1 selected/ }));
    await user.click(screen.getByRole('checkbox', { name: 'Deselect tool_missing' }));

    expect(onChange).toHaveBeenCalledOnce();
    expect(onChange).toHaveBeenCalledWith([]);
    expect(onRequiredChange).not.toHaveBeenCalled();
  });
});
