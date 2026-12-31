/**
 * Tests for telling math apart from code and ordinary text.
 *
 * Run:
 *   node --test tests/markdown-math.test.js
 */

import { after, before, describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { fileURLToPath } from 'node:url';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';

let server;
let render;
let preprocess;

before(async () => {
  // Load the real component through Vite, which handles its TSX and CSS imports.
  server = await createServer({
    root: fileURLToPath(new URL('..', import.meta.url)),
    configFile: false,
    logLevel: 'error',
    appType: 'custom',
    server: { middlewareMode: true, hmr: false, ws: false, watch: null },
    optimizeDeps: { noDiscovery: true },
    // Its ES modules use extensionless imports, which Node can't load itself.
    ssr: { noExternal: ['react-syntax-highlighter'] },
  });
  const { MarkdownRenderer } = await server.ssrLoadModule('/src/components/markdown/MarkdownRenderer.tsx');
  ({ preprocessMarkdown: preprocess } = await server.ssrLoadModule('/src/components/markdown/preprocessing.ts'));
  render = (content) => renderToStaticMarkup(createElement(MarkdownRenderer, { content }));
});

after(() => server?.close());

const decode = (html) =>
  html.replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&#x27;/g, "'").replace(/&quot;/g, '"').replace(/&amp;/g, '&');

/** The text of every <code> element, without the syntax highlighting. */
const codeIn = (content) =>
  [...render(content).matchAll(/<code[^>]*>([\s\S]*?)<\/code>/g)]
    .map(([, html]) => decode(html.replace(/<[^>]+>/g, '')).trim());

/** The LaTeX source of every formula, which KaTeX keeps in an annotation. */
const mathIn = (content) =>
  [...render(content).matchAll(/<annotation encoding="application\/x-tex">([\s\S]*?)<\/annotation>/g)]
    .map(([, tex]) => decode(tex).trim());

describe('code that looks like math', () => {
  for (const code of [
    String.raw`sed 's/\(foo\)/\1/' file`,
    'echo $$; kill -0 $$',
    String.raw`/\[(\d+)\]/`,
    String.raw`\begin{cases} x \end{cases}`,
  ]) {
    it(`keeps ${code}`, () => {
      assert.deepEqual(codeIn(`Run \`${code}\` now.`), [code]);
      assert.deepEqual(codeIn(`Run \`\`${code}\`\` now.`), [code]);
      assert.deepEqual(codeIn(`\`\`\`bash\n${code}\n\`\`\``), [code]);
      assert.deepEqual(codeIn(`1. Run\n   \`\`\`bash\n   ${code}\n   \`\`\``), [code]);
      assert.deepEqual(codeIn(`> ~~~\n> ${code}\n> ~~~`), [code]);
    });
  }

  it('keeps a fence inside a longer fence', () => {
    const code = '```\n\\(a\\)\n```';
    assert.deepEqual(codeIn(`\`\`\`\`\n${code}\n\`\`\`\`\n\n\\(b\\)`), [code]);
  });

  it('ends a block only at a fence indented up to three spaces', () => {
    const code = 'def f():\n    """\n    ```\n    """';
    const content = `\`\`\`\n${code}\n\`\`\`\n\nThen \\(x\\) costs $5 to $6.`;
    assert.deepEqual(codeIn(content), [code]);
    assert.deepEqual(mathIn(content), ['x']);
    assert.ok(render(content).includes('costs $5 to $6.'));
    assert.deepEqual(mathIn('```\ncode\n   ```\n\n\\(x\\)'), ['x']);
  });

  it('ends an unclosed block with its blockquote or list item', () => {
    for (const content of [
      '> ```\n> \\(a\\)\n\nAfter \\(x\\) costs $5 or $6',
      '- ```\n  \\(a\\)\n- next \\(x\\) costs $5 or $6',
      '- item\n\n  ```\n  \\(a\\)\n\nAfter \\(x\\) costs $5 or $6',
      '- > ```\n  > \\(a\\)\n\n  After \\(x\\) costs $5 or $6',
    ]) {
      assert.deepEqual(codeIn(content), ['\\(a\\)'], content);
      assert.deepEqual(mathIn(content), ['x'], content);
      assert.ok(render(content).includes('costs $5 or $6'), content);
    }
  });

  it('does not take a thematic break for a list', () => {
    for (const rule of ['- - -', '* * *']) {
      const content = `${rule}\n\n  ~~~\n\\(a\\)\n  ~~~\n\nThen \\(x\\)`;
      assert.deepEqual(codeIn(content), ['\\(a\\)'], rule);
      assert.deepEqual(mathIn(content), ['x'], rule);
    }
  });

  it('does not take a list marker that continues a paragraph for a list', () => {
    for (const text of ['Heading\n-', 'Heading\n- ', '> Heading\n> -\n', 'It was in\n1986. A good year.']) {
      const content = `${text}\n\n  ~~~\n\\(a\\)\n  ~~~\n\nThen \\(x\\)`;
      assert.deepEqual(codeIn(content), ['\\(a\\)'], text);
      assert.deepEqual(mathIn(content), ['x'], text);
    }
  });

  it('ends an empty list item at a blank line', () => {
    for (const text of ['-', '- ', '1.', '> -\n>', 'Text\n\n- One\n-']) {
      const content = `${text}\n\n  ~~~\n\\(a\\)\n  ~~~\n\nThen \\(x\\)`;
      assert.deepEqual(codeIn(content), ['\\(a\\)'], text);
      assert.deepEqual(mathIn(content), ['x'], text);
    }
    // Without the blank line, the block is in the item.
    assert.deepEqual(codeIn('-\n  ~~~\n  \\(a\\)\n\n  \\(b\\)\n  ~~~'), ['\\(a\\)\n\n\\(b\\)']);
  });

  it('keeps indented code', () => {
    for (const [content, code] of [
      ['    ~~~\n    \\(a\\)\n    ~~~', '~~~\n\\(a\\)\n~~~'],
      ['Text\n\n    \\(a\\)\n\n    x^2 = 4 or $5', '\\(a\\)\n\nx^2 = 4 or $5'],
      ['- One\n\n      echo $$; \\(a\\)', 'echo $$; \\(a\\)'],
      ['>     \\(a\\)', '\\(a\\)'],
      ['\t\\(a\\)', '\\(a\\)'],
    ]) {
      assert.deepEqual(codeIn(`${content}\n\nThen \\(x\\)`), [code], content);
      assert.deepEqual(mathIn(`${content}\n\nThen \\(x\\)`), ['x'], content);
    }
  });

  it('renders math in indented text that is not code', () => {
    assert.deepEqual(mathIn('Text\n    \\(x\\)'), ['x']);
    assert.deepEqual(mathIn('1. One\n\n    \\(x\\)\n    - Two\n\n      \\(y\\)'), ['x', 'y']);
    assert.deepEqual(mathIn('\\[\n    x\n\n    + y\n\\]'), ['x\n\n    + y']);
  });

  it('keeps indented code right after a block that is not a paragraph', () => {
    for (const block of ['$$\nx\n$$', '\\[\nx\n\\]', '| a | b |\n|---|---|\n| 1 | 2 |', '# Title', '<!-- note -->']) {
      assert.deepEqual(codeIn(`${block}\n    \\(a\\)\n\nThen \\(y\\)`), ['\\(a\\)'], block);
      assert.equal(mathIn(`${block}\n    \\(a\\)\n\nThen \\(y\\)`).at(-1), 'y', block);
    }
  });

  it('renders math in a footnote', () => {
    assert.deepEqual(mathIn('Text[^1]\n\n[^1]: Note\n\n    Then \\(x\\)'), ['x']);
  });

  it('keeps code after a $$ or \\[ that is never closed', () => {
    for (const text of ['$$ is the process id.', '\\[ is a bracket.']) {
      assert.deepEqual(codeIn(`${text}\n\n\`\`\`\necho \\(a\\)\n\`\`\``), ['echo \\(a\\)'], text);
    }
  });

  it('keeps text that looks like many placeholders', () => {
    const names = ['INDENTED_CODE', 'FENCED_CODE', 'INLINE_CODE', 'INLINE_MATH', 'CODE_BLOCK', 'CURRENCY'];
    for (const name of names) {
      const lines = Array.from({ length: 16 }, (_, i) => `    ${`__${name}_${i - 1}__`.repeat(2)}`);
      const content = `${lines.join('\n')}\n\nCosts __${name}_0__ and \\(x\\)\n`;
      assert.equal(preprocess(content), content.replace('\\(x\\)', '$x$'));
    }
    assert.equal(preprocess('__CURRENCY_0__ or $5'), '__CURRENCY_0__ or &#36;5\n');
  });

  it('restores code that looks like a placeholder', () => {
    assert.deepEqual(codeIn('`__INLINE_CODE_0__` and `__INLINE_CODE_1__`'), ['__INLINE_CODE_0__', '__INLINE_CODE_1__']);
  });

  it('keeps a block in a list item indented with tabs', () => {
    const content = '-\t```\n\t\\(a\\)\n\t```\n\nThen \\(x\\)';
    assert.deepEqual(codeIn(content), ['\\(a\\)']);
    assert.deepEqual(mathIn(content), ['x']);
  });

  it('keeps a block in a nested list, blank lines included', () => {
    const content = '1. One\n   - Two\n\n     ```\n     \\(a\\)\n\n     \\(b\\)\n     ```\n\n     Then \\(x\\)';
    assert.deepEqual(codeIn(content), ['\\(a\\)\n\n\\(b\\)']);
    assert.deepEqual(mathIn(content), ['x']);
  });

  it('still renders the math around it', () => {
    const content = 'Use `\\(x\\)` for \\(x\\).\n\n```tex\n\\[ y \\]\n```\n\n\\[ y \\]';
    assert.deepEqual(codeIn(content), ['\\(x\\)', '\\[ y \\]']);
    assert.deepEqual(mathIn(content), ['x', 'y']);
  });
});

describe('formulas', () => {
  it('keeps each formula when a reply mixes delimiters', () => {
    assert.deepEqual(mathIn(String.raw`\(a+b\) and $c+d$`), ['a+b', 'c+d']);
    assert.deepEqual(mathIn(String.raw`\(a+b\), $c+d$, \[ e+f \] and $$ g+h $$`), ['a+b', 'c+d', 'e+f', 'g+h']);
  });

  it('keeps LaTeX quotes inside math', () => {
    assert.deepEqual(
      mathIn("\\(\\text{``a''}\\) and \\(\\text{``b''}\\)"),
      ["\\text{``a''}", "\\text{``b''}"]
    );
  });

  it('keeps dollar amounts inside inline math', () => {
    for (const [content, expected] of [
      [String.raw`The formula $x + \$5$ ok`, String.raw`x + \$5`],
      [String.raw`The formula \(x + \$5\) ok`, String.raw`x + \$5`],
      [String.raw`$\text{cost} = \$5 - \$10$`, String.raw`\text{cost} = \$5 - \$10`],
      ['So $x = $5$ ok', String.raw`x = \$5`],
      [String.raw`So $2 \times \$5 = \$10$ ok`, String.raw`2 \times \$5 = \$10`],
      [String.raw`Use $\text{\$}5$ ok`, String.raw`\text{\$}5`],
      [String.raw`It costs $5 and $2 \times \$5 = \$10$ ok`, String.raw`2 \times \$5 = \$10`],
      [String.raw`It costs $5 ($\text{\$}5$) ok`, String.raw`\text{\$}5`],
      [String.raw`It costs $5: "$\text{\$}5$" ok`, String.raw`\text{\$}5`],
      [String.raw`It costs $5/$\text{\$}5$ ok`, String.raw`\text{\$}5`],
    ]) {
      assert.deepEqual(mathIn(content), [expected], content);
      assert.ok(!render(content).includes('katex-display'), content);
      assert.ok(!render(content).includes('CURRENCY'), content);
    }
  });

  it('leaves escaped and plain dollar amounts in text', () => {
    for (const [content, text] of [
      [String.raw`From $5 or \$6 and $7 on`, 'From $5 or $6 and $7 on'],
      [String.raw`Pay $5 (or \$6 = C$7) now`, 'Pay $5 (or $6 = C$7) now'],
      [String.raw`Only \$5 + \$6 here`, 'Only $5 + $6 here'],
    ]) {
      assert.ok(render(content).includes(`<p>${text}</p>`), render(content));
    }
    assert.deepEqual(mathIn(String.raw`$x$ costs \$5 and $y$ costs \$6`), ['x', 'y']);
    assert.deepEqual(mathIn(String.raw`$2x$, \$5 and $y$ or $2x$,\$5=$y$`), ['2x', 'y', '2x', 'y']);
    assert.deepEqual(mathIn(String.raw`Pay $5 + \$6 ($x$)`), ['x']);
    for (const content of ['Pay $5 or \\$6 for `item` ($x$)', 'Pay $5 or \\$6 for `item`$x$', 'Pay $5 or \\$6 for `item`$ ok']) {
      assert.deepEqual(codeIn(content), ['item'], content);
      assert.deepEqual(mathIn(content), content.includes('x') ? ['x'] : [], content);
    }
  });

  it('restores inline math inside a LaTeX environment', () => {
    const [tex] = mathIn(String.raw`\begin{cases} 1 & \text{if \(x\)} \end{cases}`);
    assert.equal(tex, String.raw`\begin{cases} 1 & \text{if $x$} \end{cases}`);
  });
});

describe('text without math delimiters', () => {
  for (const [content, expected] of [
    ['We have x^2 + y^2 = z^2 here.', ['x^2 + y^2 = z^2']],
    ['So a_1 = 3, a_2 = 6 and a_3 = 9.', ['a_1 = 3', 'a_2 = 6', 'a_3 = 9']],
    ['a_n = a_1 + (n - 1) * d, where d is the step.', ['a_n = a_1 + (n - 1) * d']],
    ['x^2 = 4 `code`', ['x^2 = 4']],
    ['a^2 = 9\nb^2 = 4', ['a^2 = 9', 'b^2 = 4']],
    ['a^2 = 9  \nb^2 = 4', ['a^2 = 9', 'b^2 = 4']],
    ['الحل x^2 = 4 حيث x موجب', ['x^2 = 4']],
    ['所以 x^2 = 9，对', ['x^2 = 9']],
    // Brackets
    ['Let v_1 = (1, 2, 3) be a vector', ['v_1 = (1, 2, 3)']],
    ['So x_1 = max(a, b) holds', ['x_1 = max(a, b)']],
    ['C_1 = {a, b}', ['C_1 = {a, b}']],
    ['P_1 = P(A and B) + 1', ['P_1 = P(A and B) + 1']],
    ['x^2 = 2 (a + b)', ['x^2 = 2 (a + b)']],
    ['x^2 = 9 (x is positive), so', ['x^2 = 9']],
    ['x^2 = 9 (see below, or ask', ['x^2 = 9']],
    ['(so x^2 = 4) and', ['x^2 = 4']],
    // The variable a, and subtraction
    ['d_1 = b - a.', ['d_1 = b - a']],
    ['d_1 = b - a and d_2 = c - a', ['d_1 = b - a', 'd_2 = c - a']],
    ['v^2 = u^2 + 2 a s', ['v^2 = u^2 + 2 a s']],
    ['x_1 = y - rate', ['x_1 = y - rate']],
    ['x_1 = y - rate where y is known', ['x_1 = y - rate']],
    ['x^2 = 4 a nice result', ['x^2 = 4']],
    ['x^2 = 4 - a nice result', ['x^2 = 4']],
    ['x^2 = 4 - so x is 2', ['x^2 = 4']],
    ['x^2 = 4 - this is it', ['x^2 = 4']],
    ['x^2 = 4 -- see', ['x^2 = 4']],
    // LaTeX commands
    [String.raw`F_g = 9.8 \, \text{N}`, [String.raw`F_g = 9.8 \, \text{N}`]],
    [String.raw`a_1 = b \; c`, [String.raw`a_1 = b \; c`]],
    [String.raw`x^2 = y^2 + \frac{1}{2}`, [String.raw`x^2 = y^2 + \frac{1}{2}`]],
    [String.raw`So x^2 = 3 + \sqrt{2} holds`, [String.raw`x^2 = 3 + \sqrt{2}`]],
    [String.raw`x_1 = \left\{ a, b \right\} here`, [String.raw`x_1 = \left\{ a, b \right\}`]],
    [String.raw`\frac{1}{2} + x^2 = 3`, [String.raw`\frac{1}{2} + x^2 = 3`]],
    [String.raw`x_1 = a \rightarrow b here`, [String.raw`x_1 = a \rightarrow b`]],
    [String.raw`x_1 = a \leftarrow b here`, [String.raw`x_1 = a \leftarrow b`]],
    // Named symbols, functions and units
    ['A_c = 2 pi r', ['A_c = 2 pi r']],
    ['y^2 = 1 - sec x', ['y^2 = 1 - sec x']],
    ['f_1 = 5 kHz here', ['f_1 = 5 kHz']],
    [String.raw`x^2 = 3 \cdot pi`, [String.raw`x^2 = 3 \cdot pi`]],
    // Punctuation
    ['P_n = n! / (n - k) here', ['P_n = n! / (n - k)']],
    ['x_1 = 1,000.5, right', ['x_1 = 1,000.5']],
  ]) {
    it(`renders only the equation in ${JSON.stringify(content)}`, () => {
      assert.deepEqual(mathIn(content), expected);
    });
  }

  for (const content of [
    'Set max_tokens = 100 and restart the server.',
    'MAX_RETRIES = 5 and user_id = 7',
    'During COVID-19 the IPv4 address on S3 in Q3, A4 paper',
    'CO2 and H2O',
  ]) {
    it(`leaves ${JSON.stringify(content)} as it is`, () => {
      assert.ok(render(content).includes(`<p>${content}</p>`), render(content));
    });
  }

  it('stays fast on long degenerate input', () => {
    for (const content of [
      `x^2 = ${' '.repeat(4000)}$`,
      `${'x^2 = '.repeat(3000)}$`,
      'x^2 = 4\n'.repeat(12000),
      `${'x^2 = 4\n'.repeat(12000)}\n    code`,
      `${'x^2 = 4\n'.repeat(12000)}\n\`\`\`\ncode\n\`\`\``,
      `${'$5 and \\(x\\), '.repeat(6000)}\n\n    code`,
      '$2 = \\$5 '.repeat(12000),
      '$5($'.repeat(12000),
      `$${'\\$'.repeat(12000)}`,
      `${'**a** b '.repeat(20000)}\n\n    code`,
      `${'- '.repeat(12000)}*`,
      `${'x^2 = 1 ('.repeat(3000)}$`,
      `${'x^2 + '.repeat(3000)}$`,
      `x^2 = ${'- '.repeat(5000)}$`,
      `x^2 = ${'a '.repeat(5000)}$`,
    ]) {
      const start = performance.now();
      preprocess(content);
      const elapsed = performance.now() - start;
      assert.ok(elapsed < 1000, `${JSON.stringify(content.slice(0, 20))} took ${Math.round(elapsed)} ms`);
    }
  });
});
