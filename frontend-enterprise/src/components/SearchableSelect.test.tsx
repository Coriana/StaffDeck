// @vitest-environment jsdom

import { cleanup, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';

import SearchableSelect from './SearchableSelect';

const options = [
  { value: 'u1', label: 'Sam Lee', keywords: ['zhangsan'] },
  { value: 'u2', label: 'Kim Patel', keywords: ['lisi'] },
  { value: 'u3', label: 'Alex Taylor', keywords: ['wangwu'] },
];

function renderSelect(props: Partial<React.ComponentProps<typeof SearchableSelect>> = {}) {
  const onValueChange = vi.fn();
  return {
    onValueChange,
    ...render(
      <>
        <SearchableSelect
          value=""
          onValueChange={onValueChange}
          options={options}
          placeholder="Select Internal Member"
          searchPlaceholder="Search members"
          emptyText="No matching members"
          {...props}
        />
      </>,
    ),
  };
}

afterEach(() => {
  cleanup();
});

describe('SearchableSelect', () => {
  it('opens the list, focuses search and filters options by label', async () => {
    const user = userEvent.setup();
    const { onValueChange } = renderSelect();

    await user.click(screen.getByRole('combobox'));
    const input = await screen.findByPlaceholderText('Search members');
    expect(document.activeElement).toBe(input);
    expect(await screen.findByRole('option', { name: /Sam Lee/ })).toBeTruthy();

    await user.type(input, 'K');
    await waitFor(() => {
      expect(screen.queryByRole('option', { name: /Sam Lee/ })).toBeNull();
    });
    expect(screen.getByRole('option', { name: /Kim Patel/ })).toBeTruthy();

    await user.click(screen.getByRole('option', { name: /Kim Patel/ }));
    expect(onValueChange).toHaveBeenCalledWith('u2');
    await waitFor(() => {
      expect(screen.queryByRole('option', { name: /Kim Patel/ })).toBeNull();
    });
  });

  it('filters by keywords and shows empty text when nothing matches', async () => {
    const user = userEvent.setup();
    renderSelect();

    await user.click(screen.getByRole('combobox'));
    const input = await screen.findByPlaceholderText('Search members');
    await user.type(input, 'wangwu');
    expect(screen.getByRole('option', { name: /Alex Taylor/ })).toBeTruthy();

    await user.clear(input);
    await user.type(input, 'Not found');
    expect(screen.getByText('No matching members')).toBeTruthy();
    expect(screen.queryByRole('option')).toBeNull();
  });

  it('supports keyboard navigation and Enter to select', async () => {
    const user = userEvent.setup();
    const { onValueChange } = renderSelect();

    await user.click(screen.getByRole('combobox'));
    const input = await screen.findByPlaceholderText('Search members');
    await user.type(input, 'S');
    await user.keyboard('{Enter}');
    expect(onValueChange).toHaveBeenCalledWith('u1');
  });

  it('shows the selected label on the trigger', () => {
    renderSelect({ value: 'u2' });
    expect(screen.getByRole('combobox').textContent).toContain('Kim Patel');
  });
});
