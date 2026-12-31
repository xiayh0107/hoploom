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

it('renders YAML frontmatter cleanly, merges markdown source into a view switcher, and supports code find/wrap/lines', () => {
  const mdText = [
    '---',
    'version: alpha',
    'name: Calm Console',
    '---',
    '',
    '# Overview',
    '',
    '> Important quote',
    '',
    '```yaml',
    'mode: quiet',
    '```',
  ].join('\n');

  const blocks: ViewBlock[] = [
    {kind: 'markdown', title: 'File preview', text: mdText},
    {kind: 'code', title: 'Markdown source', language: 'markdown', text: mdText, line_start: 1, truncated: false},
  ];

  render(<PluginBlockRenderer blocks={blocks} variant="pane"/>);

  // Frontmatter stays structured instead of collapsing into a prose paragraph.
  expect(screen.getByText('Frontmatter · 2 lines')).toBeVisible();
  expect(document.querySelector('.plugin-frontmatter-code')?.textContent).toBe('version: alpha\nname: Calm Console');
  expect(screen.getByRole('heading', {name: 'Overview'})).toBeVisible();
  expect(screen.getByText('Important quote')).toBeVisible();

  // Duplicate Markdown source block is merged behind Rendered / Source toggle.
  const modeGroup = screen.getByRole('group', {name: 'Markdown view mode'});
  expect(within(modeGroup).getByRole('button', {name: 'Rendered'})).toHaveAttribute('aria-pressed', 'true');
  fireEvent.click(within(modeGroup).getByRole('button', {name: 'Source'}));
  expect(within(screen.getByRole('group', {name: 'Markdown view mode'})).getByRole('button', {name: 'Source'})).toHaveAttribute('aria-pressed', 'true');

  // Code viewer offers Wrap, Lines, and Find with match stepping.
  const wrapBtn = screen.getByRole('button', {name: 'Wrap'});
  expect(wrapBtn).toHaveAttribute('aria-pressed', 'false');
  fireEvent.click(wrapBtn);
  expect(wrapBtn).toHaveAttribute('aria-pressed', 'true');

  const linesBtn = screen.getByRole('button', {name: 'Lines'});
  expect(linesBtn).toHaveAttribute('aria-pressed', 'true');
  fireEvent.click(linesBtn);
  expect(linesBtn).toHaveAttribute('aria-pressed', 'false');

  const findInput = screen.getByRole('textbox', {name: 'Find in Markdown source'});
  fireEvent.change(findInput, {target: {value: '---'}});
  expect(screen.getByRole('status')).toHaveTextContent('1/2');
  fireEvent.click(screen.getByRole('button', {name: 'Next match'}));
  expect(screen.getByRole('status')).toHaveTextContent('2/2');
});

it('filters and sorts a result sample locally, with its source available without losing the filter', () => {
  render(<PluginBlockRenderer variant="pane" blocks={[
    {kind:'code', title:'File preview', language:'csv', text:'run,score\nA,-3.1\nB,2.5\nC,1e-6\nD,0.25', line_start:1, truncated:false},
    {kind:'table', title:'CSV', columns:['run','score'], rows:[['A','-3.1'],['B','2.5'],['C','1e-6'],['D','0.25']], truncated:false, total_rows:4},
  ]}/>);
  expect(screen.queryByText('run,score')).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', {name:'score'}));
  expect(screen.getAllByRole('row').slice(1).map(row => row.children[0].textContent)).toEqual(['A','C','D','B']);
  fireEvent.change(screen.getByLabelText('Filter CSV'), {target:{value:'zzz'}});
  fireEvent.click(screen.getByRole('button', {name:'Source'}));
  expect(screen.getByRole('button', {name:'Source'})).toHaveFocus();
  expect(screen.getByText('run,score')).toBeVisible();
  fireEvent.click(screen.getByRole('button', {name:'Table'}));
  expect(screen.getByLabelText('Filter CSV')).toHaveValue('zzz');
  fireEvent.click(screen.getByRole('button', {name:'Clear filter'}));
  expect(screen.getByLabelText('Filter CSV')).toHaveFocus();
  expect(screen.getAllByRole('row')).toHaveLength(5);
});

it('orders integer IDs outside the safe Number range without merging distinct values', () => {
  const rows = [['9007199254740993'], ['9007199254740992'], ['-10'], ['-20']];
  render(<PluginBlockRenderer blocks={[
    {kind:'code', title:'File preview', language:'tsv', text:'id', line_start:1, truncated:false},
    {kind:'table', title:'TSV', columns:['id'], rows, truncated:false, total_rows:4},
  ]}/>);
  fireEvent.click(screen.getByRole('button', {name:'id'}));
  expect(screen.getAllByRole('cell').map(cell => cell.textContent))
    .toEqual(['-20', '-10', '9007199254740992', '9007199254740993']);
});

it('keeps empty scores last in either direction and resets column state on a new schema', () => {
  function preview(columns: string[], rows: string[][]) {
    return <PluginBlockRenderer blocks={[
      {kind:'code', title:'File preview', language:'csv', text:[columns, ...rows].join('\n'), line_start:1, truncated:false},
      {kind:'table', title:'CSV', columns, rows, truncated:false, total_rows:rows.length},
    ]}/>;
  }
  const {rerender} = render(preview(['id','score'], [['z',' '], ['a',' 1e-6 '], ['b','2e-9'], ['c','-0.7'], ['d','-12.4']]));
  const order = () => screen.getAllByRole('row').slice(1).map(row => row.children[0].textContent);
  const sort = screen.getByRole('button', {name:'score'});
  fireEvent.click(sort);
  expect(order()).toEqual(['d','c','b','a','z']);
  fireEvent.click(sort);
  expect(order()).toEqual(['a','b','c','d','z']);
  fireEvent.change(screen.getByLabelText('Filter CSV'), {target:{value:'obsolete'}});
  rerender(preview(['id','count'], [['x','1'],['y','2']]));
  expect(screen.getByLabelText('Filter CSV')).toHaveValue('');
  expect(order()).toEqual(['x','y']);
});
