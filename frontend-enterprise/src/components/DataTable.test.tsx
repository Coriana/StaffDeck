// @vitest-environment jsdom

import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { DataTable, type DataTableColumn } from './DataTable';

type Row = {
  id: string;
  name: string;
};

describe('DataTable', () => {
  it('keeps a sticky action column visible in a horizontally scrollable table', () => {
    const columns: DataTableColumn<Row>[] = [
      { key: 'name', title: 'Name', dataIndex: 'name', width: 320 },
      {
        key: 'actions',
        title: 'Actions',
        width: 80,
        sticky: 'right',
        render: () => <button type="button">Edit</button>,
      },
    ];

    render(
      <DataTable
        aria-label="SOP List"
        columns={columns}
        data={[{ id: 'sop-1', name: 'Fault report' }]}
        rowKey={(row) => row.id}
      />,
    );

    const table = screen.getByRole('table', { name: 'SOP List' });
    const actionHeader = screen.getByRole('columnheader', { name: 'Actions' });
    const actionCell = screen.getByRole('button', { name: 'Edit' }).closest('td');

    expect(table.style.minWidth).toBe('400px');
    expect(actionHeader.className).toContain('sticky');
    expect(actionHeader.className).toContain('right-0');
    expect(actionCell?.className).toContain('sticky');
    expect(actionCell?.className).toContain('right-0');
    expect(actionCell?.className).toContain('bg-white');
    expect(screen.getByRole('columnheader', { name: 'Name' }).className).not.toContain('sticky');
  });
});
