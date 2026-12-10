/**
 * Pure helpers for sorting rendered markdown tables. Kept free of React and
 * imports so they can be unit-tested directly under Node.
 */

export type SortDirection = 'asc' | 'desc';

export interface TableSortState {
  column: number;
  direction: SortDirection;
}

/** Tables with fewer body rows than this aren't worth a sort control. */
export const MIN_SORTABLE_ROWS = 3;

/** Minimal structural view of a hast node - enough to pull text out of it. */
export interface HastLike {
  type: string;
  tagName?: string;
  value?: string;
  children?: HastLike[];
}

export function hastText(node: HastLike): string {
  if (node.type === 'text') return node.value ?? '';
  return (node.children ?? []).map(hastText).join('');
}

export function hastContains(node: HastLike, tagName: string): boolean {
  return (node.children ?? []).some(
    child => (child.type === 'element' && child.tagName === tagName) || hastContains(child, tagName),
  );
}

export function hastElements(node: HastLike | undefined, tagName: string): HastLike[] {
  return (node?.children ?? []).filter(child => child.type === 'element' && child.tagName === tagName);
}

const EMPTY_VALUES = new Set(['', '-', '—', '–', 'n/a', 'na', 'none', 'null', '?']);

// Optional sign, optional currency symbol, digits (commas only as valid
// thousands groups, so "1,25" and "1,2,3" stay text), optional decimal part,
// optional trailing percent.
const NUMBER_PATTERN = /^([+-]?)[$€£¥]?\s*([+-]?)((?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|\.\d+)\s*%?$/;

type SortValue =
  | { kind: 'empty' }
  | { kind: 'number'; value: number }
  | { kind: 'text'; value: string };

export function parseSortValue(raw: string): SortValue {
  const text = raw.trim();
  if (EMPTY_VALUES.has(text.toLowerCase())) return { kind: 'empty' };

  const match = NUMBER_PATTERN.exec(text);
  if (match) {
    const negative = match[1] === '-' || match[2] === '-';
    const value = Number(match[3].replace(/,/g, ''));
    if (Number.isFinite(value)) return { kind: 'number', value: negative ? -value : value };
  }

  return { kind: 'text', value: text };
}

const collator = new Intl.Collator(undefined, { numeric: true, sensitivity: 'base' });

/**
 * Returns the order in which `rows` (each an array of cell texts) should be
 * displayed when sorted by `state`. Empty cells always sink to the bottom,
 * whatever the direction; in ascending order numbers come before text. The sort is stable, so
 * ties keep their original order.
 */
export function sortedRowOrder(rows: string[][], state: TableSortState): number[] {
  const values = rows.map(cells => parseSortValue(cells[state.column] ?? ''));
  const sign = state.direction === 'asc' ? 1 : -1;

  return rows
    .map((_, index) => index)
    .sort((a, b) => {
      const va = values[a];
      const vb = values[b];
      if (va.kind === 'empty' || vb.kind === 'empty') {
        return (va.kind === 'empty' ? 1 : 0) - (vb.kind === 'empty' ? 1 : 0);
      }
      if (va.kind === 'number' && vb.kind === 'number') return sign * (va.value - vb.value);
      if (va.kind === 'number') return -sign;
      if (vb.kind === 'number') return sign;
      return sign * collator.compare(va.value, vb.value);
    });
}

/** Click cycle for a header: unsorted → ascending → descending → unsorted. */
export function nextSortState(current: TableSortState | null, column: number): TableSortState | null {
  if (!current || current.column !== column) return { column, direction: 'asc' };
  if (current.direction === 'asc') return { column, direction: 'desc' };
  return null;
}
