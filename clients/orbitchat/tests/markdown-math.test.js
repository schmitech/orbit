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
    ['الحل x^2 = 4 حيث x موجب', ['x^2 = 4']],
    ['所以 x^2 = 9，对', ['x^2 = 9']],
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
});
