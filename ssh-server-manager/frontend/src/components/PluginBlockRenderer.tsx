import {Fragment, useEffect, useMemo, useRef, useState, type ReactNode} from 'react';
import type {ViewBlock} from '../types';
import {Badge, Button, Icon, formatBytes} from '../ui';

type Props = {blocks: ViewBlock[]; variant?: 'card' | 'pane'};

type GroupedItem =
  | {kind: 'single'; block: ViewBlock}
  | {kind: 'result'; table: Extract<ViewBlock, {kind: 'table'}>; source: Extract<ViewBlock, {kind: 'code'}>}
  | {kind: 'markdown_pair'; markdown: Extract<ViewBlock, {kind: 'markdown'}>; source: Extract<ViewBlock, {kind: 'code'}>};

export default function PluginBlockRenderer({blocks, variant = 'card'}: Props) {
  const items = useMemo<GroupedItem[]>(() => {
    const out: GroupedItem[] = [];
    for (let i = 0; i < blocks.length; i++) {
      const current = blocks[i];
      const next = blocks[i + 1];
      if (current.kind === 'code' && (current.language === 'csv' || current.language === 'tsv')
          && next?.kind === 'table' && next.title === current.language.toUpperCase()) {
        out.push({kind: 'result', source: current, table: next});
        i++;
      } else if (current.kind === 'markdown' && next?.kind === 'code' && (next.language === 'markdown' || next.title === 'Markdown source')) {
        out.push({kind: 'markdown_pair', markdown: current, source: next});
        i++;
      } else {
        out.push({kind: 'single', block: current});
      }
    }
    return out;
  }, [blocks]);

  if (!items.length) return <p className="muted">No output blocks returned.</p>;
  return <div className={`plugin-blocks plugin-blocks-${variant}`}>
    {items.map((item, index) => item.kind === 'result'
      ? <TableBlockView key={`result-${index}-${JSON.stringify(item.table.columns)}`} block={item.table} source={item.source} variant={variant}/>
      : item.kind === 'markdown_pair'
      ? <MarkdownBlockView key={`md-pair-${index}`} block={item.markdown} source={item.source} variant={variant}/>
      : <BlockCard key={`${item.block.kind}-${index}`} block={item.block} variant={variant}/>)}
  </div>;
}

function BlockCard({block, variant}: {block: ViewBlock; variant: 'card' | 'pane'}) {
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
      return <TableBlockView block={block} variant={variant}/>;
    case 'code':
      return <CodeBlockView block={block} variant={variant}/>;
    case 'markdown':
      return <MarkdownBlockView block={block} variant={variant}/>;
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

function TableBlockView({block, variant, source}: {
  block: Extract<ViewBlock, {kind: 'table'}>;
  variant: 'card' | 'pane';
  source?: Extract<ViewBlock, {kind: 'code'}>;
}) {
  const [showSource, setShowSource] = useState(false);
  const switchFocus = useRef(false);
  const filterInput = useRef<HTMLInputElement>(null);
  const [filter, setFilter] = useState('');
  const [sortCol, setSortCol] = useState<number | null>(null);
  const [desc, setDesc] = useState(false);

  const visibleRows = useMemo(() => {
    const q = filter.trim().toLocaleLowerCase();
    const matched = q ? block.rows.filter(row => row.some(cell => cell.toLocaleLowerCase().includes(q))) : [...block.rows];
    if (sortCol !== null) {
      // Use one comparison per column. Mixed labels keep their natural order.
      const values = source ? block.rows.map(row => row[sortCol]?.trim()).filter(Boolean) : [];
      const integers = values.length > 0 && values.every(value => /^[+-]?\d+$/.test(value));
      const numeric = integers || (values.length > 0 && values.every(value =>
        /^[+-]?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?$/i.test(value) && Number.isFinite(Number(value))));
      matched.sort((a, b) => {
        const left = a[sortCol] || '';
        const right = b[sortCol] || '';
        // Keep missing values at the bottom in either direction.
        if (numeric && (!left.trim() || !right.trim())) return Number(!left.trim()) - Number(!right.trim());
        // IDs can exceed Number.MAX_SAFE_INTEGER. Only the sign of this difference matters.
        const order = integers ? Number(BigInt(left) - BigInt(right))
          : numeric ? Number(left) - Number(right)
          : left.localeCompare(right, undefined, {numeric: true, sensitivity: 'base'});
        return desc ? -order : order;
      });
    }
    return matched;
  }, [block.rows, filter, sortCol, desc, source]);

  const toggleSort = (index: number) => {
    if (sortCol === index) setDesc(previous => !previous);
    else {setSortCol(index); setDesc(false);}
  };

  const modeSwitch = source && <div className="segmented plugin-mode-switch" role="group" aria-label="Result view">
    {['Table', 'Source'].map((label, i) => {
      const pressed = showSource === (i === 1);
      return <button type="button" key={label} aria-pressed={pressed} ref={button => {
        if (button && pressed && switchFocus.current) {
          switchFocus.current = false;
          button.focus();
        }
      }} onClick={() => {
        if (pressed) return;
        switchFocus.current = true;
        setShowSource(!showSource);
      }}>{label}</button>;
    })}
  </div>;
  if (showSource && source) return <CodeBlockView block={source} variant={variant} modeSwitch={modeSwitch}/>;

  return <section className={`plugin-block plugin-block-table${variant === 'pane' ? ' plugin-block-fill' : ''}`}>
    <div className="plugin-block-head plugin-viewer-bar">
      {modeSwitch || (block.title ? <h4 className="plugin-block-title">{block.title}</h4> : <span/>)}
      {(source || block.rows.length > 3) && <label className="plugin-table-filter">
        <Icon name="search" size={12}/>
        <input ref={filterInput} aria-label={`Filter ${block.title || 'table'}`} placeholder="Filter rows"
          value={filter} onChange={event => setFilter(event.target.value)}
          onKeyDown={event => {
            if (event.key === 'Escape' && filter && !event.nativeEvent.isComposing) {
              event.stopPropagation();
              setFilter('');
            }
          }}/>
      </label>}
    </div>
    <div className={`table-wrap plugin-table-wrap${variant === 'pane' ? ' plugin-table-fill' : ''}`}>
      <table className="plugin-table" aria-label={block.title || undefined}>
        <thead><tr>{block.columns.map((col, idx) => <th key={`${col}-${idx}`} aria-sort={sortCol === idx ? (desc ? 'descending' : 'ascending') : 'none'}>
          <button type="button" onClick={() => toggleSort(idx)}>{col}{sortCol === idx ? (desc ? ' ↓' : ' ↑') : ''}</button>
        </th>)}</tr></thead>
        <tbody>{visibleRows.map((row, rIdx) => <tr key={rIdx}>{block.columns.map((_, cIdx) => <td key={cIdx} className="mono">{row[cIdx] ?? ''}</td>)}</tr>)}</tbody>
      </table>
    </div>
    <div className="plugin-table-foot" role="status">
      <span>{source && block.truncated ? 'Sample · ' : ''}Showing {visibleRows.length} of {block.total_rows ?? block.rows.length} rows{block.truncated && !source ? ' (truncated)' : ''}{source && ' · First row as header'}</span>
      {filter && <Button variant="ghost" onClick={() => {setFilter(''); filterInput.current?.focus();}}>Clear filter</Button>}
    </div>
  </section>;
}

function MarkdownBlockView({block, source, variant}: {
  block: Extract<ViewBlock, {kind: 'markdown'}>;
  source?: Extract<ViewBlock, {kind: 'code'}>;
  variant: 'card' | 'pane';
}) {
  const [mode, setMode] = useState<'rendered' | 'source'>('rendered');
  const [copied, setCopied] = useState(false);
  const scrollerRef = useRef<HTMLDivElement>(null);
  const rawText = source?.text ?? block.text;
  const lineCount = useMemo(() => rawText ? rawText.split(/\r?\n/).length : 0, [rawText]);

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(rawText);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1500);
    } catch { /* clipboard unavailable */ }
  };

  if (mode === 'source') {
    const codeBlock: Extract<ViewBlock, {kind: 'code'}> = source || {
      kind: 'code',
      title: block.title || 'Markdown source',
      language: 'markdown',
      text: block.text,
      line_start: 1,
      truncated: false,
    };
    return <CodeBlockView
      block={codeBlock}
      variant={variant}
      modeSwitch={<div className="segmented plugin-mode-switch" role="group" aria-label="Markdown view mode">
        <button type="button" aria-pressed={false} onClick={() => setMode('rendered')}>Rendered</button>
        <button type="button" aria-pressed={true} onClick={() => setMode('source')}>Source</button>
      </div>}
    />;
  }

  return <section className={`plugin-block plugin-block-markdown${variant === 'pane' ? ' plugin-block-fill' : ''}`}>
    <div className="plugin-block-head plugin-viewer-bar">
      <div className="plugin-code-meta">
        {block.title && variant !== 'pane' && <h4 className="plugin-block-title">{block.title}</h4>}
        <div className="segmented plugin-mode-switch" role="group" aria-label="Markdown view mode">
          <button type="button" aria-pressed={true} onClick={() => setMode('rendered')}>Rendered</button>
          <button type="button" aria-pressed={false} onClick={() => setMode('source')}>Source</button>
        </div>
        <span className="muted plugin-line-count">{lineCount} lines</span>
        {source?.truncated && <Badge tone="warning">truncated</Badge>}
      </div>
      <div className="plugin-viewer-actions">
        {lineCount > 40 && <>
          <Button variant="ghost" className="plugin-tool-btn" aria-label="Scroll to top" title="Scroll to top" onClick={() => scrollerRef.current?.scrollTo({top: 0})}>Top</Button>
          <Button variant="ghost" className="plugin-tool-btn" aria-label="Scroll to bottom" title="Scroll to bottom" onClick={() => {const el = scrollerRef.current; if (el) el.scrollTo({top: el.scrollHeight});}}>Bottom</Button>
        </>}
        <Button variant="ghost" className="plugin-tool-btn" aria-label={`Copy ${block.title || 'markdown'}`} onClick={() => void copy()}><Icon name="copy" size={13}/>{copied ? 'Copied' : 'Copy'}</Button>
      </div>
    </div>
    <div ref={scrollerRef} className={`plugin-markdown-scroll${variant === 'pane' ? ' plugin-scroll-fill' : ''}`}>
      <SafeMarkdown text={block.text}/>
    </div>
  </section>;
}

function CodeBlockView({block, variant, modeSwitch}: {
  block: Extract<ViewBlock, {kind: 'code'}>;
  variant: 'card' | 'pane';
  modeSwitch?: ReactNode;
}) {
  const [copied, setCopied] = useState(false);
  const [wrap, setWrap] = useState(false);
  const [showLines, setShowLines] = useState(true);
  const [findQuery, setFindQuery] = useState('');
  const [matchCursor, setMatchCursor] = useState(0);
  const scrollerRef = useRef<HTMLDivElement>(null);

  const lines = useMemo(() => block.text.replace(/\r\n/g, '\n').split('\n'), [block.text]);
  const lineStart = block.line_start ?? 1;

  const matchedLines = useMemo(() => {
    const q = findQuery.trim().toLocaleLowerCase();
    if (!q) return [] as number[];
    const hits: number[] = [];
    for (let i = 0; i < lines.length; i++) {
      if (lines[i].toLocaleLowerCase().includes(q)) hits.push(i);
    }
    return hits;
  }, [lines, findQuery]);

  const activeMatchIndex = matchedLines.length ? ((matchCursor % matchedLines.length) + matchedLines.length) % matchedLines.length : -1;
  const activeLineIndex = activeMatchIndex >= 0 ? matchedLines[activeMatchIndex] : -1;

  useEffect(() => {setMatchCursor(0);}, [findQuery, block.text]);

  useEffect(() => {
    if (activeLineIndex < 0 || !scrollerRef.current) return;
    const row = scrollerRef.current.querySelector<HTMLElement>(`[data-line-idx="${activeLineIndex}"]`);
    if (row && typeof row.scrollIntoView === 'function') row.scrollIntoView({block: 'center'});
  }, [activeLineIndex, matchCursor]);

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(block.text);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1500);
    } catch { /* clipboard unavailable */ }
  };

  const stepMatch = (delta: number) => {
    if (!matchedLines.length) return;
    setMatchCursor(prev => (prev + delta + matchedLines.length) % matchedLines.length);
  };

  const trimmedQuery = findQuery.trim();
  const isLong = lines.length > 40;

  return <section className={`plugin-block plugin-block-code${variant === 'pane' ? ' plugin-block-fill' : ''}`}>
    <div className="plugin-block-head plugin-viewer-bar">
      <div className="plugin-code-meta">
        {modeSwitch}
        {block.title && !modeSwitch && variant !== 'pane' && <h4 className="plugin-block-title">{block.title}</h4>}
        {block.language && <Badge>{block.language}</Badge>}
        <span className="muted plugin-line-count">{lines.length} lines</span>
        {block.truncated && <Badge tone="warning">truncated</Badge>}
      </div>
      <div className="plugin-viewer-actions">
        {(variant === 'pane' || lines.length > 15) && <div className="plugin-find-box">
          <Icon name="search" size={12}/>
          <input
            aria-label={`Find in ${block.title || 'preview'}`}
            placeholder="Find…"
            value={findQuery}
            onChange={event => setFindQuery(event.target.value)}
            onKeyDown={event => {
              if (event.key === 'Enter') {event.preventDefault(); stepMatch(event.shiftKey ? -1 : 1);}
              else if (event.key === 'Escape' && findQuery && !event.nativeEvent.isComposing) {event.stopPropagation(); setFindQuery('');}
            }}
          />
          {trimmedQuery && <span className="plugin-find-count" role="status">
            {matchedLines.length ? `${activeMatchIndex + 1}/${matchedLines.length}` : '0'}
          </span>}
          {matchedLines.length > 1 && <>
            <button type="button" className="plugin-find-step" aria-label="Previous match" onClick={() => stepMatch(-1)}>‹</button>
            <button type="button" className="plugin-find-step" aria-label="Next match" onClick={() => stepMatch(1)}>›</button>
          </>}
        </div>}
        <Button variant="ghost" className={`plugin-tool-btn${wrap ? ' pressed' : ''}`} aria-pressed={wrap} onClick={() => setWrap(v => !v)}>Wrap</Button>
        <Button variant="ghost" className={`plugin-tool-btn${showLines ? ' pressed' : ''}`} aria-pressed={showLines} onClick={() => setShowLines(v => !v)}>Lines</Button>
        {isLong && <>
          <Button variant="ghost" className="plugin-tool-btn" aria-label="Scroll to top" onClick={() => scrollerRef.current?.scrollTo({top: 0})}>Top</Button>
          <Button variant="ghost" className="plugin-tool-btn" aria-label="Scroll to bottom" onClick={() => {const el = scrollerRef.current; if (el) el.scrollTo({top: el.scrollHeight});}}>Bottom</Button>
        </>}
        <Button variant="ghost" className="plugin-tool-btn" aria-label={`Copy ${block.title || 'code'}`} onClick={() => void copy()}><Icon name="copy" size={13}/>{copied ? 'Copied' : 'Copy'}</Button>
      </div>
    </div>
    <div ref={scrollerRef} className={`plugin-code-scroll${variant === 'pane' ? ' plugin-scroll-fill' : ''}${wrap ? ' wrap' : ''}`}>
      <pre className="plugin-code-pre"><code>
        {lines.map((line, idx) => {
          const isActive = idx === activeLineIndex;
          const hasMatch = trimmedQuery.length > 0 && line.toLocaleLowerCase().includes(trimmedQuery.toLocaleLowerCase());
          return <span key={idx} data-line-idx={idx} className={`plugin-code-row${isActive ? ' active-match' : hasMatch ? ' has-match' : ''}`}>
            {showLines && <span className="plugin-line-num" aria-hidden="true">{lineStart + idx}</span>}
            <span className="plugin-line-text">{hasMatch ? highlightMatches(line, trimmedQuery, isActive) : (line || ' ')}</span>
          </span>;
        })}
      </code></pre>
    </div>
  </section>;
}

function highlightMatches(line: string, query: string, activeRow: boolean): ReactNode {
  const lower = line.toLocaleLowerCase();
  const needle = query.toLocaleLowerCase();
  if (!needle) return line;
  const parts: ReactNode[] = [];
  let cursor = 0;
  let pos = lower.indexOf(needle, cursor);
  let key = 0;
  while (pos !== -1) {
    if (pos > cursor) parts.push(<Fragment key={key++}>{line.slice(cursor, pos)}</Fragment>);
    parts.push(<mark key={key++} className={`plugin-match${activeRow && key === 1 ? ' current' : ''}`}>{line.slice(pos, pos + query.length)}</mark>);
    cursor = pos + query.length;
    pos = lower.indexOf(needle, cursor);
  }
  if (cursor < line.length) parts.push(<Fragment key={key++}>{line.slice(cursor)}</Fragment>);
  return parts;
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

  // Detect YAML frontmatter (`---\n...\n---`) at the top of the document so structured
  // metadata never collapses into an unreadable paragraph wall.
  if (lines[0]?.trim() === '---') {
    let closeIdx = -1;
    for (let j = 1; j < lines.length; j++) {
      if (lines[j].trim() === '---' || lines[j].trim() === '...') {closeIdx = j; break;}
    }
    if (closeIdx > 1) {
      const fmLines = lines.slice(1, closeIdx);
      nodes.push(<details key={key++} className="plugin-frontmatter" open={fmLines.length <= 16}>
        <summary>Frontmatter · {fmLines.length} lines</summary>
        <pre className="plugin-frontmatter-code"><code>{fmLines.join('\n')}</code></pre>
      </details>);
      i = closeIdx + 1;
    }
  }

  const isBlockStart = (line: string) => (
    !line.trim()
    || /^#{1,6}\s+/.test(line)
    || /^(```|~~~)/.test(line.trim())
    || /^\s*[-*+]\s+/.test(line)
    || /^\s*\d+\.\s+/.test(line)
    || /^\s*>\s?/.test(line)
    || /^\s*([-*_])\1{2,}\s*$/.test(line)
  );

  while (i < lines.length) {
    const line = lines[i];
    if (!line.trim()) {i++; continue;}

    // Fenced code block (``` or ~~~)
    const fence = /^(```|~~~)\s*([\w.+-]*)/.exec(line.trim());
    if (fence) {
      const marker = fence[1];
      const lang = fence[2];
      const codeLines: string[] = [];
      i++;
      while (i < lines.length && !lines[i].trim().startsWith(marker)) {codeLines.push(lines[i]); i++;}
      i++;
      nodes.push(<div key={key++} className="plugin-md-code">
        {lang && <span className="plugin-md-code-lang">{lang}</span>}
        <pre className="terminal-output"><code>{codeLines.join('\n')}</code></pre>
      </div>);
      continue;
    }

    // Horizontal rule
    if (/^\s*([-*_])\1{2,}\s*$/.test(line)) {
      nodes.push(<hr key={key++} className="plugin-md-hr"/>);
      i++;
      continue;
    }

    // Heading h1..h6
    const heading = /^(#{1,6})\s+(.*)$/.exec(line);
    if (heading) {
      const level = heading[1].length;
      const content = inlineMarkdown(heading[2]);
      nodes.push(
        level === 1 ? <h2 key={key++} className="md-h1">{content}</h2>
          : level === 2 ? <h3 key={key++} className="md-h2">{content}</h3>
          : level === 3 ? <h4 key={key++} className="md-h3">{content}</h4>
          : <h5 key={key++} className="md-h4">{content}</h5>
      );
      i++;
      continue;
    }

    // Blockquote
    if (/^\s*>\s?/.test(line)) {
      const quoted: string[] = [];
      while (i < lines.length && /^\s*>\s?/.test(lines[i])) {
        quoted.push(lines[i].replace(/^\s*>\s?/, ''));
        i++;
      }
      nodes.push(<blockquote key={key++} className="plugin-md-quote">
        {quoted.map((qLine, idx) => <p key={idx}>{inlineMarkdown(qLine)}</p>)}
      </blockquote>);
      continue;
    }

    // Unordered list
    if (/^\s*[-*+]\s+/.test(line)) {
      const items: string[] = [];
      while (i < lines.length && /^\s*[-*+]\s+/.test(lines[i])) {
        items.push(lines[i].replace(/^\s*[-*+]\s+/, ''));
        i++;
      }
      nodes.push(<ul key={key++}>{items.map((item, idx) => <li key={idx}>{inlineMarkdown(item)}</li>)}</ul>);
      continue;
    }

    // Ordered list
    if (/^\s*\d+\.\s+/.test(line)) {
      const items: string[] = [];
      while (i < lines.length && /^\s*\d+\.\s+/.test(lines[i])) {
        items.push(lines[i].replace(/^\s*\d+\.\s+/, ''));
        i++;
      }
      nodes.push(<ol key={key++}>{items.map((item, idx) => <li key={idx}>{inlineMarkdown(item)}</li>)}</ol>);
      continue;
    }

    // GFM table
    if (line.includes('|') && i + 1 < lines.length && /^\s*\|?[\s:-]+\|[\s|:-]*$/.test(lines[i + 1])) {
      const parseRow = (raw: string) => raw.trim().replace(/^\|/, '').replace(/\|$/, '').split('|').map(cell => cell.trim());
      const header = parseRow(line);
      i += 2;
      const rows: string[][] = [];
      while (i < lines.length && lines[i].includes('|') && lines[i].trim()) {rows.push(parseRow(lines[i])); i++;}
      nodes.push(<div key={key++} className="table-wrap plugin-table-wrap"><table className="plugin-table"><thead><tr>{header.map((h, idx) => <th key={idx}>{h}</th>)}</tr></thead><tbody>{rows.map((r, rIdx) => <tr key={rIdx}>{header.map((_, cIdx) => <td key={cIdx}>{inlineMarkdown(r[cIdx] || '')}</td>)}</tr>)}</tbody></table></div>);
      continue;
    }

    // Paragraph (preserve explicit line breaks for YAML-like key: value lines or trailing double spaces)
    const para: string[] = [];
    while (i < lines.length && !isBlockStart(lines[i])) {
      if (lines[i].includes('|') && i + 1 < lines.length && /^\s*\|?[\s:-]+\|[\s|:-]*$/.test(lines[i + 1])) break;
      para.push(lines[i]);
      i++;
    }
    const preserveBreaks = para.length > 1 && para.every(l => /^\s*[\w.-]+\s*:/.test(l));
    if (preserveBreaks) {
      nodes.push(<pre key={key++} className="plugin-frontmatter-code"><code>{para.join('\n')}</code></pre>);
    } else {
      nodes.push(<p key={key++}>
        {para.map((pLine, idx) => <Fragment key={idx}>
          {idx > 0 && (para[idx - 1].endsWith('  ') ? <br/> : ' ')}
          {inlineMarkdown(pLine.trimEnd())}
        </Fragment>)}
      </p>);
    }
  }
  return <div className="plugin-markdown">{nodes}</div>;
}

function inlineMarkdown(text: string): ReactNode {
  const parts = text.split(/(`[^`]+`|\*\*[^*]+\*\*|\[[^\]]+\]\([^)]+\))/g);
  return parts.map((part, idx) => {
    if (part.startsWith('`') && part.endsWith('`') && part.length > 2) return <code key={idx}>{part.slice(1, -1)}</code>;
    if (part.startsWith('**') && part.endsWith('**') && part.length > 4) return <strong key={idx}>{part.slice(2, -2)}</strong>;
    if (part.startsWith('[') && part.endsWith(')')) {
      const match = /^\[([^\]]+)\]\(([^)]+)\)$/.exec(part);
      if (match) {
        const [, label, href] = match;
        if (/^https?:\/\//i.test(href)) {
          return <a key={idx} href={href} target="_blank" rel="noopener noreferrer">{label}</a>;
        }
        return <span key={idx} className="md-link-text">{label}</span>;
      }
    }
    return <Fragment key={idx}>{part}</Fragment>;
  });
}
