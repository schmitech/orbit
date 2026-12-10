/**
 * Tests for the markdown table sorting helpers.
 *
 * Run:
 *   node --test tests/table-sort.test.js
 */

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import ts from 'typescript';

// Transpile rather than import the .ts file directly: native TypeScript
// imports need Node 22.18+, and OrbitChat supports Node 18+.
const source = readFileSync(new URL('../src/components/markdown/tableSort.ts', import.meta.url), 'utf8');
const { outputText } = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2020 },
});
const { parseSortValue, sortedRowOrder, nextSortState, hastText, hastContains } = await import(
  `data:text/javascript;base64,${Buffer.from(outputText).toString('base64')}`
);

const column = (values) => values.map((v) => [v]);
const sortCol = (values, direction) =>
  sortedRowOrder(column(values), { column: 0, direction }).map((i) => values[i]);

describe('parseSortValue', () => {
  it('parses currency, thousands separators, percentages and signs', () => {
    assert.deepEqual(parseSortValue('$1,200'), { kind: 'number', value: 1200 });
    assert.deepEqual(parseSortValue('12.5%'), { kind: 'number', value: 12.5 });
    assert.deepEqual(parseSortValue('-$3.50'), { kind: 'number', value: -3.5 });
    assert.deepEqual(parseSortValue('€ 40'), { kind: 'number', value: 40 });
  });

  it('treats placeholders as empty', () => {
    for (const v of ['', '  ', '-', '—', 'N/A', 'none']) {
      assert.deepEqual(parseSortValue(v), { kind: 'empty' }, v);
    }
  });

  it('only accepts commas as valid thousands groups', () => {
    assert.deepEqual(parseSortValue('1,234,567.5'), { kind: 'number', value: 1234567.5 });
    assert.equal(parseSortValue('1,25').kind, 'text');
    assert.equal(parseSortValue('1,2,3').kind, 'text');
    assert.equal(parseSortValue('12,34').kind, 'text');
    assert.equal(parseSortValue('1234,567').kind, 'text');
  });

  it('leaves non-numeric text as text', () => {
    assert.equal(parseSortValue('Toronto').kind, 'text');
    assert.equal(parseSortValue('2024-01-05').kind, 'text');
  });
});

describe('sortedRowOrder', () => {
  it('sorts numbers numerically, not lexically', () => {
    assert.deepEqual(sortCol(['$1,200', '$95', '$10,000'], 'asc'), ['$95', '$1,200', '$10,000']);
    assert.deepEqual(sortCol(['$1,200', '$95', '$10,000'], 'desc'), ['$10,000', '$1,200', '$95']);
  });

  it('sorts text case-insensitively with natural numbers', () => {
    assert.deepEqual(sortCol(['item 10', 'Item 2', 'apple'], 'asc'), ['apple', 'Item 2', 'item 10']);
  });

  it('keeps empty cells last in both directions', () => {
    assert.deepEqual(sortCol(['N/A', '3', '', '1'], 'asc'), ['1', '3', 'N/A', '']);
    assert.deepEqual(sortCol(['N/A', '3', '', '1'], 'desc'), ['3', '1', 'N/A', '']);
  });

  it('is stable for ties', () => {
    const rows = [['a', 'first'], ['a', 'second'], ['b', 'third']];
    assert.deepEqual(sortedRowOrder(rows, { column: 0, direction: 'desc' }), [2, 0, 1]);
  });

  it('sorts by the requested column', () => {
    const rows = [['x', '2'], ['y', '1'], ['z', '3']];
    assert.deepEqual(sortedRowOrder(rows, { column: 1, direction: 'asc' }), [1, 0, 2]);
  });
});

describe('nextSortState', () => {
  it('cycles ascending → descending → unsorted', () => {
    const asc = nextSortState(null, 2);
    assert.deepEqual(asc, { column: 2, direction: 'asc' });
    const desc = nextSortState(asc, 2);
    assert.deepEqual(desc, { column: 2, direction: 'desc' });
    assert.equal(nextSortState(desc, 2), null);
  });

  it('starts ascending when switching columns', () => {
    assert.deepEqual(nextSortState({ column: 0, direction: 'desc' }, 1), { column: 1, direction: 'asc' });
  });
});

describe('hastContains', () => {
  it('finds nested elements by tag name', () => {
    const header = {
      type: 'element',
      tagName: 'th',
      children: [{ type: 'element', tagName: 'strong', children: [{ type: 'element', tagName: 'a', children: [] }] }],
    };
    assert.equal(hastContains(header, 'a'), true);
    assert.equal(hastContains(header, 'code'), false);
  });
});

describe('hastText', () => {
  it('concatenates nested text nodes', () => {
    const node = {
      type: 'element',
      tagName: 'td',
      children: [
        { type: 'text', value: 'Hello ' },
        { type: 'element', tagName: 'a', children: [{ type: 'text', value: 'world' }] },
      ],
    };
    assert.equal(hastText(node), 'Hello world');
  });
});
