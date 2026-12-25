/**
 * Tests for the ORBIT Chat Express proxy server (bin/orbitchat.js)
 *
 * Uses Node's built-in test runner — no extra dependencies required.
 *
 * Run:
 *   node --test tests/proxy-server.test.js
 *   npm test
 */

import { describe, it, before, after } from 'node:test';
import assert from 'node:assert/strict';
import http from 'node:http';
import crypto from 'node:crypto';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

// Set ORBIT_ADAPTER_KEYS before importing the server module so loadAdaptersConfig picks them up
const TEST_ADAPTER_KEYS = {
  'Test Agent': 'test-key-1',
  'Second Agent': 'test-key-2',
  'Backend Agent': 'secret-key-abc',
  'Environment Only Agent': 'secret-key-not-in-yaml',
};

process.env.ORBIT_ADAPTER_KEYS = JSON.stringify(TEST_ADAPTER_KEYS);

const { createServer } = await import('../bin/orbitchat.js');

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

function fetch(url, options = {}) {
  return new Promise((resolve, reject) => {
    const parsed = new URL(url);
    const reqOptions = {
      hostname: parsed.hostname,
      port: parsed.port,
      path: parsed.pathname + parsed.search,
      method: options.method || 'GET',
      headers: options.headers || {},
    };

    const req = http.request(reqOptions, (res) => {
      let body = '';
      res.on('data', (chunk) => (body += chunk));
      res.on('end', () => resolve({ status: res.statusCode, headers: res.headers, body }));
    });

    req.on('error', reject);

    if (options.body) {
      req.write(typeof options.body === 'string' ? options.body : JSON.stringify(options.body));
    }
    req.end();
  });
}

function jsonBody(res) {
  return JSON.parse(res.body);
}

// ---------------------------------------------------------------------------
// Test suites
// ---------------------------------------------------------------------------

describe('Express proxy – trust proxy setting', () => {
  it('applies configured trust proxy to the Express app', () => {
    const app = createServer(null, { adapters: [] }, { trustProxy: 1 });
    assert.equal(app.get('trust proxy'), 1);
  });

  it('keeps default trust proxy when not configured', () => {
    const app = createServer(null, { adapters: [] }, {});
    assert.equal(app.get('trust proxy'), false);
  });
});

// ---------------------------------------------------------------------------
// API-only server tests
// ---------------------------------------------------------------------------

describe('Express proxy – api-only mode', () => {
  let server;
  const PORT = 19876;
  const BASE = `http://localhost:${PORT}`;

  before(async () => {
    const config = {
       
      adapters: [
        {
          id: 'Test Agent',
          name: 'Test Agent',
          apiUrl: 'http://localhost:19999',
          description: 'First test agent',
          notes: 'Some **markdown** notes',
        },
        {
          id: 'Second Agent',
          name: 'Second Agent',
          apiUrl: 'http://localhost:19999',
          description: 'Second test agent',
        },
        {
          id: 'Unkeyed Agent',
          name: 'Unkeyed Agent',
          apiUrl: 'http://localhost:19999',
          description: 'Configured without an environment key',
        },
      ]
    };
    const serverConfig = { apiOnly: true, port: PORT, host: 'localhost' };
    const app = createServer(null, config, serverConfig);

    await new Promise((resolve) => {
      server = app.listen(PORT, 'localhost', resolve);
    });
  });

  after(async () => {
    if (server) {
      await new Promise((resolve) => server.close(resolve));
    }
  });

  // -- GET /api/adapters ---------------------------------------------------

  describe('GET /api/adapters', () => {
    it('returns adapter names and descriptions', async () => {
      const res = await fetch(`${BASE}/api/adapters`);
      assert.equal(res.status, 200);

      const data = jsonBody(res);
      assert.ok(Array.isArray(data.adapters));
      assert.equal(data.adapters.length, 3);

      const names = data.adapters.map((a) => a.name);
      assert.ok(names.includes('Test Agent'));
      assert.ok(names.includes('Second Agent'));
      assert.ok(names.includes('Unkeyed Agent'));
      assert.ok(!names.includes('Environment Only Agent'));
    });

    it('includes description and notes but not apiKey or apiUrl', async () => {
      const res = await fetch(`${BASE}/api/adapters`);
      const data = jsonBody(res);

      const first = data.adapters.find((a) => a.name === 'Test Agent');
      assert.equal(first.description, 'First test agent');
      assert.equal(first.notes, 'Some **markdown** notes');
      assert.equal(first.apiKey, undefined);
      assert.equal(first.apiUrl, undefined);
    });
  });

  // -- CORS ----------------------------------------------------------------

  describe('CORS (default wildcard)', () => {
    it('sets Access-Control-Allow-Origin: * on responses', async () => {
      const res = await fetch(`${BASE}/api/adapters`);
      assert.equal(res.headers['access-control-allow-origin'], '*');
    });

    it('responds 204 to OPTIONS preflight', async () => {
      const res = await fetch(`${BASE}/api/adapters`, {
        method: 'OPTIONS',
        headers: {
          Origin: 'http://example.com',
          'Access-Control-Request-Method': 'POST',
          'Access-Control-Request-Headers': 'X-Adapter-Name',
        },
      });
      assert.equal(res.status, 204);
      assert.equal(res.headers['access-control-allow-origin'], '*');
      assert.ok(res.headers['access-control-allow-headers'].toLowerCase().includes('x-adapter-name'));
    });
  });

  // -- Missing adapter header ----------------------------------------------

  describe('Proxy routing', () => {
    it('returns 400 when X-Adapter-Name header is missing', async () => {
      const res = await fetch(`${BASE}/api/v1/chat`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ message: 'hello' }),
      });
      assert.equal(res.status, 400);
      const data = jsonBody(res);
      assert.ok(data.error.toLowerCase().includes('x-adapter-name'));
    });

    it('returns 404 for unknown adapter name', async () => {
      const res = await fetch(`${BASE}/api/v1/chat`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'X-Adapter-Name': 'nonexistent',
        },
        body: JSON.stringify({ message: 'hello' }),
      });
      assert.equal(res.status, 404);
      const data = jsonBody(res);
      assert.ok(data.error.includes('nonexistent'));
    });

    it('returns 503 without forwarding when an adapter has no API key', async () => {
      const res = await fetch(`${BASE}/api/v1/chat`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'X-Adapter-Name': 'Unkeyed Agent',
        },
        body: JSON.stringify({ message: 'hello' }),
      });
      assert.equal(res.status, 503);
      const data = jsonBody(res);
      assert.ok(data.error.includes('not configured with an API key'));
    });
  });
});

// ---------------------------------------------------------------------------
// Custom CORS origin
// ---------------------------------------------------------------------------

describe('Express proxy – custom CORS origin', () => {
  let server;
  const PORT = 19877;
  const BASE = `http://localhost:${PORT}`;
  const ALLOWED_ORIGIN = 'http://my-custom-app.test';

  before(async () => {
    const config = {};
    const serverConfig = { apiOnly: true, port: PORT, host: 'localhost', corsOrigin: ALLOWED_ORIGIN };
    const app = createServer(null, config, serverConfig);

    await new Promise((resolve) => {
      server = app.listen(PORT, 'localhost', resolve);
    });
  });

  after(async () => {
    if (server) {
      await new Promise((resolve) => server.close(resolve));
    }
  });

  it('sets Access-Control-Allow-Origin to the configured origin', async () => {
    const res = await fetch(`${BASE}/api/adapters`);
    assert.equal(res.headers['access-control-allow-origin'], ALLOWED_ORIGIN);
  });
});

// ---------------------------------------------------------------------------
// Proxy forwarding — spin up a mock backend to verify headers
// ---------------------------------------------------------------------------

describe('Express proxy – header forwarding to backend', () => {
  let proxyServer;
  let backendServer;
  let lastBackendRequest;
  const BACKEND_PORT = 19878;
  const PROXY_PORT = 19879;
  const PROXY_BASE = `http://localhost:${PROXY_PORT}`;

  before(async () => {
    // Mock backend that records the request it receives
    backendServer = http.createServer((req, res) => {
      let body = '';
      req.on('data', (chunk) => (body += chunk));
      req.on('end', () => {
        lastBackendRequest = {
          method: req.method,
          url: req.url,
          headers: { ...req.headers },
          body,
        };
        res.writeHead(200, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify({ ok: true }));
      });
    });

    await new Promise((resolve) => {
      backendServer.listen(BACKEND_PORT, 'localhost', resolve);
    });

    const config = {
       
      adapters: [
        {
          id: 'Backend Agent',
          name: 'Backend Agent',
          apiUrl: `http://localhost:${BACKEND_PORT}`,
          description: 'Points at mock backend',
        },
      ]
    };
    const serverConfig = { apiOnly: true, port: PROXY_PORT, host: 'localhost' };
    const app = createServer(null, config, serverConfig);

    await new Promise((resolve) => {
      proxyServer = app.listen(PROXY_PORT, 'localhost', resolve);
    });
  });

  after(async () => {
    if (proxyServer) await new Promise((r) => proxyServer.close(r));
    if (backendServer) await new Promise((r) => backendServer.close(r));
  });

  it('injects X-API-Key and forwards session headers to backend', async () => {
    await fetch(`${PROXY_BASE}/api/v1/chat`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'X-Adapter-Name': 'Backend Agent',
        'X-Session-ID': 'sess-123',
      },
      body: JSON.stringify({ message: 'hello' }),
    });

    assert.ok(lastBackendRequest, 'Backend should have received a request');
    assert.equal(lastBackendRequest.headers['x-api-key'], 'secret-key-abc');
    assert.equal(lastBackendRequest.headers['x-session-id'], 'sess-123');
  });

  it('forwards the effort field to the backend', async () => {
    const body = { messages: [{ role: 'user', content: 'hi' }], model: 'claude', effort: 'high' };
    await fetch(`${PROXY_BASE}/api/v1/chat`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Adapter-Name': 'Backend Agent' },
      body: JSON.stringify(body),
    });

    assert.deepEqual(JSON.parse(lastBackendRequest.body), body);
  });

  it('forwards X-User-ID even when Authorization is present', async () => {
    await fetch(`${PROXY_BASE}/api/v1/chat`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'X-Adapter-Name': 'Backend Agent',
        'X-User-ID': 'auth0|user-123',
        'Authorization': 'Bearer oauth-token',
      },
      body: JSON.stringify({ message: 'hello' }),
    });

    assert.ok(lastBackendRequest, 'Backend should have received a request');
    assert.equal(lastBackendRequest.headers['authorization'], 'Bearer oauth-token');
    assert.equal(lastBackendRequest.headers['x-user-id'], 'auth0|user-123');
    assert.equal(lastBackendRequest.headers['x-api-key'], 'secret-key-abc');
  });

  it('preserves Content-Type on forwarded requests', async () => {
    await fetch(`${PROXY_BASE}/api/v1/chat`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'X-Adapter-Name': 'Backend Agent',
      },
      body: JSON.stringify({ message: 'test' }),
    });

    assert.equal(lastBackendRequest.headers['content-type'], 'application/json');
  });

  it('rewrites /files paths to /api/files for the backend', async () => {
    await fetch(`${PROXY_BASE}/api/files/upload`, {
      method: 'POST',
      headers: {
        'X-Adapter-Name': 'Backend Agent',
        'Content-Type': 'application/octet-stream',
      },
      body: 'fake-file-content',
    });

    // The pathRewrite in orbitchat.js prepends /api to /files paths
    assert.ok(
      lastBackendRequest.url.startsWith('/api/files'),
      `Expected backend URL to start with /api/files, got: ${lastBackendRequest.url}`
    );
  });
});

// ---------------------------------------------------------------------------
// Content Security Policy (GHSA-frqm-vc9c-cxvp defense in depth)
// ---------------------------------------------------------------------------

describe('Express proxy – Content Security Policy', () => {
  let distPath;
  const servers = [];

  async function start(config, serverConfig = {}) {
    const app = createServer(distPath, { adapters: [], ...config }, serverConfig);
    const server = await new Promise((resolve) => {
      const s = app.listen(0, 'localhost', () => resolve(s));
    });
    servers.push(server);
    return `http://localhost:${server.address().port}`;
  }

  function directive(policy, name) {
    const entry = policy.split(';').map((d) => d.trim()).find((d) => d.startsWith(`${name} `));
    return entry ? entry.split(' ').slice(1) : [];
  }

  before(() => {
    distPath = fs.mkdtempSync(path.join(os.tmpdir(), 'orbitchat-csp-'));
    fs.writeFileSync(
      path.join(distPath, 'index.html'),
      '<!doctype html><html><head><title>t</title></head><body>' +
        '<script id="orbit-chat-config" type="application/json">{}</script></body></html>'
    );
  });

  after(async () => {
    await Promise.all(servers.map((s) => new Promise((resolve) => s.close(resolve))));
    fs.rmSync(distPath, { recursive: true, force: true });
  });

  it('sends an enforcing CSP whose hash allows exactly the injected config script', async () => {
    const base = await start({ application: { name: 'CSP Test' } });
    const res = await fetch(`${base}/`);
    const policy = res.headers['content-security-policy'];
    assert.ok(policy, 'expected Content-Security-Policy header');
    assert.equal(res.headers['content-security-policy-report-only'], undefined);

    const inline = res.body.match(/<script>([\s\S]*?)<\/script>/)[1];
    const hash = `'sha256-${crypto.createHash('sha256').update(inline).digest('base64')}'`;
    const scriptSrc = directive(policy, 'script-src');
    assert.deepEqual(scriptSrc, ["'self'", hash]);
    assert.ok(!policy.includes("'unsafe-eval'"));
    assert.deepEqual(directive(policy, 'object-src'), ["'none'"]);
    assert.ok(directive(policy, 'img-src').includes('https:'));
  });

  it('hashes the exact config script even when config values contain $ replacement patterns', async () => {
    const name = "A $& B $$ C $' D $` E";
    const base = await start({ application: { name: 'x', description: name } });
    const res = await fetch(`${base}/`);
    const inline = res.body.match(/<script>([\s\S]*?)<\/script>/)[1];
    assert.ok(inline.includes(JSON.stringify(name)), 'config value inserted verbatim');
    const hash = `'sha256-${crypto.createHash('sha256').update(inline).digest('base64')}'`;
    assert.ok(directive(res.headers['content-security-policy'], 'script-src').includes(hash));
  });

  it('allows configured startup scripts and the Auth0 domain', async () => {
    const base = await start({
      startupScripts: [
        { src: 'https://cdn.example.com/analytics.js?v=1' },
        { src: '/assets/bootstrap.js' },
        { src: 'local.js' },
        { src: '//cdn2.example.com/x.js' },
        { src: '//cdn4.example.com:8443/y.js' },
        { src: '//cdn5.example.com:443/w.js' },
        { src: '//cdn6.example.com:80/v.js' },
        { src: 'http://cdn3.example.com/z.js' },
        { content: '  window.dataLayer = [];  ' },
      ],
      auth: { enabled: true, provider: 'auth0', domain: 'tenant.us.auth0.com' },
    });
    const policy = (await fetch(`${base}/`)).headers['content-security-policy'];
    const scriptSrc = directive(policy, 'script-src');
    assert.ok(scriptSrc.includes('https://cdn.example.com'));
    // Protocol-relative URLs inherit the page's scheme, so they must stay scheme-less in the
    // policy: a pinned https:// source would block the script when OrbitChat is served over HTTP.
    assert.ok(scriptSrc.includes('cdn2.example.com'));
    assert.ok(scriptSrc.includes('cdn4.example.com:8443'));
    // Explicit default ports must survive URL normalization: on an HTTP page the browser requests
    // http://cdn5.example.com:443/w.js, which a portless source would block (and :80 over HTTPS).
    assert.ok(scriptSrc.includes('cdn5.example.com:443'));
    assert.ok(scriptSrc.includes('cdn6.example.com:80'));
    assert.ok(!scriptSrc.includes('https://cdn2.example.com'));
    // An explicit http:// script keeps its scheme
    assert.ok(scriptSrc.includes('http://cdn3.example.com'));
    // Same-origin startup scripts are covered by 'self' and must not add hosts
    assert.ok(!scriptSrc.includes('https://assets'), 'relative path parsed as a host');
    assert.ok(!scriptSrc.includes('https://local.js'), 'relative path parsed as a host');
    assert.deepEqual(
      scriptSrc.filter((s) => !s.startsWith("'")),
      [
        'https://cdn.example.com',
        'cdn2.example.com',
        'cdn4.example.com:8443',
        'cdn5.example.com:443',
        'cdn6.example.com:80',
        'http://cdn3.example.com',
      ]
    );
    const inlineHash = `'sha256-${crypto.createHash('sha256').update('window.dataLayer = [];').digest('base64')}'`;
    assert.ok(scriptSrc.includes(inlineHash), 'inline startup script hashed after trimming');
    assert.ok(directive(policy, 'connect-src').includes('https://tenant.us.auth0.com'));
    assert.ok(directive(policy, 'frame-src').includes('https://tenant.us.auth0.com'));
  });

  it('allows the build-time Auth0 domain the client falls back to', async () => {
    const buildInfo = path.join(distPath, '.orbitchat-build.json');
    fs.writeFileSync(buildInfo, JSON.stringify({ authDomain: 'baked.eu.auth0.com' }));
    try {
      const fallback = await start({ auth: { enabled: true, provider: 'auth0', domain: '' } });
      const res = await fetch(`${fallback}/`);
      assert.ok(directive(res.headers['content-security-policy'], 'connect-src').includes('https://baked.eu.auth0.com'));
      assert.ok(directive(res.headers['content-security-policy'], 'frame-src').includes('https://baked.eu.auth0.com'));
      // express.static ignores dotfiles; the SPA fallback answers with index.html instead
      const served = await fetch(`${fallback}/.orbitchat-build.json`);
      assert.ok(!served.body.includes('"authDomain"'), 'build info file is not served');

      // A runtime domain wins, as it does in the client
      const runtime = await start({ auth: { enabled: true, provider: 'auth0', domain: 'runtime.auth0.com' } });
      const policy = (await fetch(`${runtime}/`)).headers['content-security-policy'];
      assert.ok(directive(policy, 'connect-src').includes('https://runtime.auth0.com'));
      assert.ok(!policy.includes('baked.eu.auth0.com'));
    } finally {
      fs.rmSync(buildInfo, { force: true });
    }
  });

  it('allows the Microsoft login origin for Entra', async () => {
    const base = await start({ auth: { enabled: true, provider: 'entra', tenantId: 't' } });
    const policy = (await fetch(`${base}/`)).headers['content-security-policy'];
    assert.ok(directive(policy, 'connect-src').includes('https://login.microsoftonline.com'));
  });

  it('appends extra directive sources from server.contentSecurityPolicy.directives', async () => {
    const base = await start({}, {
      contentSecurityPolicy: { directives: { 'script-src': ['https://tags.example.com'], 'frame-ancestors': "'self'" } },
    });
    const policy = (await fetch(`${base}/`)).headers['content-security-policy'];
    assert.ok(directive(policy, 'script-src').includes('https://tags.example.com'));
    assert.deepEqual(directive(policy, 'frame-ancestors'), ["'self'"]);
  });

  it('rejects directive sources that would inject into the header', () => {
    assert.throws(() => createServer(distPath, { adapters: [] }, {
      contentSecurityPolicy: { directives: { 'script-src': ["'self'; script-src *"] } },
    }));
    assert.throws(() => createServer(distPath, { adapters: [] }, {
      contentSecurityPolicy: { directives: { 'script-src x; img-src': ['*'] } },
    }));
  });

  it('uses the report-only header when reportOnly is set', async () => {
    const base = await start({}, { contentSecurityPolicy: { reportOnly: true } });
    const res = await fetch(`${base}/`);
    assert.ok(res.headers['content-security-policy-report-only']);
    assert.equal(res.headers['content-security-policy'], undefined);
  });

  it('sends no CSP when disabled or in api-only mode', async () => {
    const disabled = await start({}, { contentSecurityPolicy: { enabled: false } });
    assert.equal((await fetch(`${disabled}/`)).headers['content-security-policy'], undefined);
    const apiOnly = await start(
      { adapters: [{ id: 'Test Agent', name: 'Test Agent', apiUrl: 'http://localhost:19999' }] },
      { apiOnly: true }
    );
    const res = await fetch(`${apiOnly}/api/adapters`);
    assert.equal(res.status, 200);
    assert.equal(res.headers['content-security-policy'], undefined);
  });
});
