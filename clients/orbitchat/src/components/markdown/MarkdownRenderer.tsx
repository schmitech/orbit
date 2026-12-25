import React from 'react';
import ReactMarkdown, { type Components } from 'react-markdown';
import remarkMath from 'remark-math';
import rehypeKatex from 'rehype-katex';
import remarkGfm from 'remark-gfm';
import remarkCjkFriendly from 'remark-cjk-friendly';
import type { PluggableList } from 'unified';
import 'katex/dist/katex.min.css';
// Load mhchem for chemistry support (ESM build so it patches the same KaTeX instance)
import 'katex/contrib/mhchem';

import { preprocessMarkdown, splitPendingStreamBlock } from './preprocessing';
import { CodeBlock } from './CodeBlock';
import { BLOCK_LEVEL_TAGS, type MarkdownRendererProps } from './types';
import { StreamingDots } from '../StreamingDots';
import {
  MIN_SORTABLE_ROWS,
  hastContains,
  hastElements,
  hastText,
  nextSortState,
  sortedRowOrder,
  type HastLike,
  type TableSortState,
} from './tableSort';

/**
 * Passed through context rather than closed over in the memoized `components`
 * map: adding `isStreaming` to that memo's deps would change every component's
 * identity when a stream finishes, remounting all rich blocks.
 */
const StreamingContext = React.createContext(false);

interface TableSortContextValue {
  headerCells: HastLike[];
  sort: TableSortState | null;
  onSort: (column: number) => void;
}

/** Provided by a SortableTable only when it is sortable. */
const TableSortContext = React.createContext<TableSortContextValue | null>(null);

type SortableTableProps = React.TableHTMLAttributes<HTMLTableElement> & { node?: HastLike };

const SortableTable: React.FC<SortableTableProps> = ({ node, children, ...props }) => {
  const isStreaming = React.useContext(StreamingContext);
  const [sort, setSort] = React.useState<TableSortState | null>(null);

  const headerCells = hastElements(hastElements(node, 'thead')[0], 'tr')
    .flatMap(row => hastElements(row, 'th'));
  const rowTexts = hastElements(hastElements(node, 'tbody')[0], 'tr')
    .map(row => row.children?.filter(cell => cell.type === 'element').map(hastText) ?? []);

  const sortable = !isStreaming && headerCells.length > 0 && rowTexts.length >= MIN_SORTABLE_ROWS;
  const activeSort = sortable ? sort : null;

  // Reorder the already-rendered <tr> elements so cell content (math, links,
  // code) and column alignment are kept exactly as react-markdown rendered them.
  // Every sort state, unsorted included, goes through the same Children.map /
  // toArray path so element keys never change: a key change would remount the
  // header and drop keyboard focus from the sort button.
  const renderedChildren = React.Children.map(children, child => {
    if (!React.isValidElement<{ children?: React.ReactNode }>(child) || child.type !== 'tbody') return child;
    const rows = React.Children.toArray(child.props.children).filter(React.isValidElement);
    const order = activeSort && rows.length === rowTexts.length
      ? sortedRowOrder(rowTexts, activeSort)
      : rows.map((_, index) => index);
    return React.cloneElement(child, undefined, order.map(index => rows[index]));
  });

  const contextValue: TableSortContextValue | null = sortable
    ? { headerCells, sort, onSort: column => setSort(current => nextSortState(current, column)) }
    : null;

  return (
    <div style={{ overflowX: 'auto', WebkitOverflowScrolling: 'touch' }}>
      <TableSortContext.Provider value={contextValue}>
        <table {...props}>{renderedChildren}</table>
      </TableSortContext.Provider>
    </div>
  );
};

type SortableHeaderCellProps = React.ThHTMLAttributes<HTMLTableCellElement> & { node?: HastLike };

const SortableHeaderCell: React.FC<SortableHeaderCellProps> = ({ node, children, ...props }) => {
  const table = React.useContext(TableSortContext);
  const column = table && node ? table.headerCells.indexOf(node) : -1;
  if (!table || column < 0) return <th {...props}>{children}</th>;

  const direction = table.sort?.column === column ? table.sort.direction : null;
  const ariaSort = direction === 'asc' ? 'ascending' : direction === 'desc' ? 'descending' : 'none';
  const icon = (
    <span
      className={`markdown-table__sort-icon${direction ? ' markdown-table__sort-icon--active' : ''}`}
      aria-hidden="true"
    >
      {direction === 'asc' ? '▲' : direction === 'desc' ? '▼' : '↕'}
    </span>
  );

  // A link can't live inside a button (nested interactive content, and its
  // click would bubble into a sort), so such headers get the sort control as a
  // separate icon button beside the content instead of wrapping it.
  if (node && hastContains(node, 'a')) {
    return (
      <th {...props} aria-sort={ariaSort}>
        <span className="markdown-table__sort-group">
          <span>{children}</span>
          <button
            type="button"
            className="markdown-table__sort"
            aria-label={`Sort by ${hastText(node).trim()}`}
            onClick={() => table.onSort(column)}
          >
            {icon}
          </button>
        </span>
      </th>
    );
  }

  return (
    <th {...props} aria-sort={ariaSort}>
      <button type="button" className="markdown-table__sort" onClick={() => table.onSort(column)}>
        <span>{children}</span>
        {icon}
      </button>
    </th>
  );
};

/**
 * Custom link component for ReactMarkdown that opens links in new tabs
 */
interface MarkdownLinkProps extends React.AnchorHTMLAttributes<HTMLAnchorElement> {
  // Set only when this link is the sole content of its paragraph (e.g. a
  // citation on its own line) - the full-width card treatment only makes
  // sense there, never for a URL embedded mid-sentence.
  standalone?: boolean;
  // Passed by react-markdown to custom components; must not reach the DOM.
  node?: unknown;
}

export const MarkdownLink: React.FC<MarkdownLinkProps> = ({
  // eslint-disable-next-line @typescript-eslint/no-unused-vars -- pulled out only to keep it off the <a>
  node,
  children,
  href = '',
  className = '',
  standalone = false,
  ...props
}) => {
  const childText = React.Children.toArray(children)
    .map((child) => (typeof child === 'string' ? child : ''))
    .join('')
    .trim();

  const isHttpLink = /^https?:\/\//i.test(href);
  const isBareUrl = Boolean(isHttpLink && childText && normalizeUrlText(childText) === normalizeUrlText(href));

  const parsed = isHttpLink ? parseUrl(href) : null;
  const showCardStyle = Boolean(standalone && isBareUrl && parsed);
  const classes = ['markdown-link', showCardStyle ? 'markdown-link--card' : 'markdown-link--inline', className]
    .filter(Boolean)
    .join(' ');

  return (
    <a
      {...props}
      href={href}
      target="_blank"
      rel="noopener noreferrer"
      className={classes}
    >
      <span className="markdown-link__content">
        {showCardStyle && parsed ? (
          <>
            <span className="markdown-link__hostname">{parsed.hostname}</span>
            {parsed.path && parsed.path !== '/' && (
              <span className="markdown-link__path">{parsed.path}</span>
            )}
          </>
        ) : (
          children
        )}
      </span>
      {isHttpLink && (
        <span className="markdown-link__icon" aria-hidden="true">
          <svg
            width="14"
            height="14"
            viewBox="0 0 24 24"
            fill="none"
            xmlns="http://www.w3.org/2000/svg"
          >
            <path
              d="M8 16L16 8M16 8H9M16 8V15"
              stroke="currentColor"
              strokeWidth="1.6"
              strokeLinecap="round"
              strokeLinejoin="round"
            />
          </svg>
        </span>
      )}
    </a>
  );
};

function normalizeUrlText(value: string): string {
  return value.trim().replace(/\/$/, '');
}

function parseUrl(raw: string) {
  try {
    const url = new URL(raw);
    const hostname = url.hostname.replace(/^www\./i, '');
    const path = `${url.pathname}${url.search}${url.hash}` || '/';
    return { hostname, path };
  } catch {
    return null;
  }
}

/**
 * Enhanced Markdown renderer with robust currency and math handling
 */
export const MarkdownRenderer: React.FC<MarkdownRendererProps> = ({
  content,
  className = '',
  isStreaming = false,
  disableMath = false,
  enableGraphs = true,
  enableMermaid = true,
  enableSVG = true,
  enableCharts = true,
  enableMusic = true,
  enableSyntaxHighlighting = true,
  syntaxTheme = 'dark',
}) => {
  // Memoized so `components.pre`/`components.code` keep a stable identity across
  // streaming re-renders. react-markdown treats a changed component reference as a
  // different component type and fully unmounts/remounts whatever it rendered -
  // which was destroying and rebuilding rich blocks (music, charts, ...) on every
  // streamed token, discarding their internal state and causing visible shake.
  // Declared before any early return to keep hook call order stable.
  const components: Partial<Components> = React.useMemo(() => ({
    pre: ({ node, children, ...props }) => {
      // A fenced block with a language tag (```js, ```mermaid, ...) gets a
      // `language-xxx` class on its `code` child; the `code` renderer below
      // (CodeBlock) then treats it as block-level and supplies its own
      // complete presentation - a bordered `.code-block` with its own
      // internal `<pre>`, or a Mermaid/Chart/SVG/Music container. Wrapping
      // that in react-markdown's default `<pre>` here would nest two
      // independently scrollable `<pre>` boxes around the same content (and,
      // for music, hide the player inside a clipped box), so skip it.
      //
      // An unlabelled fenced block or an indented code block has no
      // `language-` class, so CodeBlock renders it as plain inline `<code>`
      // (no wrapper of its own) - that one still needs this `<pre>` to
      // preserve its line breaks and indentation.
      const hasLanguageTag = node?.children.some(child =>
        child.type === 'element' &&
        child.tagName === 'code' &&
        Array.isArray(child.properties?.className) &&
        child.properties.className.some(name => typeof name === 'string' && name.startsWith('language-'))
      );

      return hasLanguageTag ? <>{children}</> : <pre {...props}>{children}</pre>;
    },
    table: SortableTable,
    th: SortableHeaderCell,
    a: MarkdownLink,
    code: (props) => {
      const { className, children, ...rest } = props;
      
      // Properly detect inline code:
      // In react-markdown v10, the most reliable way is:
      // 1. If inline prop is explicitly set, use that
      // 2. If there's a language- class, it's a block code (fenced code blocks have language)
      // 3. If no language class, it's inline code (single backticks like `word`)
      const hasLanguageClass = className && /language-/.test(className);
      const isInlineCode = 
        ('inline' in props && typeof props.inline === 'boolean' && props.inline) ||
        !hasLanguageClass;
      
      // Block-level code: fenced code blocks have language class
      const isBlockLevel = hasLanguageClass;
      
      return (
        <CodeBlock
          inline={isInlineCode}
          className={className}
          enableGraphs={enableGraphs}
          enableMermaid={enableMermaid}
          enableSVG={enableSVG}
          enableCharts={enableCharts}
          enableMusic={enableMusic}
          enableSyntaxHighlighting={enableSyntaxHighlighting}
          syntaxTheme={syntaxTheme}
          data-block-code={isBlockLevel ? 'true' : undefined}
          {...rest}
        >
          {children}
        </CodeBlock>
      );
    },
    p: ({ node, ...props }) => {
      const meaningfulChildren = React.Children.toArray(props.children).filter((child) => {
        return !(typeof child === 'string' && child.trim() === '');
      });

      const reactHasBlock = meaningfulChildren.some((child) => {
        if (!React.isValidElement(child)) return false;
        const childProps = child.props as Record<string, unknown> | undefined;
        if (childProps?.['data-block-code'] === 'true') return true;

        if (typeof child.type === 'string') {
          return BLOCK_LEVEL_TAGS.has(child.type);
        }

        return false;
      });

      const mdastHasBlock = node?.children?.some((child: { type: string; tagName?: string; properties?: { className?: string[] } }) => {
        if (child.type === 'code') return true; // fenced code blocks

        if (child.type === 'element') {
          if (child.tagName && BLOCK_LEVEL_TAGS.has(child.tagName)) return true;

          if (child.tagName === 'code') {
            const className = child.properties?.className;
            if (Array.isArray(className)) {
              return className.some((name) => typeof name === 'string' && name.startsWith('language-'));
            }
            return true;
          }
        }

        return false;
      });

      if (reactHasBlock || mdastHasBlock) {
        return <>{props.children}</>;
      }

      // A paragraph whose only content is a single link (e.g. a citation on
      // its own line) is the one case where the full-width card treatment
      // reads well; mark it so MarkdownLink knows it's safe to expand.
      const isSingleStandaloneLink =
        meaningfulChildren.length === 1 &&
        React.isValidElement(meaningfulChildren[0]) &&
        meaningfulChildren[0].type === MarkdownLink;

      if (isSingleStandaloneLink) {
        const linkChild = meaningfulChildren[0] as React.ReactElement<{ standalone?: boolean }>;
        return <p {...props}>{React.cloneElement(linkChild, { standalone: true })}</p>;
      }

      return <p {...props} />;
    },
  }), [enableGraphs, enableMermaid, enableSVG, enableCharts, enableMusic, enableSyntaxHighlighting, syntaxTheme]);

  const { stable, pending } = isStreaming
    ? splitPendingStreamBlock(content)
    : { stable: content, pending: '' };

  const processedContent = preprocessMarkdown(stable);
  if (!processedContent && !pending) return null;

  // remarkCjkFriendly: standard Markdown leaves `**注意：**请看` unrendered, because
  // no space follows the closing marker.
  const remarkPlugins: PluggableList = disableMath
    ? [remarkGfm, remarkCjkFriendly]
    : [remarkGfm, remarkCjkFriendly, [remarkMath, { singleDollarTextMath: true }]];

  const rehypePlugins: PluggableList = [];
  if (!disableMath) {
    rehypePlugins.push([rehypeKatex, {
      throwOnError: false,
      errorColor: '#cc0000',
      strict: false,
      trust: true,
      macros: {
        "\\RR": "\\mathbb{R}",
        "\\NN": "\\mathbb{N}",
        "\\ZZ": "\\mathbb{Z}",
        "\\QQ": "\\mathbb{Q}",
        "\\CC": "\\mathbb{C}",
        "\\dx": "\\,dx",
        "\\dy": "\\,dy",
        "\\dt": "\\,dt",
        "\\dz": "\\,dz",
      }
    }]);
  }

  return (
    <div className={`markdown-content ${className}`}>
      {processedContent && (
        <StreamingContext.Provider value={isStreaming}>
          <ReactMarkdown
            remarkPlugins={remarkPlugins}
            rehypePlugins={rehypePlugins}
            components={components}
          >
            {processedContent}
          </ReactMarkdown>
        </StreamingContext.Provider>
      )}
      {pending && (
        <StreamingDots size="sm" />
      )}
    </div>
  );
};

