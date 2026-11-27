import {fireEvent, render, screen, within} from '@testing-library/react';
import {afterEach, expect, it, vi} from 'vitest';
import type {ViewBlock} from '../types';
import PluginBlockRenderer from './PluginBlockRenderer';

afterEach(() => {vi.restoreAllMocks();});

it('renders metrics, key-value, sortable/filterable table, code, safe markdown, tunnel hints, notices, and revokes media blob URLs', () => {
  const createUrl = vi.fn(() => 'blob:http://localhost/test-img');
  const revokeUrl = vi.fn();
  vi.stubGlobal('URL', {...URL, createObjectURL: createUrl, revokeObjectURL: revokeUrl});

  const blocks: ViewBlock[] = [
    {kind: 'metrics', title: 'Summary', items: [{label: 'GPUs', value: '2', tone: 'ok'}]},
    {kind: 'key_value', title: 'Meta', items: [{key: 'Path', value: '/srv/a.log', mono: true}]},
    {
      kind: 'table',
      title: 'Jobs',
      columns: ['ID', 'Name'],
      rows: [['2', 'eval'], ['1', 'train'], ['3', 'prep'], ['4', 'bench']],
      truncated: false,
      total_rows: 4,
    },
    {kind: 'code', title: 'Snippet', language: 'python', text: 'print("ok")', line_start: 1, truncated: false},
    {kind: 'markdown', title: 'Doc', text: '# Heading\n\n- item **bold** `code`\n\n<script>alert(1)</script>'},
    {
      kind: 'media',
      title: 'Chart',
      media_type: 'image/png',
      bytes_base64: 'iVBORw0KGgo=',
      filename: 'chart.png',
      size_bytes: 8,
      width: 2,
      height: 2,
    },
    {kind: 'tunnel_hint', title: 'Jupyter', tunnel_name: 'lab-nb', forward: '127.0.0.1:8888:127.0.0.1:8888', running: true, command: 'hoploom tunnel close lab-nb'},
    {kind: 'notice', tone: 'warn', message: 'Truncated preview'},
  ];

  const view = render(<PluginBlockRenderer blocks={blocks}/>);

  expect(screen.getByText('GPUs')).toBeVisible();
  expect(screen.getByText('/srv/a.log')).toBeVisible();

  // Table sort & local filter
  const table = screen.getByRole('table');
  fireEvent.click(within(table).getByRole('button', {name: 'ID'}));
  expect(within(table).getAllByRole('row')[1]).toHaveTextContent('train');
  fireEvent.change(screen.getByRole('textbox', {name: 'Filter Jobs'}), {target: {value: 'eval'}});
  expect(within(table).getAllByRole('row')).toHaveLength(2);

  // Markdown never injects raw <script> tags
  expect(document.querySelector('script')).toBeNull();
  expect(screen.getByText('Heading')).toBeVisible();
  expect(screen.getByText('bold')).toBeVisible();

  // Media uses object URL via Blob and revokes it on unmount
  const img = screen.getByRole('img', {name: 'chart.png'});
  expect(img).toHaveAttribute('src', 'blob:http://localhost/test-img');
  expect(createUrl).toHaveBeenCalledOnce();

  expect(screen.getByText('$ hoploom tunnel close lab-nb')).toBeVisible();
  expect(screen.getByText('Truncated preview')).toBeVisible();

  view.unmount();
  expect(revokeUrl).toHaveBeenCalledWith('blob:http://localhost/test-img');
  vi.unstubAllGlobals();
});
