/**
 * Tests for bold and italics next to Chinese, Japanese and Korean text.
 *
 * Run:
 *   node --test tests/markdown-cjk.test.js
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
  render = (content, props) => renderToStaticMarkup(createElement(MarkdownRenderer, { content, ...props }));
});

after(() => server?.close());

describe('emphasis next to CJK text', () => {
  for (const [content, expected] of [
    ['**注意：**请看', '<strong>注意：</strong>请看'],
    ['这是**“重点”**内容', '这是<strong>“重点”</strong>内容'],
    ['これは**「重要」**です', 'これは<strong>「重要」</strong>です'],
    ['**중요(필수)**는', '<strong>중요(필수)</strong>는'],
    ['这是*“重点”*内容', '这是<em>“重点”</em>内容'],
  ]) {
    it(`renders ${content}`, () => {
      assert.ok(render(content).includes(expected), render(content));
      assert.ok(render(content, { disableMath: true }).includes(expected), 'with math disabled');
    });
  }

  it('leaves other text as it was', () => {
    assert.match(render('长 * 宽 * 高'), /长 \* 宽 \* 高/);
    assert.match(render('2 ** 3 ** 4'), /2 \*\* 3 \*\* 4/);
    assert.match(render('**Note:** read *this*'), /<strong>Note:<\/strong> read <em>this<\/em>/);
    assert.match(render('**Note:**text'), /\*\*Note:\*\*text/);
    assert.match(render('~~旧~~ 新'), /<del>旧<\/del> 新/);
  });
});
