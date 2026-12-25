# Changelog

## [3.15.1] - 2026-12-25

### Bug Fixes
- **Bold and italics in Chinese, Japanese and Korean replies**: text such as `**注意：**请看`, where the bold part ends in punctuation and more text follows without a space, now renders as bold instead of showing the asterisks.

## [3.15.0] - 2026-12-19

### Security
- **OrbitChat Mermaid diagrams could run script when clicked**: diagrams in chat messages were rendered with Mermaid's `securityLevel: 'loose'`, so a `click` directive with a `javascript:` URL in a model response, RAG document or tool output became a link that ran script in the OrbitChat origin when clicked. Diagrams now render with `securityLevel: 'strict'`, which removes script-scheme links and disables click callbacks; `http(s)` links still work. ([GHSA-frqm-vc9c-cxvp](https://github.com/schmitech/orbit/security/advisories/GHSA-frqm-vc9c-cxvp))
  - Mermaid's SVG output is now also sanitized with DOMPurify before it is inserted into the page.
  - OrbitChat's server now sends a `Content-Security-Policy` header: scripts load only from the app's origin, its startup scripts and the login provider, and injected inline scripts and `eval` are blocked. [Content Security Policy](README.md#configuration)
  - **May need action:** if a startup script loads further scripts or calls other hosts, add those hosts under `server.contentSecurityPolicy.directives` in `orbitchat.yaml`. `reportOnly: true` shows what the policy would block without enforcing it; `enabled: false` turns it off.
