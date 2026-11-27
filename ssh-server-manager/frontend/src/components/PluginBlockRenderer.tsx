import {Fragment, useEffect, useMemo, useState, type ReactNode} from 'react';
import type {ViewBlock} from '../types';
import {Badge, Button, Icon, formatBytes} from '../ui';

export default function PluginBlockRenderer({blocks}: {blocks: ViewBlock[]}) {
  if (!blocks.length) return <p className="muted">No output blocks returned.</p>;
  return <div className="plugin-blocks">{blocks.map((block, index) => <BlockCard key={`${block.kind}-${index}`} block={block}/>)}</div>;
}

function BlockCard({block}: {block: ViewBlock}) {
  switch (block.kind) {
    case 'metrics':
      return <section className="plugin-block plugin-block-metrics">
        {block.title && <h4 className="plugin-block-title">{block.title}</h4>}
        <div className="plugin-metrics-grid">
          {block.items.map((item, idx) => <div className={`plugin-metric tone-${item.tone || 'neutral'}`} key={`${item.label}-${idx}`}>
            <span className="plugin-metric-label">{item.label}</span>
            <strong className="plugin-metric-value">{item.value}{item.unit ? <small> {item.unit}</small> : null}</strong>
          </div>)}
        </div>
      </section>;
    case 'key_value':
      return <section className="plugin-block plugin-block-kv">
        {block.title && <h4 className="plugin-block-title">{block.title}</h4>}
        <dl className="metadata plugin-kv">
          {block.items.map((item, idx) => <Fragment key={`${item.key}-${idx}`}>
            <dt>{item.key}</dt>
            <dd className={item.mono ? 'mono' : ''}>{item.value}</dd>
          </Fragment>)}
        </dl>
      </section>;
    case 'table':
      return <TableBlockView block={block}/>;
    case 'code':
      return <CodeBlockView block={block}/>;
    case 'markdown':
      return <section className="plugin-block plugin-block-markdown">
        {block.title && <h4 className="plugin-block-title">{block.title}</h4>}
        <SafeMarkdown text={block.text}/>
      </section>;
    case 'media':
      return <MediaBlockView block={block}/>;
    case 'tunnel_hint':
      return <TunnelHintView block={block}/>;
    case 'notice':
      return <div role="status" className={`notice ${block.tone === 'warn' ? 'warning' : block.tone === 'danger' ? 'danger' : block.tone === 'ok' ? 'success' : ''}`}>
        {block.title && <strong>{block.title}: </strong>}{block.message}
      </div>;
  }
}

function TableBlockView({block}: {block: Extract<ViewBlock, {kind: 'table'}>}) {
  const [filter, setFilter] = useState('');
  const [sortCol, setSortCol] = useState<number | null>(null);
  const [desc, setDesc] = useState(false);

  const visibleRows = useMemo(() => {
    const q = filter.trim().toLocaleLowerCase();
    const matched = q ? block.rows.filter(row => row.some(cell => cell.toLocaleLowerCase().includes(q))) : [...block.rows];
    if (sortCol !== null) {
      matched.sort((a, b) => (a[sortCol] || '').localeCompare(b[sortCol] || '', undefined, {numeric: true, sensitivity: 'base'}) * (desc ? -1 : 1));
    }
    return matched;
  }, [block.rows, filter, sortCol, desc]);

  const toggleSort = (index: number) => {
    if (sortCol === index) setDesc(previous => !previous);
    else {setSortCol(index); setDesc(false);}
  };

  return <section className="plugin-block plugin-block-table">
    <div className="plugin-block-head">
      {block.title ? <h4 className="plugin-block-title">{block.title}</h4> : <span/>}
      {block.rows.length > 3 && <label className="plugin-table-filter">
        <Icon name="search" size={12}/>
        <input aria-label={`Filter ${block.title || 'table'}`} placeholder="Filter rows" value={filter} onChange={event => setFilter(event.target.value)}/>
      </label>}
    </div>
    <div className="table-wrap plugin-table-wrap">
      <table className="plugin-table">
        <thead><tr>{block.columns.map((col, idx) => <th key={`${col}-${idx}`} aria-sort={sortCol === idx ? (desc ? 'descending' : 'ascending') : 'none'}>
          <button type="button" onClick={() => toggleSort(idx)}>{col}{sortCol === idx ? (desc ? ' ↓' : ' ↑') : ''}</button>
        </th>)}</tr></thead>
        <tbody>{visibleRows.map((row, rIdx) => <tr key={rIdx}>{block.columns.map((_, cIdx) => <td key={cIdx} className="mono">{row[cIdx] ?? ''}</td>)}</tr>)}</tbody>
      </table>
    </div>
    <div className="plugin-table-foot">
      <span>Showing {visibleRows.length} of {block.total_rows ?? block.rows.length} rows{block.truncated ? ' (truncated)' : ''}</span>
    </div>
  </section>;
}

function CodeBlockView({block}: {block: Extract<ViewBlock, {kind: 'code'}>}) {
  const [copied, setCopied] = useState(false);
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(block.text);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1500);
    } catch { /* clipboard unavailable */ }
  };
  return <section className="plugin-block plugin-block-code">
    <div className="plugin-block-head">
      <div className="plugin-code-meta">
        {block.title && <h4 className="plugin-block-title">{block.title}</h4>}
        {block.language && <Badge>{block.language}</Badge>}
        {block.truncated && <Badge tone="warning">truncated</Badge>}
      </div>
      <Button variant="ghost" aria-label={`Copy ${block.title || 'code'}`} onClick={() => void copy()}><Icon name="copy" size={13}/>{copied ? 'Copied' : 'Copy'}</Button>
    </div>
    <pre className="terminal-output plugin-code"><code>{block.text}</code></pre>
  </section>;
}

function MediaBlockView({block}: {block: Extract<ViewBlock, {kind: 'media'}>}) {
  const [url, setUrl] = useState<string | null>(null);
  useEffect(() => {
    if (!block.bytes_base64) {setUrl(null); return;}
    try {
      const binary = atob(block.bytes_base64);
      const bytes = new Uint8Array(binary.length);
      for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
      const blob = new Blob([bytes], {type: block.media_type});
      if (typeof URL.createObjectURL === 'function') {
        const objectUrl = URL.createObjectURL(blob);
        setUrl(objectUrl);
        return () => URL.revokeObjectURL(objectUrl);
      }
      setUrl(`data:${block.media_type};base64,${block.bytes_base64}`);
    } catch {
      setUrl(null);
    }
    return undefined;
  }, [block.bytes_base64, block.media_type]);

  return <section className="plugin-block plugin-block-media">
    {block.title && <h4 className="plugin-block-title">{block.title}</h4>}
    {url ? <figure className="plugin-media-frame">
      <img src={url} alt={block.filename || block.title || 'Preview image'}/>
      <figcaption className="muted">
        {block.filename || 'Image'} · {block.media_type}
        {block.width && block.height ? ` · ${block.width} × ${block.height} px` : ''}
        {block.size_bytes != null ? ` · ${formatBytes(block.size_bytes)}` : ''}
      </figcaption>
    </figure> : <p className="muted">Media preview payload unavailable.</p>}
  </section>;
}

function TunnelHintView({block}: {block: Extract<ViewBlock, {kind: 'tunnel_hint'}>}) {
  const [copied, setCopied] = useState(false);
  const copy = async () => {
    if (!block.command) return;
    try {
      await navigator.clipboard.writeText(block.command);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1500);
    } catch { /* clipboard unavailable */ }
  };
  return <section className="plugin-block plugin-block-tunnel">
    <div className="plugin-block-head">
      <div>
        <strong>{block.tunnel_name || block.title || 'Tunnel'}</strong>
        {block.forward && <span className="mono muted"> · {block.forward}</span>}
      </div>
      <Badge tone={block.running ? 'ok' : ''}>{block.running ? 'Running' : 'Stopped'}</Badge>
    </div>
    {block.note && <p className="muted">{block.note}</p>}
    {block.command && <div className="terminal-bar"><code>$ {block.command}</code><Button variant="ghost" aria-label="Copy tunnel command" onClick={() => void copy()}><Icon name="copy" size={14}/>{copied ? 'Copied' : ''}</Button></div>}
  </section>;
}

/** Restricted pure-React Markdown renderer (no raw HTML injection). */
function SafeMarkdown({text}: {text: string}) {
  const nodes: ReactNode[] = [];
  const lines = text.replace(/\r\n/g, '\n').split('\n');
  let i = 0;
  let key = 0;

  while (i < lines.length) {
    const line = lines[i];
    if (!line.trim()) {i++; continue;}
    if (line.startsWith('```')) {
      const codeLines: string[] = [];
      i++;
      while (i < lines.length && !lines[i].startsWith('```')) {codeLines.push(lines[i]); i++;}
      i++;
      nodes.push(<pre key={key++} className="terminal-output plugin-code"><code>{codeLines.join('\n')}</code></pre>);
      continue;
    }
    const heading = /^(#{1,4})\s+(.*)$/.exec(line);
    if (heading) {
      const level = heading[1].length;
      const content = inlineMarkdown(heading[2]);
      nodes.push(level === 1 ? <h3 key={key++}>{content}</h3> : level === 2 ? <h4 key={key++}>{content}</h4> : <h5 key={key++}>{content}</h5>);
      i++;
      continue;
    }
    if (/^\s*[-*+]\s+/.test(line)) {
      const items: string[] = [];
      while (i < lines.length && /^\s*[-*+]\s+/.test(lines[i])) {
        items.push(lines[i].replace(/^\s*[-*+]\s+/, ''));
        i++;
      }
      nodes.push(<ul key={key++}>{items.map((item, idx) => <li key={idx}>{inlineMarkdown(item)}</li>)}</ul>);
      continue;
    }
    if (line.includes('|') && i + 1 < lines.length && /^\s*\|?[\s:-]+\|[\s|:-]*$/.test(lines[i + 1])) {
      const parseRow = (raw: string) => raw.trim().replace(/^\|/, '').replace(/\|$/, '').split('|').map(cell => cell.trim());
      const header = parseRow(line);
      i += 2;
      const rows: string[][] = [];
      while (i < lines.length && lines[i].includes('|') && lines[i].trim()) {rows.push(parseRow(lines[i])); i++;}
      nodes.push(<div key={key++} className="table-wrap plugin-table-wrap"><table className="plugin-table"><thead><tr>{header.map((h, idx) => <th key={idx}>{h}</th>)}</tr></thead><tbody>{rows.map((r, rIdx) => <tr key={rIdx}>{header.map((_, cIdx) => <td key={cIdx}>{inlineMarkdown(r[cIdx] || '')}</td>)}</tr>)}</tbody></table></div>);
      continue;
    }
    const para: string[] = [];
    while (i < lines.length && lines[i].trim() && !lines[i].startsWith('#') && !lines[i].startsWith('```') && !/^\s*[-*+]\s+/.test(lines[i])) {
      para.push(lines[i]);
      i++;
    }
    nodes.push(<p key={key++}>{inlineMarkdown(para.join(' '))}</p>);
  }
  return <div className="plugin-markdown">{nodes}</div>;
}

function inlineMarkdown(text: string): ReactNode {
  const parts = text.split(/(`[^`]+`|\*\*[^*]+\*\*)/g);
  return parts.map((part, idx) => {
    if (part.startsWith('`') && part.endsWith('`') && part.length > 2) return <code key={idx}>{part.slice(1, -1)}</code>;
    if (part.startsWith('**') && part.endsWith('**') && part.length > 4) return <strong key={idx}>{part.slice(2, -2)}</strong>;
    return <Fragment key={idx}>{part}</Fragment>;
  });
}
