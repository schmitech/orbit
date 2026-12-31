# Changelog

## [3.16.1] - 2026-12-31

### Bug Fixes
- **Code shown as math**: code containing `$$`, `\(...\)`, `\[...\]` or LaTeX environments now stays as written, in inline code and in fenced or indented code blocks, including blocks inside lists and blockquotes. Math and dollar amounts after a code block render correctly even when the code contains an indented fence, or when a block in a list or blockquote is never closed.
- **Equations without `$` delimiters**: in text such as `We have x^2 + y^2 = z^2 here`, only the equation renders as math, not the sentence after it. Brackets, subtraction, LaTeX commands, and names such as `pi` or `kHz` stay part of the equation, and names such as `max_tokens = 100` stay text.
- **Dollar amounts in formulas**: `$x + \$5$` now renders as a formula instead of showing an internal placeholder.

## [3.16.0] - 2026-12-25

### Improvements
- **Thinking effort**: a selector next to the model picker sets how much the model thinks before answering, in the main composer and in threads. It appears only for models whose ORBIT configuration lists `allowed_efforts`, and returns to the default when you change model.

## [3.15.1] - 2026-12-25

### Bug Fixes
- **Bold and italics in Chinese, Japanese and Korean replies**: text such as `**注意：**请看`, where the bold part ends in punctuation and more text follows without a space, now renders as bold instead of showing the asterisks.

## [3.15.0] - 2026-12-19

### Security
- **OrbitChat Mermaid diagrams could run script when clicked**: diagrams in chat messages were rendered with Mermaid's `securityLevel: 'loose'`, so a `click` directive with a `javascript:` URL in a model response, RAG document or tool output became a link that ran script in the OrbitChat origin when clicked. Diagrams now render with `securityLevel: 'strict'`, which removes script-scheme links and disables click callbacks; `http(s)` links still work. ([GHSA-frqm-vc9c-cxvp](https://github.com/schmitech/orbit/security/advisories/GHSA-frqm-vc9c-cxvp))
  - Mermaid's SVG output is now also sanitized with DOMPurify before it is inserted into the page.
  - OrbitChat's server now sends a `Content-Security-Policy` header: scripts load only from the app's origin, its startup scripts and the login provider, and injected inline scripts and `eval` are blocked. [Content Security Policy](README.md#configuration)
  - **May need action:** if a startup script loads further scripts or calls other hosts, add those hosts under `server.contentSecurityPolicy.directives` in `orbitchat.yaml`. `reportOnly: true` shows what the policy would block without enforcing it; `enabled: false` turns it off.

## [3.14.6] - 2026-10-22

### Improvements
- **Automatic model selection**: the model picker now shows the "Auto" option for adapters that offer it. Requires ORBIT 2.20.0.

## [3.13.21] - 2026-09-02

### Bug Fixes
- **Skill Picker Discovery**: Restored the `/` skill menu by separating public adapter-skill discovery from the authenticated Tool Skill CRUD route, eliminating the `/admin/skills` route collision introduced in ORBIT 2.17.2.

## [3.13.13] - 2026-08-17

### Improvements
- **Media model selection**: the chat model picker now exposes the image and video models an adapter allows.

## [3.13.4] - 2026-07-28

### Improvements
- **General UX**: Applied additional user experience refinements across the client.

## [3.13.3] - 2026-07-26

### Maintenance
- **Release**: Published orbitchat v3.13.3.

## [3.13.2] - 2026-07-24

### Improvements
- **Paused Backend UX**: Display 503 paused-server chat responses as localized try-again-later warnings instead of application errors.

## [3.13.1] - 2026-07-22

### Improvements
- **Upload UX**: Improved upload progress and cancellation for images, documents, pasted files, and conversation cleanup while reducing polling races and deletion-related 404 noise.

### Bug Fixes
- **Upload Processing**: Fixed processing-state cleanup and preserved pasted files during multi-file uploads.

## [3.13.0] - 2026-07-21

### Improvements
- **Realtime Voice Conversations**: Added full-duplex realtime voice conversations with secure WebSocket proxying, microphone capture, interruptible playback, live transcripts, adapter capability detection, and responsive call controls.
- **Voice UX**: Added realtime voice conversation UI support with call status, duration, mute controls, localized errors, agent info, accessibility improvements, and light/dark styling.

## [3.12.1] - 2026-07-18

### Improvements
- **Mobile UX**: Improved the mobile composer and sidebar flow, keeping Skills visible, auto-closing the sidebar after clearing conversations, and highlighting the active conversation.

## [3.12.0] - 2026-07-18

### Improvements
- **Feedback Input**: Added an optional free-text comment box to thumbs-down feedback, with live character counting, rehydration on reload, and edit support.
- **Model Picker**: Redesigned the model selector with searchable details, clearer labeling, keyboard navigation, responsive styling, and improved combobox accessibility.

## [3.11.11] - 2026-07-17

### Improvements
- **Composer UX**: Improved upload-chip and attach-panel behavior, including paste handling, Escape dismissal, and duplicate-chip prevention.

### Bug Fixes
- **Model Reporting**: The model label on chat, image, video, and TTS responses now shows the actual model that produced them.

## [3.11.10] - 2026-07-16

### Bug Fixes
- **Markdown Preview**: Fixed light-mode markdown preview styling so dark-system preferences no longer force near-white text.

## [3.11.9] - 2026-07-15

### Bug Fixes
- **Intro Reload**: Fixed intro content reloading on page refresh instead of using stale cached content.
- **Mobile Layout**: Corrected skill-pill and text alignment in the mobile orbitchat composer.

## [3.11.7] - 2026-07-12

### Improvements
- **File Handling**: Redesigned file attachment handling to prevent duplicate attachments and keep markdown/file context aligned.

## [3.11.6] - 2026-07-12

### Improvements
- **Composer UX**: Redesigned the file attachment UI with shared chips, thumbnails, and clearer progress indicators.

### Bug Fixes
- **Link Rendering**: Fixed standalone URL rendering in user bubbles.
- **Conversation Init**: Fixed stray 422s for brand-new conversations and kept adapter info loading scoped to the conversation.

## [3.11.5] - 2026-07-12

### Improvements
- **Assistant Labels**: Added a “Generated by {model}” caption under assistant responses so the producing model is visible in chat.

## [3.11.2] - 2026-07-08

### Improvements
- **Audio UX**: Improved audio playback controls and user-pill feedback states.
- **Audio Generation**: Added audio-related generation support in the client.

## [3.11.1] - 2026-07-03

### Bug Fixes
- **Regenerate/Edit Flow**: Fixed regenerate and edit-regenerate so cancelled streams no longer leak into the next request, and regeneration targets the correct message and turn IDs.

## [3.11.0] - 2026-07-01

### Improvements
- **Internationalization (i18n)**: Introduced multi-language UI support via `react-i18next` with localStorage persistence, browser locale detection, and English/French translation bundles configurable via `orbitchat.yaml`.

### Bug Fixes
- **Language Switch Routing**: Fixed a regression where changing languages triggered route synchronization and generated a new conversation.

## [3.10.9] - 2026-06-28

### Improvements
- **Export Toolbar**: Added copy-code and PNG export actions for charts and Mermaid diagrams, then extended the toolbar to SVG and ABC renderers.

## [3.10.5] - 2026-06-24

### Improvements
- **Streaming Experience**: Replaced the blinking cursor with a subtle pulsing dot at the end of streaming markdown content to improve text readability.
- **UI Layout & Versioning**: Displayed the package version in settings, centered single agent cards in the list layout, and polished the about dialog.
- **Out of Service Page**: Revamped the UI and user experience on the "out of service" page.

### Bug Fixes
- **DOCX Previews**: Normalized Word and symbol private-use bullet glyphs in DOCX previews to display correct bullet formatting instead of empty rectangles.

## [3.10.3] - 2026-06-22

### Security
- **Dependencies**: Patched 5 npm vulnerabilities by upgrading Vite to 6.4.3, react-syntax-highlighter to 15.6.6, and overriding prismjs to ^1.30.0.

### Improvements
- **Skills Invocation**: Configured skills to clear immediately after a single invocation, and limited skill availability to thread replies for threaded adapters.

### Maintenance
- **Build Optimization**: Split the 2MB main vendor bundle into named chunks (markdown, syntax, auth, charts) to enable independent browser caching.

## [3.10.2] - 2026-06-21

### Bug Fixes
- **Auth Controls**: Disassociated authentication controls from the header-enabled state, ensuring login/logout options render whenever authentication is enabled, and prevented duplicate controls on mobile.

## [3.10.1] - 2026-06-20

### Improvements
- **Model Picker**: Redesigned the model dropdown with a wider trigger, live search/filter input, and a `createPortal`-based menu that escapes parent overflow clipping and dynamically aligns using a `ResizeObserver`.

## [3.10.0] - 2026-06-20

### Improvements
- **Authentication**: Added Microsoft Entra ID (Azure AD) as an authentication provider alongside Auth0, including a new `auth.provider` configuration field, MSAL integration, and support for Microsoft Entra ID environment variables.

## [3.9.9] - 2026-06-17

### Improvements
- **Document Previews**: Extended `DocumentDisplay` with inline preview and download support for Markdown (rendered via the existing `MarkdownRenderer` component) and CSV (parsed with papaparse, capped at 25 rows with a truncation notice when the file contains more); added `FileCode` icon for Markdown and reused `FileSpreadsheet` for CSV; Markdown also supports the full-screen modal preview.

### Maintenance
- **Dependencies**: Added `papaparse ^5.5.3` and `@types/papaparse` to orbitchat for CSV parsing.

## [3.9.7] - 2026-06-09

### Bug Fixes
- **Clipboard Management**: Fixed image-to-clipboard functionality (#209) and disabled the copy-to-clipboard icon for video content.

### Maintenance
- **General UX**: Updated the author profile link and performed general code simplifications to improve maintainability.

## [3.9.6] - 2026-06-08

### Improvements
- **Model Picker**: Relocated the model picker from the chat header to an inline pill within the message input bar.
- **Threading**: Enabled independent model selection for individual thread composers, ensuring each thread reply uses its own selected model state.
- **UI Refinements**: Extracted the shared model picker component with improved keyboard navigation (Escape dismissal) and focus management; improved mobile visibility and adapter-load synchronization.

## [3.9.5] - 2026-06-01

### Bug Fixes
- **Windows Compatibility**: Prevented agent descriptions from becoming scroll containers in Edge.

## [3.9.1] - 2026-06-01

### Bug Fixes
- **Windows Compatibility**: Removed layout-breaking vertical scrollbars in Windows browsers.

### Maintenance
- **Layout**: Optimized the `AppHeader` by removing redundant sticky positioning logic.

## [3.8.9] - 2026-05-30

### Bug Fixes
- **Autocomplete**: Fixed skill autocomplete routing by passing the active skill as a query parameter to avoid 404 errors during multimodal sessions.

## [3.8.8] - 2026-05-29

### Improvements
- **Sidebar**: Added collapsible desktop sidebar with persisted state and improved toggle controls.
- **General UX**: Improved conversation cards, delete dialogs, and settings interface; refined sidebar icon alignment.

### Bug Fixes
- **File Uploads**: Implemented graceful failure handling for image uploads, ensuring failed uploads are cleared from the state (#183).

### Maintenance
- **Charts**: Optimized `ChartRenderer` by deduplicating separator detection and simplifying series building.
- **Code Hygiene**: Split the monolithic `chatStore.ts` into focused modules (helpers, persistence, store) and deduplicated response handlers.

## [3.8.7] - 2026-05-28

### Improvements
- **Mobile UX**: Integrated model picker into the mobile chat header and removed redundant model selection from agent cards.

## [3.8.6] - 2026-05-26

### Maintenance
- **Release**: Published latest release with various UI refinements and UX improvements.

## [3.8.5] - 2026-05-24

### Improvements
- **Document Previews**: Integrated document generation previews (PDF, DOCX, XLSX) with lazy-loaded viewers and download support.

## [3.8.4] - 2026-05-22

### Improvements
- **Skills UI**: Improved skill picker UI; routed skill autocomplete through configured adapters and cleared stale routing on adapter change.
- **General UX**: Improved model list background for dark mode; ensured footer visibility for agents and initial conversation states (#181).

## [3.8.2] - 2026-05-12

### Bug Fixes
- **Dark Mode**: Fixed dark mode backgrounds for charts and other renderers.
- **Hook Reliability**: Fixed hook review issues across chat agent selection, autocomplete, skills, voice, and focus trap; improved transcript handling and cleanup.

## [3.8.1] - 2026-05-04

### Improvements
- **Image Captions**: Added collapsible prompt captions for images.

## [3.8.0] - 2026-05-04

### Improvements
- **Image Generation**: Generated images are rendered in chat threads.
- **Skills**: Added a slash-command skill picker; selected skills persist in the composer.

## [3.7.3] - 2026-05-01

### Bug Fixes
- **Charts**: Fixed x-axis label overlaps.

## [3.7.2] - 2026-04-29

### Improvements
- **Charts**: Improved chart rendering with new types (radar, funnel, radialbar, horizontal bar).

### Maintenance
- **Linting**: Resolved ESLint errors.

## [3.7.0] - 2026-04-16

### Improvements
- **File Upload**: Redesigned drop zone (icon badge, horizontal layout, subtle hover transitions); animated progress rows with slim progress bar and percentage readout; modernized success/error/warning banners using app color tokens; 120s backend processing timeout to prevent files stuck in `processing`; propagated `error_message` through `FileAttachment`, `getFileInfo`, `listFiles`, `pollFileStatus`; failed files show red error state in file pills instead of an infinite spinner; progress entries cleaned up on failed/completed; skip confirmation dialog when dismissing failed file pills

## [3.6.10] - 2026-04-14

### Improvements
- **Mobile**: Single-row input layout (only attach + send visible); hide voice toggle, mic, and help buttons on mobile; shorten "Continue Discussion" to "Continue"; keep action buttons on one row; reposition feedback toast above thumbs; fix placeholder overflow with truncation; remove persistent hover background on selected feedback thumbs

## [3.6.8] - 2026-04-13

### Improvements
- **Autocomplete Redesign**: Move suggestions from a floating card above the input to full-width rows below; typed portion in muted gray, completion in bold; removed keyboard hint bar; mobile-friendly touch targets preserved

## [3.6.7] - 2026-04-13

### Improvements
- **SEO**: YAML-driven SEO settings; generated `sitemap.xml` and `robots.txt` from config; per-agent metadata/canonical handling; render backend agent notes on agent landing pages for indexing

## [3.6.5] - 2026-04-05

### Improvements
- **Single-Adapter Mode**: Single-adapter (`agentMode`) — fixed adapter bypasses agent selection, slug routing, and “Change Agent”; empty-state title shows adapter name immediately (including after clearing conversations)

## [3.6.4] - 2026-03-30

### Improvements
- **Chat UX**: Agent search and thread follow-up polish (Continue Discussion, filtered search centering and keyboard use, empty states and inputs)

## [3.6.1] - 2026-03-26

### Improvements
- **Chat Feedback**: Enabled thumbs up/down buttons on main replies and thread replies.

## [3.6.0] - 2026-03-25

### Improvements
- **Input-First Empty State**: Centered input, adapter display name, and adapter notes in a help modal; transparent mobile header; `getAdapterDisplayName()` helper.

## [3.5.9] - 2026-03-25

### Improvements
- **Input Placeholders**: `adapters[].inputPlaceholder` from `orbitchat.yaml` through runtime metadata to `MessageInput`, with precedence so multimodal/file-upload adapters can override the generic placeholder

## [3.5.8] - 2026-03-23

### Improvements
- **Minor UX**: More space for agent notes

## [3.5.6] - 2026-03-19

### Improvements
- **Sidebar UX**: Time-grouped conversations, markdown previews, keyboard navigation, ARIA, search feedback, auto-scroll, filtering; layout width 48rem→64rem; consolidated thread/actions row; scrollable table containers; minor theme/styling polish
- **Charts**: Premium ChartRenderer (custom tooltips, click-to-toggle legend, SVG gradients, animations, donut pie, skeleton/error states, ARIA); cross-model rendering fixes (series `dataKey`→`key`, xKey reconciliation, multi-line JSON)

## [3.5.4] - 2026-03-15

### Bug Fixes
- **Drafts & Attachments**: Fixed file-backed draft conversations so file-only drafts stay visible/selectable, preserve agent state, avoid attachment bleed between chats, and keep send disabled until a message is entered
- **Client Reliability & Security**: Fixed cross-conversation streaming/regenerate bugs, debounced local storage persistence, tightened upload validation and batch upload polling, fixed stale voice/autocomplete/input state bugs, and addressed XSS, command injection, and prototype-pollution issues in client/CLI code

## [3.5.3] - 2026-03-13

### Improvements
- **Agent Selection**: Refined agent cards, agent search, and empty-state presentation.

## [3.5.2] - 2026-03-13

### Improvements
- **Desktop Layout**: Refined desktop chat layout.

## [3.5.1] - 2026-03-12

### Improvements
- **Streaming & Threads**: Refined streaming cursor behavior and thread reply scrolling/height handling.

## [3.5.0] - 2026-03-10

### Improvements
- **Identity & Conversations**: Propagated stable user identity across Orbitchat requests and fixed thread clearing to remove child reply history as well as thread metadata

## [3.4.0] - 2026-03-07

### Improvements
- **Markdown**: Improved markdown/mermaid rendering, with regression test prompts.

### Maintenance
- **Refactor**: Major refactoring merging markdown components into orbitchat and removing markdown-renderer sub-project; removed directory/folder cleanups

## [3.3.8] - 2026-03-06

### Bug Fixes
- **Autocomplete**: Suppress autocomplete for unsupported adapters (capability flag or 404/405/501); only show suggestions panel when suggestions exist

## [3.3.7] - 2026-03-03

### Improvements
- **Trust Proxy**: Configurable Express trust proxy via `orbitchat.yaml` for reverse-proxy/rate-limit deployments.

## [3.3.6] - 2026-03-03

### Bug Fixes
- **Tables & Scrolling**: Fix content and table horizontal scrolling (including reply threads); remove static horizontal scroll bar in thread tables

## [3.3.5] - 2026-03-01

### Improvements
- **Startup Scripts**: Added startup script injection (`startupScripts` runtime config).

## [3.3.3] - 2026-02-26

### Improvements
- **Thread UX**: Improved thread discoverability with an inline "Follow up" button, placeholder "Start a new topic...", and dismissible banner.

## [3.3.2] - 2026-02-25

### Improvements
- **Header**: Polished header links (new tab, rel noopener), accessibility (focus ring on logo), and logo size config docs.

## [3.3.1] - 2026-02-25

### Improvements
- **Theme**: Improve header/footer light theme (pure white default), header logo link to home, dark theme preserved

## [3.3.0] - 2026-02-24

### Improvements
- **Desktop**: Redesigned initial chat interface; centered conversation layout at max-w-4xl.

### Bug Fixes
- **CLI**: Reject unknown command-line options with error and help text.

## [3.2.11] - 2026-02-24

### Bug Fixes
- **Adapters**: Enforce yaml+env pairing for visible/active agents (id vs name, `VITE_ADAPTER_KEYS`).

## [3.2.9] - 2026-02-24

### Improvements
- **Branding**: Configurable header logo dimensions and `application.name` as markdown with emoji support; `application.favicon` override with bundled fallback.

### Maintenance
- **Header Config**: Removed brandName header setting; logo-only branding; clarified logoHeight/logoWidth docs

## [3.2.8] - 2026-02-22

### Improvements
- **Chat Bubbles**: iMessage-style right-aligned blue chat bubbles for user messages.

## [3.2.7] - 2026-02-22

### Bug Fixes
- **Mobile**: Fixed viewport (h-dvh) and TTS on mobile (AudioContext on user gesture, Opus MIME probing for iOS Safari); multi-tone sound effects.

## [3.2.5] - 2026-02-22

### Improvements
- **Adapters**: Decoupled display name from API key mapping (required `id` field).

## [3.2.3] - 2026-02-22

### Improvements
- **Settings**: Updated the Settings Dialog and reset flow.

## [3.2.2] - 2026-02-22

### Bug Fixes
- **Input**: Fixed input autofocus.

## [3.2.1] - 2026-02-22

### Bug Fixes
- **Mobile**: Fixed thread scrolling and various mobile input issues.

## [3.2.0] - 2026-02-22

### Improvements
- **Mobile**: Display cards in two columns.

## [3.1.1] - 2026-02-20

### Maintenance
- **Release**: Published orbitchat v3.1.1.

## [3.1.0] - 2026-02-20

### Improvements
- **Header, Footer & Auth**: Configurable header and footer, Auth0 integration, and guest limitations.
- **Daemon Start Script**: New daemon start script, wrapped in the npm package.

## [3.0.0] - 2026-02-19

### Improvements
- **Markdown Renderer**: Bundled local markdown-renderer (path aliases, lazy-load Mermaid/Chart/Music/SVG).

## [2.14.1] - 2026-02-18

### Bug Fixes
- **Message Layout**: Fixed user avatar cut off at top.

## [2.14.0] - 2026-02-18

### Improvements
- **Thread UX**: Smooth thread UX with improved scrolling, tables, and composer design; fixed reply scroll jitter, markdown table layout, thread composer visuals and send button styling
- **Chat UX**: Polished chat UX and decoupled voice I/O (VITE_ENABLE_AUDIO_OUTPUT vs VITE_ENABLE_AUDIO_INPUT); refined autocomplete suggestion menu, message avatars and bubble styling; configurable silence timeout and auto-send on silence
- **Autocomplete**: Stabilized autocomplete (stale-response protection, focus trapping, keyboard UX, live-region announcements); fixed flickering and copy toast design
- **Accessibility**: Enhanced accessibility and interaction UX (aria-labels, role="button" sidebar, role="alert" errors, prefers-reduced-motion); fixed nested button hydration in Sidebar
- **Thread Reply**: Replaced follow-up CTA with inline Reply-in-thread action; help tooltip and placeholder "Ask another question..." for new topics
- **Dark/Light**: Added dark/light theme toggle; externalized settings and about message
- **Message Layout**: Improved table horizontal scrolling and delete conversation styles/dialogs.
- **Proxy-Only Architecture**: Removed the `enableApiMiddleware` toggle and `@schmitech/chatbot-api`.

## [2.13.0] - 2026-01-28

### Improvements
- **React 19**: Upgraded to React 19 with lucide-react compatibility and useRef types.

## [2.11.1] - 2026-01-04

### Improvements
- **Mobile UX**: Keep focus after autocomplete selection, centered message input caret with placeholder

## [2.11.0] - 2026-01-04

### Improvements
- **Autocomplete UI**: Added 300ms debounced autocomplete dropdown with keyboard navigation in message input

## [2.10.2] - 2026-01-02

### Improvements
- **Agent Routing**: Added shareable agent URLs with slug-based deep links

## [2.9.3] - 2025-12-31

### Improvements
- **Thread Discoverability**: Replaced minimal start-thread button with descriptive callout card and rotating example prompts

## [2.9.1] - 2025-12-30

### Improvements
- **Welcome Heading**: Added runtime welcome heading with mode-aware placement

## [2.9.0] - 2025-12-30

### Improvements
- **Stop Streaming**: Added a stop button that cancels the response on the server.

## [2.8.3] - 2025-12-30

### Improvements
- **GitHub Stats Badge**: Added GitHub CTA in chat header

## [2.7.0] - 2025-12-29

### Improvements
- **Agent Selection Cards**: Replaced dropdown-based agent selector with full-screen card list for better discoverability

## [2.5.7] - 2025-12-25

### Improvements
- **Application Name Config**: Added configurable application name via VITE_APPLICATION_NAME for browser tab title

## [2.5.5] - 2025-12-23

### Security
- **API Path Security**: Replaced /api/proxy/ paths with /api/ to hide proxy architecture

## [2.5.4] - 2025-12-22

### Bug Fixes
- **Moderation Messages**: Fixed client error handling to display moderation messages properly

## [2.5.3] - 2025-12-22

### Improvements
- **Improved Limits UX**: Better handling for threads, messages, and uploads with in-context warnings

## [2.5.2] - 2025-12-21

### Improvements
- **Sidebar Controls**: Moved adapter/config controls into sidebar keeping chat header focused on conversations

## [2.4.0] - 2025-12-15

### Bug Fixes
- **Scrolling Fixes**: Fixed scrolling during streaming and in thread conversations

## [2.3.10] - 2025-12-11

### Improvements
- **Maintenance Mode**: Added runtime flag and UI for out-of-service messaging

## [2.3.9] - 2025-12-09

### Improvements
- **Adapter Notes**: Sync markdown styling with theme.

## [2.3.7] - 2025-12-08

### Bug Fixes
- **Dark Mode Fixes**: Fixed desktop chat dark background inconsistencies, aligned chat layout with sidebar

## [2.3.6] - 2025-12-08

### Improvements
- **Mobile UI Enhancements**: Added iOS/Android PWA meta tags, improved touch interactions, redesigned MessageInput with stacked layout, added larger touch targets (44px)

## [2.3.5] - 2025-12-08

### Bug Fixes
- **Adapter Notes**: Fixed notes not loading on startup in middleware proxy mode.

## [2.3.4] - 2025-12-07

### Improvements
- **Middleware Proxy**: Auto-select first adapter on startup.

## [2.3.2] - 2025-12-06

### Security
- **Middleware Proxy Security**: Removed API keys and URLs from /api/adapters response, fixed undefined variable errors

## [2.2.10] - 2025-12-05

### Bug Fixes
- **Thread Improvements**: Fixed markdown rendering in conversation threads

## [2.2.9] - 2025-12-04

### Improvements
- **Middleware Proxy**: Replaced adapters.yaml with environment variable configuration.

## [2.2.8] - 2025-12-03

### Bug Fixes
- **CLI**: Fixed MaxListenersExceededWarning.
- **File Cleanup**: Fixed orphan files remaining after clearing conversations in middleware mode

## [2.2.6] - 2025-12-02

### Bug Fixes
- **CLI**: Fixed arguments not overriding build-time env vars.

## [2.2.0] - 2025-12-01

### Bug Fixes
- **API Middleware**: Fixed integration for threads, files, and new conversations

## [2.1.7] - 2025-11-27

### Maintenance
- **Release**: Published with UI improvements and bug fixes.

## [2.1.6] - 2025-11-27

### Improvements
- **UI Styling**: Polished UI styling with expanded sidebar card spacing, aligned actions with titles, centered conversation header row
- **Thread Panel Theme**: Unified thread panel theme to match main chat palette with scoped styling

### Bug Fixes
- **File Attachments**: Fixed retry action to send file attachments along with questions, fixed attachment IDs not being sent

## [2.1.5] - 2025-11-26

### Bug Fixes
- **Configure API Button**: Fixed enter key not working issue, renamed button label to 'Update'

## [2.1.4] - 2025-11-25

### Bug Fixes
- **Thread Replies**: Fixed thread replies display and focus management (show user questions, prevent main input from stealing focus, refocus thread input after sending)

## [2.1.3] - 2025-11-22

### Maintenance
- **CLI**: Renamed flags to `--enable-upload` / `--enable-feedback`.

## [2.1.2] - 2025-11-21

### Maintenance
- **Release**: Published with UI improvements and bug fixes.

## [2.1.0] - 2025-11-21

### Improvements
- **Threaded Replies UI**: Implemented Slack-style nested thread panels with inline composers
- **Mobile Layout**: Added slide-in sidebar drawer and responsive mobile controls
- **Audio/Upload UI**: Added enableAudioOutput flag with UI gating for mic/voice buttons and file upload controls
- **Sidebar & Input**: Improved sidebar metadata, centered input field, moved voice toggle inline, updated MarkdownRenderer to v0.4.2

## [2.0.1] - 2025-11-16

### Improvements
- **File Upload**: Conversation uploads scoped per chat; titles capped at 100 characters.

## [2.0.0] - 2025-11-16

### Improvements
- **Voice Recognition**: Improved voice recognition with auto-send after silence, fixed voice input hijacking text input
- **File Upload**: Added paste screenshots support.

## [1.0.2] - 2025-11-11

### Maintenance
- **Release**: Published to npm with latest UI and adapter info features.

## [1.0.1] - 2025-11-11

### Improvements
- **Adapter File Support**: Upload functionality is enabled or disabled according to whether the adapter supports file uploads.
- **Adapter Info UI**: Added new adapter info fields in chat-app UI showing support status and file capabilities

## [1.0.0] - 2025-11-10

### Improvements
- **Chat-app Updates**: Load adapter information for default-key, toggle GitHub visibility on/off based on env variable
- **Enable Chat-app Limits**: Added limits for max files, conversations, and other settings
- **Message UI Improvements**: Removed rectangle from message bubble for cleaner appearance
- **Adapter Info Refresh**: Refresh adapter info section on top when adapter is reloaded on the backend
- **UI Refinements**: Removed "Refresh" text from top, using refresh icon only for better UX
- **File Upload & Conversations**: Multiple improvements to chat-app files upload functionality, associate conversations with their own api keys / session ids, further improvements
- **Clear All Conversations**: Added clear all conversations button
- **MessageInput Improvements**: Fixed scrolling down, improved input box, fixed unbounded text in input field plus other UX minor improvements
- **API Key Validation**: API keys are validated when configuring API settings, with user-friendly messages.
- **Feedback & Logo**: Added toggle for thumbs up/down buttons based on environment variable and increased logo size
- **UX Enhancements**: Improved transition between message and input field, removed the vertical border, and refined the overall look and feel.
- **Demo Chat App**: Improved demo chat app UX and removed unused dependencies

### Bug Fixes
- **MessageList Scrolling Fixes**: Fixed scrolling down issues in MessageList component
- **Chat App**: Fixed markdown issues and issues with chat-app integration.

### Maintenance
- **npm Package**: Published new orbitchat npm package for easy installation of the ORBIT chat UI.
- **Maintenance**: Added tar exclusion in gitignore, renamed API testing instructions
- **Dependencies**: Switched to the npm Node API v1.0.0 and updated MarkdownRenderer to v0.3.3.
