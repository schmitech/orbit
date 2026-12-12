import { revealDetails } from "../core/dom.js";

// TAB: MCP (external Model Context Protocol servers and their tools)
//
// Stacked list-then-detail for the configured servers. The mcp_clients-level
// defaults every server inherits from are edited on the separate MCP
// "Settings" tab (renderSettings), which shares this closure's data and
// pending-edit state. Each server's settings row states its
// provenance (inherited vs override) and lights its leading edge when it
// departs from the default, reusing the panel accent already used across
// this design system to mean "this is the thing you changed".
// ==================================================================
export function mcpToolSkillGlobMatch(name, pattern) {
  // Browser equivalent of Python's fnmatch.fnmatchcase for the flat MCP tool
  // names used here. MCP names contain no path separators, so *, ?, [seq],
  // and [!seq] have the same whole-string semantics as the backend registry.
  var regex = "";
  for (var i = 0; i < pattern.length; i += 1) {
    var ch = pattern[i];
    if (ch === "*") { regex += ".*"; continue; }
    if (ch === "?") { regex += "."; continue; }
    if (ch !== "[") {
      regex += ch.replace(/[\\^$.*+?()[\]{}|]/g, "\\$&");
      continue;
    }

    var end = i + 1;
    if (pattern[end] === "!") end += 1;
    if (pattern[end] === "]") end += 1;
    while (end < pattern.length && pattern[end] !== "]") end += 1;
    if (end >= pattern.length) {
      regex += "\\[";
      continue;
    }

    var contents = pattern.slice(i + 1, end);
    var negate = contents[0] === "!";
    if (negate) contents = contents.slice(1);
    // A leading ^ would negate a JavaScript character class accidentally;
    // backslashes and closing brackets must also remain literal.
    contents = contents.replace(/\\/g, "\\\\").replace(/\]/g, "\\]");
    if (contents[0] === "^") contents = "\\" + contents;
    regex += "[" + (negate ? "^" : "") + contents + "]";
    i = end;
  }
  try {
    return new RegExp("^" + regex + "$").test(name);
  } catch (_err) {
    // Match Python's safe behavior for malformed/unusable patterns: they do
    // not make the panel fail, and simply cover no discovered tool here.
    return false;
  }
}

export function createMcpTab({
  api, endpoints, el, clear, wrapTable, skeleton, refreshButton, withButton, helpTooltip,
  confirmAction, showError, showStatus, createSelect, getActiveTab,
  createPaginator, createColumnSorter, itemsPerPage, isAdmin
}) {
  var mcpHintIdSeq = 0;
  function mcpSettingCopy(label, hint) {
    if (!hint) return el("span", { className: "mcp-setting-copy" }, el("span", { className: "mcp-setting-label" }, label));
    mcpHintIdSeq += 1;
    var helpId = "mcp-setting-help-" + mcpHintIdSeq;
    return el("span", { className: "mcp-setting-copy" },
      el("span", { className: "mcp-setting-label" }, label),
      helpTooltip(label, hint, helpId)
    );
  }
  var mcpData = null;      // { enabled, defaults, servers, settings }
  var mcpTools = null;     // { available, servers: { name: {reachable, tools} } }
  var mcpSelected = null;  // server name, MCP_CREATE_KEY, or null
  var mcpPending = {};     // unsaved edits for the current selection only
  var mcpPinging = {};     // server name -> true while its own ping is in flight
  var mcpLastChecked = {}; // server name -> Date.now() of its last completed ping
  var mcpCheckedAtNodes = []; // {node, ts, apply} for every "Checked Xs ago" span in the current render
  var mcpCheckedAtTimer = null; // ticks mcpCheckedAtNodes so the relative text ages while the tab sits open
  var mcpRowSync = {};    // server name -> fn that repaints just that list row (dot/meta/ping button)
  var mcpDetailSync = null; // { name, sync() } for the currently open server detail's tools section, or null
  var mcpSelectSync = {}; // list key -> fn(selected) that toggles just that row's selected styling
  var mcpDetailContainer = null; // the current detail <div>, so selecting a row can rebuild just it
  var mcpListEnsuredFor = undefined; // mcpSelected value the paginator was last told to reveal, so a plain re-render (e.g. switching tabs and back) doesn't yank the page back under someone browsing it
  // Tab-scoped rather than per-render so the page and sort survive the
  // mcpRerender() that follows every save/refresh.
  var mcpPaginator = createPaginator({ pageSize: itemsPerPage });
  var mcpSorter = createColumnSorter(mcpPaginator);

  var MCP_CREATE_KEY = "__create__";

  var MCP_SETTING_LABELS = {
    allow_opportunistic: {
      label: "Opportunistic tools",
      hint: "Offer this server's tools on ordinary turns, with no skill requested",
    },
    tool_timeout: { label: "Tool timeout", hint: "Seconds before a tool call is abandoned", unit: "s" },
    max_tool_iterations: { label: "Max tool rounds", hint: "Tool-calling rounds allowed per request" },
    max_total_tokens: { label: "Total token budget", hint: "Reported tokens across rounds, including tool selection. Blank disables; 0 goes straight to synthesis." },
    max_duration_seconds: { label: "Loop time budget", hint: "Seconds since the loop started. Blank disables; 0 goes straight to synthesis.", unit: "s" },
    tool_result_max_chars: { label: "Result cap", hint: "Characters of tool output kept in model context" },
    discovery_timeout: { label: "Discovery timeout", hint: "Seconds to wait when listing this server's tools", unit: "s" },
    discovery_retry_interval: { label: "Discovery retry", hint: "Seconds before retrying a server that failed", unit: "s" },
    pool_size: { label: "Pool size", hint: "Connections kept open per server; 0 opens a fresh connection each call" },
    pool_idle_timeout: { label: "Pool idle timeout", hint: "Seconds an idle pooled connection is kept before closing", unit: "s" },
    protocol: { label: "Protocol", hint: "auto tries MCP 2026-07-28 first, then falls back; legacy skips straight to the older handshake (for servers that ignore the probe)" },
  };

  var MCP_TRANSPORT_LABELS = { stdio: "Subprocess", http: "Streamable HTTP" };
  var MCP_CONNECTION_URL_MAX_LENGTH = 2048;
  var MCP_CONNECTION_COMMAND_MAX_LENGTH = 512;
  var MCP_CONNECTION_ARG_MAX_LENGTH = 2048;
  var MCP_CONNECTION_ARGS_MAX_COUNT = 64;
  // env and headers share the same key/value caps as their backend
  // counterparts (_MCP_CONNECTION_ENV_*/_MCP_CONNECTION_HEADER_* in
  // admin_routes.py) so the UI can't accept input the server will reject.
  var MCP_CONNECTION_ENV_KEY_MAX_LENGTH = 256;
  var MCP_CONNECTION_ENV_VALUE_MAX_LENGTH = 8192;
  var MCP_CONNECTION_ENV_MAX_ENTRIES = 64;
  var MCP_CONNECTION_HEADER_KEY_MAX_LENGTH = 256;
  var MCP_CONNECTION_HEADER_VALUE_MAX_LENGTH = 8192;
  var MCP_CONNECTION_HEADER_MAX_ENTRIES = 32;
  // Name rules for the key/value editors, shared by Create, Save and Test
  // connection so a pending row is rejected with the same reason everywhere.
  var MCP_HEADER_NAME_OPTS = {
    itemNoun: "header",
    keyPattern: /^[A-Za-z0-9_-]+$/,
    keyPatternError: "Header names may contain only letters, numbers, hyphens, and underscores.",
    caseInsensitiveKeys: true,
  };
  var MCP_ENV_NAME_OPTS = {
    itemNoun: "environment variable",
    keyPattern: /^[A-Za-z_][A-Za-z0-9_]*$/,
    keyPatternError: "Environment variable names must start with a letter or underscore and contain only letters, numbers, and underscores.",
  };
  // Match the backend's _MCP_AUTH_CLIENT_FIELD_MAX_LENGTH/_MCP_AUTH_SCOPE_*
  // in admin_routes.py so the form can't accept input the server will reject.
  var MCP_AUTH_CLIENT_FIELD_MAX_LENGTH = 512;
  var MCP_AUTH_SCOPES_FIELD_MAX_LENGTH = 2048;
  var MCP_AUTH_SCOPE_MAX_COUNT = 32;
  var MCP_AUTH_SCOPE_MAX_LENGTH = 512;
  var MCP_AUTH_DEFAULT_REDIRECT_PORT = 8765;

  // The space-separated field caps total length at
  // MCP_AUTH_SCOPES_FIELD_MAX_LENGTH, but that alone doesn't stop more than
  // MCP_AUTH_SCOPE_MAX_COUNT short scopes, or one scope longer than
  // MCP_AUTH_SCOPE_MAX_LENGTH among several short ones — the backend
  // rejects either with a 422, so both are checked here before submission.
  function mcpOauthScopesError(scopes) {
    if (scopes.length > MCP_AUTH_SCOPE_MAX_COUNT) {
      return "At most " + MCP_AUTH_SCOPE_MAX_COUNT + " scopes are allowed.";
    }
    if (scopes.some(function (s) { return s.length > MCP_AUTH_SCOPE_MAX_LENGTH; })) {
      return "Each scope must be " + MCP_AUTH_SCOPE_MAX_LENGTH + " characters or fewer.";
    }
    return null;
  }

  // Validates the raw text rather than a parsed-and-clamped number: a value
  // outside 1-65535 must be rejected, not silently substituted for another
  // port the admin never saw and would then mismatch what `orbit mcp login`
  // is told to listen on.
  function mcpOauthRedirectPortError(value) {
    var trimmed = (value || "").trim();
    if (!/^\d+$/.test(trimmed)) return "Redirect port must be a whole number.";
    var port = parseInt(trimmed, 10);
    if (port < 1 || port > 65535) return "Redirect port must be between 1 and 65535.";
    return null;
  }

  function mcpOauthDraftError(draft) {
    return mcpOauthRedirectPortError(draft.redirect_port) || mcpOauthScopesError(draft.scopes);
  }

  function mcpEndpointUrlError(value) {
    if (!value || value.length > MCP_CONNECTION_URL_MAX_LENGTH) {
      return "URL must be between 1 and " + MCP_CONNECTION_URL_MAX_LENGTH + " characters.";
    }
    if (value !== value.trim() || /[\x00-\x20]/.test(value)) {
      return "URL must not contain whitespace or control characters.";
    }
    try {
      var parsed = new URL(value);
      if ((parsed.protocol !== "http:" && parsed.protocol !== "https:") || !parsed.hostname || parsed.hash) {
        return "URL must be an absolute HTTP(S) endpoint without a fragment.";
      }
    } catch (_err) {
      return "Enter a valid HTTP(S) endpoint URL.";
    }
    return null;
  }

  // Everything that reflects unsaved state — the save button, the override
  // summary, each row's accent and provenance, the server list — registers a
  // listener here. Edits then update those parts in place instead of
  // re-rendering the tab, which would rebuild the very input being typed into
  // and drop the caret.
  //
  // Split into two arrays so the two get reset independently: mcpListDirty
  // holds only the list's enabled-toggle rebuild listener and lives for the
  // whole tab render, while mcpDetailDirty holds every control the current
  // detail pane registers and must be cleared whenever that pane is
  // replaced (a fresh detail render or mcpSelectServer's fast path) — else
  // switching rows piles up listeners for detached controls indefinitely.
  var mcpListDirty = [];
  var mcpDetailDirty = [];
  // Uncommitted add-row content (typed but not "+"-added) in the current
  // detail pane's key/value editors — checked by mcpHasPendingEdits so Save
  // isn't stuck disabled just because the user never clicked "+". Reset
  // alongside mcpDetailDirty wherever that is.
  var mcpDetailPendingRows = [];

  function mcpSyncDirty() {
    mcpListDirty.forEach(function (fn) { fn(); });
    mcpDetailDirty.forEach(function (fn) { fn(); });
  }

  function mcpHasPendingEdits() {
    if (Object.keys(mcpPending).length > 0) return true;
    return mcpDetailPendingRows.some(function (fn) { return fn(); });
  }

  function mcpSettingMeta(key) {
    return MCP_SETTING_LABELS[key] || { label: key, hint: "" };
  }

  function mcpFormatValue(key, value) {
    if (typeof value === "boolean") return value ? "on" : "off";
    var unit = mcpSettingMeta(key).unit || "";
    return String(value) + unit;
  }

  function mcpRelativeTime(ts) {
    var s = Math.round(Math.max(0, Date.now() - ts) / 1000);
    if (s < 5) return "just now";
    if (s < 60) return s + "s ago";
    var m = Math.round(s / 60);
    if (m < 60) return m + (m === 1 ? " min ago" : " mins ago");
    var h = Math.round(m / 60);
    return h + (h === 1 ? " hr ago" : " hrs ago");
  }

  // A "Checked Xs ago" span whose text keeps aging via mcpCheckedAtTimer
  // instead of freezing at whatever it read during the render that created
  // it — otherwise every timestamp reads "just now" until some unrelated
  // interaction happens to rerender the tab. `ts` may be null (nothing
  // checked yet); the span then hides itself until setTs gives it one.
  function mcpCheckedAtSpan(ts, className) {
    var span = el("span", { className: className || "mcp-checked-at" });
    var entry = { node: span, ts: ts };
    entry.apply = function () {
      if (entry.ts == null) {
        span.style.display = "none";
        span.textContent = "";
      } else {
        span.style.display = "";
        span.textContent = "Checked " + mcpRelativeTime(entry.ts);
      }
    };
    entry.apply();
    mcpCheckedAtNodes.push(entry);
    return {
      node: span,
      setTs: function (ts) { entry.ts = ts; entry.apply(); },
    };
  }

  function mcpStartCheckedAtTimer() {
    if (mcpCheckedAtTimer) return;
    mcpCheckedAtTimer = setInterval(function () {
      // A list-only rebuild (see the `enabled` dirty-listener below) swaps
      // in a fresh listSlot without resetting mcpCheckedAtNodes, so the old
      // rows' entries are left pointing at now-detached nodes. Drop them
      // here rather than letting them accumulate on every toggle.
      mcpCheckedAtNodes = mcpCheckedAtNodes.filter(function (entry) {
        if (!entry.node.isConnected) return false;
        entry.apply();
        return true;
      });
    }, 1000);
  }

  // Repaints only the pieces that a ping can change — this row's dot/meta/
  // ping button, and the open detail pane's tools section if it's this same
  // server — instead of a full mcpRerender(), which would tear down and
  // rebuild the whole master-detail layout on every click and read as a
  // flicker.
  function mcpApplyPingState(name) {
    // When the list is ordered by something a ping changes, re-sort (on the
    // same page) instead of patching the row, or the order goes stale.
    if (mcpSorter.isSortedBy("status") || mcpSorter.isSortedBy("tools") || mcpSorter.isSortedBy("checked")) {
      mcpSorter.reapply();
    } else if (mcpRowSync[name]) {
      mcpRowSync[name]();
    }
    // A full pane rebuild here (discard and re-render, like mcpSelectServer
    // does) would re-seed the OAuth edit form's draft from the saved config
    // and silently strand whatever mcpPending["connection.auth"] already
    // holds from an in-progress edit — Save would then submit a value the
    // form no longer displays. mcpDetailSync.sync() only repaints the
    // pieces a ping can change (tools/playbooks, and — see
    // mcpRenderServerDetail — the OAuth pill/notice, read fresh from
    // server.oauth each call) without touching any field the admin is
    // mid-edit on.
    if (mcpDetailSync && mcpDetailSync.name === name) mcpDetailSync.sync();
  }

  // GET /mcp/tools (used by a ping) only reports reachability — oauth_status
  // is computed by GET /mcp/servers instead. A ping is a real connection
  // attempt, which per the roadmap doc ("last_error semantics") is exactly
  // when a credential can transition ready <-> needs_relogin, so a ping
  // that leaves the credential pill/notice showing the pre-ping status would
  // read as broken (e.g. still "Not logged in" right after a successful
  // `orbit mcp login` + retry). Best-effort: a failure here just leaves the
  // indicator stale until the next full refresh, same as before this existed.
  async function mcpRefreshServerOauthStatus(name) {
    try {
      var fresh = await api("GET", endpoints.mcpServers);
      var freshServer = (fresh.servers || []).find(function (s) { return s.name === name; });
      var idx = mcpData ? (mcpData.servers || []).findIndex(function (s) { return s.name === name; }) : -1;
      if (freshServer && idx !== -1) {
        mcpData.servers[idx].oauth = freshServer.oauth;
        mcpData.servers[idx].connection_status = freshServer.connection_status;
        mcpData.servers[idx].status = freshServer.status;
      }
    } catch (_err) {
      // See comment above — non-fatal.
    }
  }

  // Re-dials a single server via GET /mcp/tools?server=<name>, merging its
  // result into the shared mcpTools cache rather than replacing it — a ping
  // of one server must never blank out what's already known about the rest.
  async function mcpPingServer(name) {
    if (mcpPinging[name]) return;
    mcpPinging[name] = true;
    mcpApplyPingState(name);
    try {
      var result = await api("GET", endpoints.mcpTools + "?server=" + encodeURIComponent(name));
      if (!mcpTools) mcpTools = { available: result.available, servers: {} };
      mcpTools.available = result.available;
      mcpTools.reason = result.reason;
      if (result.available && result.servers) {
        mcpTools.servers = mcpTools.servers || {};
        Object.assign(mcpTools.servers, result.servers);
      }
      mcpLastChecked[name] = Date.now();
    } catch (err) {
      showError(err.message);
    } finally {
      await mcpRefreshServerOauthStatus(name);
      mcpPinging[name] = false;
      mcpApplyPingState(name);
    }
  }

  // The server-list response includes any schemas already discovered by the
  // live manager. Hydrate the same cache used by Ping so the Tools and
  // Playbooks sections can render immediately without a needless re-dial.
  function mcpHydrateCachedTools(data) {
    var servers = {};
    (data.servers || []).forEach(function (server) {
      if (!server.status || !Array.isArray(server.status.tools)) return;
      servers[server.name] = {
        reachable: !!server.status.reachable,
        tools: server.status.tools,
        instructions: server.status.instructions || null,
      };
    });
    if (Object.keys(servers).length) mcpTools = { available: true, servers: servers };
  }

  // A panel visit should be enough to show a server's tools and associated
  // playbooks. Only servers without an existing cached discovery are dialed;
  // this is the same endpoint/state path as the per-row ping button, so a
  // manual retry remains available without creating a competing code path.
  function mcpDiscoverMissingServers() {
    if (!mcpData || !mcpData.enabled) return;
    (mcpData.servers || []).forEach(function (server) {
      var known = mcpTools && mcpTools.servers && mcpTools.servers[server.name];
      // A server known to have no usable OAuth credential would just fail
      // predictably on every page load — the manual Ping button is still
      // available for a retry after logging in. See "Skip automatic
      // discovery/ping" in the roadmap doc.
      var oauthInfo = mcpOauthStatusInfo(server.oauth);
      var blockedByOauth = oauthInfo && oauthInfo.status !== "ready";
      if (server.enabled && !known && !mcpPinging[server.name] && !blockedByOauth) mcpPingServer(server.name);
    });
  }

  // Reflects an unsaved enable/disable of server `key` when it is the
  // currently selected entry — used for
  // display everywhere except ping eligibility, which must stay pinned to
  // the persisted value the live MCPClientManager actually has.
  function mcpPendingToggleValue(key, saved) {
    return (mcpSelected === key && mcpPending.enabled != null) ? mcpPending.enabled : saved;
  }

  // OAuth credential health is a signal independent of reachability (see
  // docs/roadmap/complete/mcp-oauth-admin-panel.md, "Two separate status fields").
  // `server.oauth` is only present for auth.type=="oauth2" servers. Returns
  // null for a non-OAuth server ("not_configured").
  function mcpOauthStatusInfo(oauth) {
    if (!oauth || !oauth.oauth_status) return null;
    var status = oauth.oauth_status;
    if (status === "ready") {
      return { status: status, label: "OAuth ready", pillClass: "ready", dotState: null, message: null };
    }
    if (status === "not_logged_in") {
      return {
        status: status, label: "Not logged in", pillClass: "not-logged-in", dotState: "not-logged-in",
        message: "Not logged in yet. Run `orbit mcp login <name>` from the CLI to connect this server.",
      };
    }
    if (status === "needs_relogin") {
      var code = oauth.last_error && oauth.last_error.code;
      var reason = code === "fingerprint_mismatch"
        ? "This server's OAuth settings changed since the last login, so the saved credential no longer applies."
        : "The saved OAuth credential was rejected — it may have expired or been revoked.";
      return {
        status: status, label: "Needs re-login", pillClass: "needs-relogin", dotState: "needs-relogin",
        message: reason + " Run `orbit mcp login <name>` from the CLI to reconnect.",
      };
    }
    return null; // not_configured
  }

  // Derives a server row's dot state / meta text / tool count / checked-at from current
  // state — used for both the initial render and mcpRowSync's repaint, so
  // the two can never drift out of sync with each other.
  function mcpServerRowStatus(server) {
    var discovery = (mcpTools && mcpTools.servers && mcpTools.servers[server.name]) || null;
    var pinging = !!mcpPinging[server.name];
    var displayEnabled = mcpPendingToggleValue(server.name, server.enabled);
    var oauthInfo = mcpOauthStatusInfo(server.oauth);
    var result;
    if (!displayEnabled) {
      result = { state: "off", meta: "Disabled", pinging: pinging, checkedAt: null };
    } else if (pinging) {
      result = { state: "checking", meta: "Pinging…", pinging: pinging, checkedAt: null };
    } else {
      var checkedAt = mcpLastChecked[server.name] || null;
      if (discovery) {
        result = discovery.reachable
          ? {
            state: "up",
            meta: "Connected",
            tools: discovery.tools.length,
            pinging: pinging,
            checkedAt: checkedAt,
          }
          : { state: "down", meta: "Unreachable", pinging: pinging, checkedAt: checkedAt };
      } else if (server.status) {
        // Nothing pinged this session yet — fall back to what the backend
        // already knows from its startup warm-up (or a previous admin
        // session), so the dot doesn't sit blank until someone clicks Ping.
        // There's no timestamp for that discovery, so checkedAt stays null.
        result = server.status.reachable
          ? {
            state: "up",
            meta: "Connected",
            tools: server.status.tool_count,
            pinging: pinging,
            checkedAt: null,
          }
          : { state: "down", meta: "Unreachable", pinging: pinging, checkedAt: null };
      } else {
        result = { state: "unknown", meta: "Not checked", pinging: pinging, checkedAt: checkedAt };
      }
    }
    // A recorded credential problem is the authoritative explanation for a
    // failure to connect — it overrides the connectivity-derived dot/meta
    // above (never the reverse), so the row never reads a bare "Unreachable"
    // when the real issue is "log in again."
    if (oauthInfo && oauthInfo.dotState && displayEnabled && !pinging) {
      result.state = oauthInfo.dotState;
      result.meta = oauthInfo.label;
    }
    result.oauth = oauthInfo;
    return result;
  }

  // Shared by the Servers and Settings tabs: fetches once, then rerenders
  // whichever of the two is still active.
  async function mcpLoadData(container) {
    container.appendChild(skeleton());
    try {
      mcpData = await api("GET", endpoints.mcpServers);
      mcpHydrateCachedTools(mcpData);
    } catch (err) {
      clear(container);
      container.appendChild(el("div", { className: "panel empty-state" },
        el("strong", null, "Could not read the MCP configuration"),
        el("p", null, err.message)
      ));
      return;
    }
    mcpRerender();
  }

  async function renderMcp(container) {
    clear(container);

    if (!mcpData) {
      await mcpLoadData(container);
      return;
    }

    // Nothing (or a since-removed server) selected: open the first server,
    // or leave the detail pane hidden when there are none.
    var servers = mcpData.servers || [];
    if (mcpSelected !== MCP_CREATE_KEY && !servers.some(function (s) { return s.name === mcpSelected; })) {
      mcpSelected = servers.length ? servers[0].name : null;
    }

    mcpListDirty = [];
    mcpDetailDirty = [];
    mcpDetailPendingRows = [];
    mcpCheckedAtNodes = [];
    mcpRowSync = {};
    mcpDetailSync = null;
    mcpSelectSync = {};
    mcpStartCheckedAtTimer();

    var layout = el("div", { className: "tab-stacked-layout" });
    container.appendChild(layout);

    var listSlot = mcpRenderList();
    layout.appendChild(listSlot);
    // `enabled` is the only pending edit the list reflects, so rebuild only
    // when it changes rather than on every keystroke. Focus lives in the
    // detail pane, so replacing the list is safe.
    var lastEnabled = mcpPending.enabled;
    mcpListDirty.push(function () {
      if (mcpPending.enabled === lastEnabled) return;
      lastEnabled = mcpPending.enabled;
      var fresh = mcpRenderList();
      layout.replaceChild(fresh, listSlot);
      listSlot = fresh;
    });

    var detail = el("div", { className: "panel mcp-detail" });
    layout.appendChild(detail);
    mcpDetailContainer = detail;
    mcpRenderDetail(detail);
    mcpDiscoverMissingServers();
  }

  async function renderMcpSettings(container) {
    clear(container);

    if (!mcpData) {
      await mcpLoadData(container);
      return;
    }

    mcpListDirty = [];
    mcpDetailDirty = [];
    mcpDetailPendingRows = [];
    mcpDetailSync = null;

    var detail = el("div", { className: "panel mcp-detail" });
    container.appendChild(detail);
    mcpRenderDefaultsDetail(detail, refreshButton("Refresh settings", function () {
      mcpData = null;
      mcpTools = null;
      mcpPending = {};
      mcpRerender();
    }));
  }

  function mcpRerender() {
    var c = document.getElementById("tab-content");
    if (!c) return;
    if (getActiveTab() === "mcp") renderMcp(c);
    else if (getActiveTab() === "mcp-settings") renderMcpSettings(c);
  }

  // Selecting a row never changes anything about the list itself (dot,
  // meta, overrides) — only which row is highlighted and what the detail
  // pane shows. Repaint just those two things instead of routing through
  // mcpRerender(), which tears down and rebuilds the whole list-detail
  // layout and reads as a flicker on every click.
  function mcpSelectServer(key) {
    if (mcpSelected === key) {
      revealDetails(mcpDetailContainer);
      return;
    }
    if (mcpHasPendingEdits()) {
      confirmAction({
        title: "Unsaved Changes",
        message: "You have unsaved changes here. Discard them?",
        confirmLabel: "Discard",
        isDanger: true,
        onConfirm: function () {
          mcpPending = {};
          mcpSelected = key;
          mcpRerender();
          revealDetails(mcpDetailContainer);
        }
      });
      return;
    }
    var previous = mcpSelected;
    mcpSelected = key;
    mcpListEnsuredFor = key;
    mcpPaginator.ensureItemVisible(function (s) { return s.name === key; });
    if (mcpSelectSync[previous]) mcpSelectSync[previous](false);
    if (mcpSelectSync[key]) mcpSelectSync[key](true);
    if (mcpDetailContainer) {
      mcpDetailSync = null;
      // Every control the outgoing detail pane registered is about to be
      // detached — drop them so mcpSyncDirty() doesn't keep invoking
      // callbacks for DOM that no longer exists.
      mcpDetailDirty = [];
      mcpDetailPendingRows = [];
      clear(mcpDetailContainer);
      mcpRenderDetail(mcpDetailContainer);
    } else {
      mcpRerender();
    }
    revealDetails(mcpDetailContainer);
  }

  // ----- Server list -----

  function mcpRenderList() {
    var panel = el("div", { className: "panel" });

    var header = el("div", { className: "panel-header-row" },
      el("h2", null, "MCP servers"),
      el("div", { className: "mcp-list-actions" },
        el("button", {
          type: "button", className: "btn btn--neutral btn--icon", "aria-label": "Add server", title: "Add server",
          onclick: function () {
            if (mcpHasPendingEdits()) {
              confirmAction({ title: "Unsaved Changes", message: "Discard changes and add a server?", confirmLabel: "Discard", isDanger: true,
                onConfirm: function () { mcpPending = {}; mcpSelected = MCP_CREATE_KEY; mcpRerender(); revealDetails(mcpDetailContainer); } });
              return;
            }
            mcpSelected = MCP_CREATE_KEY;
            mcpRerender();
            revealDetails(mcpDetailContainer);
          }
        }, mcpPlusIcon()),
        refreshButton("Refresh servers and tools", function () {
          mcpData = null;
          mcpTools = null;
          mcpPending = {};
          mcpRerender();
        })
      )
    );
    panel.appendChild(header);

    var tbody = el("tbody");

    // Sync fns for the outgoing rows are dropped so a ping for a server
    // that's no longer on screen finds nothing to repaint.
    mcpPaginator.setPageChangeHandler(function (pageServers) {
      mcpSelectSync = {};
      mcpRowSync = {};
      clear(tbody);

      if (!pageServers.length) {
        tbody.appendChild(el("tr", null, el("td", { colspan: "6", className: "muted" },
          "No servers defined. Add one to connect tools from an HTTP endpoint or local subprocess."
        )));
      }

      pageServers.forEach(function (server) {
        var status = mcpServerRowStatus(server);
        tbody.appendChild(mcpListRow({
          key: server.name,
          name: server.name,
          transport: server.transport,
          meta: status.meta,
          state: status.state,
          tools: status.tools,
          oauth: status.oauth,
          checkedAt: status.checkedAt,
          pinging: status.pinging,
          // Gate on the saved `enabled` flag, not the pending toggle: the live
          // MCPClientManager only knows about servers that are enabled on
          // disk, so a server that's disabled-but-pending-enabled (or was
          // never enabled) can't be resolved by GET /mcp/tools?server=<name>
          // yet, and would just 404.
          onPing: server.enabled ? function () { mcpPingServer(server.name); } : null,
          server: server,
        }));
      });
    });
    mcpPaginator.setData(mcpData.servers || [], true);
    if (mcpListEnsuredFor !== mcpSelected) {
      mcpListEnsuredFor = mcpSelected;
      mcpPaginator.ensureItemVisible(function (s) { return s.name === mcpSelected; });
    }

    var table = el("table", { "aria-label": "MCP servers" },
      el("thead", null, mcpSorter.headerRow([
        { label: "Name", key: "name", sortValue: function (s) { return s.name; } },
        { label: "Transport", key: "transport", sortValue: function (s) { return s.transport || ""; } },
        { label: "Status", key: "status", sortValue: function (s) { return mcpServerRowStatus(s).meta; } },
        { label: "Tools", key: "tools", sortValue: function (s) { return mcpServerRowStatus(s).tools; } },
        { label: "Last checked", key: "checked", sortValue: function (s) { return mcpServerRowStatus(s).checkedAt; } },
        { content: el("span", { className: "sr-only" }, "Actions") },
      ])),
      tbody
    );
    panel.appendChild(wrapTable(table, ["fluid", "label", "label", "status", "label", "actions"]));
    panel.appendChild(mcpPaginator.getControlsEl());
    return panel;
  }

  function mcpListRow(opts) {
    var isSelected = mcpSelected === opts.key;
    var dot = el("span", {
      className: "mcp-dot mcp-dot--" + opts.state,
      "aria-hidden": "true",
    });
    var metaTextSpan = el("span", null, opts.meta);
    var statusParts = [dot, metaTextSpan];
    // A credential problem already took over the dot/meta text above (see
    // mcpServerRowStatus) — only add a badge here for the "ready" case,
    // which otherwise has no visible sign this is an OAuth-authenticated
    // server rather than a plain static-header one.
    if (opts.oauth && opts.oauth.status === "ready") {
      statusParts.push(el("span", { className: "mcp-oauth-pill mcp-oauth-pill--ready" }, "OAuth"));
    }

    var toolsCell = el("td", null, opts.tools != null ? String(opts.tools) : "—");
    // Always create the checked-at span, even with no timestamp yet, so a
    // ping completing later can reveal it via setTs() rather than needing
    // to splice a new node into an already-rendered cell.
    var checkedAtCtl = mcpCheckedAtSpan(opts.checkedAt || null);

    var pingBtn = null;
    var pingIcon = null;
    var actionsCell = el("td", null);
    if (opts.onPing) {
      pingIcon = mcpPingIcon(opts.pinging);
      pingBtn = el("button", {
        type: "button",
        className: "mcp-list-ping" + (opts.pinging ? " is-pinging" : ""),
        "aria-label": "Ping " + opts.name,
        title: "Ping " + opts.name,
      }, pingIcon);
      pingBtn.disabled = !!opts.pinging;
      pingBtn.addEventListener("click", function (e) {
        e.stopPropagation();
        opts.onPing();
      });
      actionsCell.appendChild(pingBtn);
    }

    var tr = el("tr", {
      className: "selectable-row" + (isSelected ? " selected-row" : ""),
      tabindex: "0",
      "aria-selected": String(isSelected),
    },
      el("td", null, el("span", { className: "mcp-name-cell" },
        el("code", { className: "plain-code" }, opts.name))),
      el("td", null, opts.transport ? el("span", { className: "mcp-transport" }, opts.transport) : "—"),
      el("td", null, el("span", { className: "mcp-status-cell" }, statusParts)),
      toolsCell,
      el("td", null, checkedAtCtl.node),
      actionsCell
    );

    tr.addEventListener("click", function () {
      mcpSelectServer(opts.key);
    });
    tr.addEventListener("keydown", function (e) {
      // Leave Enter/Space on the ping button to the button itself.
      if (e.target !== tr) return;
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        tr.click();
      }
    });

    // Repaint just this row's selected styling when another row is picked —
    // see mcpSelectServer.
    mcpSelectSync[opts.key] = function (selected) {
      tr.classList.toggle("selected-row", selected);
      tr.setAttribute("aria-selected", String(selected));
    };

    // Repaint just this row on a ping, in place — see mcpApplyPingState.
    if (opts.server) {
      mcpRowSync[opts.key] = function () {
        var status = mcpServerRowStatus(opts.server);
        dot.className = "mcp-dot mcp-dot--" + status.state;
        metaTextSpan.textContent = status.meta;
        toolsCell.textContent = status.tools != null ? String(status.tools) : "—";
        checkedAtCtl.setTs(status.checkedAt);
        if (pingBtn) {
          pingBtn.disabled = !!status.pinging;
          pingBtn.classList.toggle("is-pinging", !!status.pinging);
        }
        if (pingIcon) pingIcon.classList.toggle("is-spinning", !!status.pinging);
      };
    }
    return tr;
  }

  // ----- Detail -----

  function mcpRenderDetail(detail) {
    detail.hidden = false;
    if (mcpSelected === MCP_CREATE_KEY) {
      mcpRenderCreateDetail(detail);
      return;
    }
    var server = (mcpData.servers || []).filter(function (s) {
      return s.name === mcpSelected;
    })[0];
    if (!server) {
      detail.hidden = true;
      return;
    }
    mcpRenderServerDetail(detail, server);
  }

  function mcpRenderCreateDetail(detail) {
    var draft = {
      name: "", transport: "http", url: "", headers: {}, command: "", args: [], env: {},
      authMode: "none",
      auth: { scopes: [], client_id: "", client_secret: "", clearSecret: false, redirect_port: String(MCP_AUTH_DEFAULT_REDIRECT_PORT) },
    };
    var mapEditor = null;
    function render() {
      // Reset on every render — a stale reference to a now-hidden/detached
      // editor (e.g. the headers editor after switching to OAuth) must never
      // be consulted for commitPending()/pendingKey() at Create time.
      mapEditor = null;
      clear(detail);
      detail.appendChild(el("div", { className: "mcp-detail-head" },
        el("div", { className: "mcp-detail-title" }, el("h2", null, "Add MCP server"),
          el("p", { className: "muted" }, "New servers are enabled and checked for tools immediately."))
      ));
      var ledger = el("div", { className: "mcp-ledger" });
      var nameRow = mcpConnectionRow("Name", "Unique lowercase identifier", draft.name, function (next) { draft.name = next; },
        { maxLength: 64, autocomplete: "off" });
      ledger.appendChild(nameRow);
      var transport = createSelect({
        className: "mcp-text",
        ariaLabel: "Transport",
        // stdio servers run a command on the host, so only admins may create
        // them (GHSA-w4cx-pc8q-3cf3).
        options: [{ value: "http", label: "Streamable HTTP" }].concat(
          isAdmin() ? [{ value: "stdio", label: "Subprocess (stdio)" }] : []
        ),
        value: draft.transport
      });
      transport.addEventListener("change", function () { draft.transport = transport.value; render(); });
      ledger.appendChild(el("div", { className: "mcp-setting-row mcp-connection-row" },
        mcpSettingCopy("Transport", "How ORBIT connects to this server"),
        el("span", { className: "mcp-setting-control" }, transport)
      ));
      // A successful Test connection is required before Create is enabled
      // for a static-header http server — set below, once testCtl exists —
      // so an unreachable URL can no longer be saved unchecked. stdio has no
      // equivalent ad-hoc test (it would mean spawning an arbitrary local
      // subprocess from this request rather than dialing a URL), and an
      // OAuth server can't be tested until after a CLI login exists, so both
      // are exempt from the gate.
      var testCtl = null;
      var syncCreateBtn = function () {}; // replaced once createBtn exists below
      if (draft.transport === "http") {
        ledger.appendChild(mcpUrlRow("URL", "Streamable HTTP endpoint", draft.url, function (next) {
          draft.url = next;
          if (testCtl) testCtl.onFieldEdited();
          syncCreateBtn();
        }, { maxLength: MCP_CONNECTION_URL_MAX_LENGTH, validate: mcpEndpointUrlError }));

        ledger.appendChild(el("div", { className: "mcp-setting-row mcp-connection-row" },
          mcpSettingCopy("Authentication", "How ORBIT authenticates to this server"),
          el("span", { className: "mcp-setting-control" },
            mcpAuthModeToggle(draft.authMode, function (next) { draft.authMode = next; render(); }))
        ));

        if (draft.authMode === "oauth2") {
          ledger.appendChild(mcpOauthFieldsEditor(draft.auth, false, function () { syncCreateBtn(); }));
        } else {
          mapEditor = mcpKeyValueRows("Headers", "HTTP headers; declare ${VAR} values in .env or export them before use", draft.headers, function (next) {
            draft.headers = next;
            if (testCtl) testCtl.onFieldEdited();
            syncCreateBtn();
          }, Object.assign({ keyMaxLength: MCP_CONNECTION_HEADER_KEY_MAX_LENGTH, valueMaxLength: MCP_CONNECTION_HEADER_VALUE_MAX_LENGTH, maxEntries: MCP_CONNECTION_HEADER_MAX_ENTRIES }, MCP_HEADER_NAME_OPTS));
          ledger.appendChild(mapEditor);
          testCtl = mcpTestConnectionButton(
            function () { return draft.url; },
            function () { return draft.headers; },
            function () { syncCreateBtn(); },
            // A new server has no override yet, so it dials with the default.
            function () { return mcpData.defaults.protocol; },
            mapEditor
          );
          ledger.appendChild(testCtl.row);
        }
      } else {
        ledger.appendChild(mcpConnectionRow("Command", "Executable launched for this server", draft.command, function (next) { draft.command = next; }, { maxLength: MCP_CONNECTION_COMMAND_MAX_LENGTH }));
        ledger.appendChild(mcpArgsTextEditor("Args", "One argument per line", draft.args, function (next) { draft.args = next; }, { argMaxLength: MCP_CONNECTION_ARG_MAX_LENGTH, maxCount: MCP_CONNECTION_ARGS_MAX_COUNT }));
        mapEditor = mcpKeyValueRows("Env", "Environment variables passed to the server process", draft.env, function (next) { draft.env = next; },
          Object.assign({ keyMaxLength: MCP_CONNECTION_ENV_KEY_MAX_LENGTH, valueMaxLength: MCP_CONNECTION_ENV_VALUE_MAX_LENGTH, maxEntries: MCP_CONNECTION_ENV_MAX_ENTRIES }, MCP_ENV_NAME_OPTS));
        ledger.appendChild(mapEditor);
      }
      detail.appendChild(ledger);
      var createBtn = el("button", { type: "button", className: "btn btn--primary" }, "Create server");
      syncCreateBtn = function () {
        var needsTest = draft.transport === "http" && draft.authMode === "none" && !(testCtl && testCtl.isVerified());
        createBtn.disabled = needsTest;
        createBtn.title = needsTest ? "Run Test connection successfully first." : "";
      };
      syncCreateBtn();
      createBtn.addEventListener("click", function () {
        withButton(createBtn, async function () {
          if (!/^[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?$/.test(draft.name)) {
            throw new Error("Name must be a 1–64 character lowercase slug.");
          }
          var pendingRowError = mapEditor && mapEditor.commitPendingError();
          if (pendingRowError) throw new Error(pendingRowError);
          var connection;
          if (draft.transport === "http") {
            var error = mcpEndpointUrlError(draft.url);
            if (error) throw new Error(error);
            if (draft.authMode === "oauth2") {
              var authError = mcpOauthDraftError(draft.auth);
              if (authError) throw new Error(authError);
              connection = { url: draft.url, headers: {}, auth: mcpBuildOauthPayload(draft.auth) };
            } else {
              if (!testCtl.isVerified()) throw new Error("Run Test connection successfully before creating this server.");
              connection = { url: draft.url, headers: draft.headers };
            }
          } else {
            connection = { command: draft.command, args: draft.args, env: draft.env };
          }
          var res = await api("POST", endpoints.mcpServers, { name: draft.name, transport: draft.transport, connection: connection });
          mcpSelected = draft.name;
          mcpData = null;
          mcpTools = null;
          showStatus(res.message || "Server created.");
          mcpRerender();
        });
      });
      detail.appendChild(el("div", { className: "mcp-save-row" },
        el("button", { type: "button", className: "btn btn--neutral", onclick: function () { mcpSelected = null; mcpRerender(); } }, "Cancel"),
        createBtn
      ));
    }
    render();
  }

  // `isBlocked`, when given, returns a non-empty reason string to keep Save
  // disabled even though there are pending edits (e.g. an unverified http
  // connection change) or a falsy value to allow it through as usual.
  function mcpSaveRow(onSave, isBlocked) {
    var saveBtn = el("button", { type: "button", className: "btn btn--primary" }, "Save changes");
    function sync() {
      var reason = isBlocked && isBlocked();
      saveBtn.disabled = !mcpHasPendingEdits() || !!reason;
      saveBtn.title = reason || "";
    }
    sync();
    mcpDetailDirty.push(sync);
    saveBtn.addEventListener("click", function () {
      withButton(saveBtn, onSave);
    });
    var row = el("div", { className: "mcp-save-row" }, saveBtn);
    return row;
  }

  function mcpRenderDefaultsDetail(detail, refreshBtn) {
    var head = el("div", { className: "mcp-detail-head" },
      el("div", { className: "mcp-detail-title" },
        el("h2", null, "Defaults"),
        el("p", { className: "muted" },
          "Manage global loop budgets and the defaults inherited by each server."
        )
      ),
      refreshBtn || null,
      mcpToggle({
        on: mcpPending.enabled != null ? mcpPending.enabled : mcpData.enabled,
        label: "MCP tool calling",
        onChange: function (next) {
          if (next === mcpData.enabled) delete mcpPending.enabled;
          else mcpPending.enabled = next;
          mcpSyncDirty();
          showStatus("MCP tool calling " + (next ? "enabled" : "disabled") + ". Save changes to apply it.");
        }
      })
    );
    detail.appendChild(head);

    if (!mcpData.enabled) {
      detail.appendChild(el("div", { className: "mcp-notice" },
        "MCP tool calling is off. No server is contacted and no tools reach the model."
      ));
    }

    var ledger = el("div", { className: "mcp-ledger" });
    (mcpData.global_settings || []).concat(mcpData.settings || []).forEach(function (spec, index) {
      if (index === 0 || index === (mcpData.global_settings || []).length) {
        detail.appendChild(el("h3", null, spec.global_only ? "Global loop budgets" : "Default settings"));
        if (spec.global_only) {
          detail.appendChild(el("p", { className: "muted" },
            "Apply to explicit and opportunistic tool loops. Checked before each round; active work and final synthesis may exceed these soft limits. Stalled calls are not interrupted."
          ));
        }
        ledger = el("div", { className: "mcp-ledger" });
        detail.appendChild(ledger);
      }
      var saved = mcpData.defaults[spec.key];
      function currentValue() {
        return Object.prototype.hasOwnProperty.call(mcpPending, spec.key) ? mcpPending[spec.key] : saved;
      }
      var row = mcpSettingRow(spec, {
        value: currentValue(),
        isDefaults: true,
        inheritedValue: saved,
        isOverridden: function () { return false; },
        currentValue: currentValue,
        onChange: function (next) {
          if (next === saved) delete mcpPending[spec.key];
          else mcpPending[spec.key] = next;
          mcpSyncDirty();
        }
      });
      mcpDetailDirty.push(row.sync);
      ledger.appendChild(row);
    });

    detail.appendChild(mcpSaveRow(async function () {
      var invalid = detail.querySelector("input:invalid");
      if (invalid) { invalid.reportValidity(); return; }
      var body = { settings: {} };
      Object.keys(mcpPending).forEach(function (key) {
        if (key === "enabled") body.enabled = mcpPending[key];
        else body.settings[key] = mcpPending[key];
      });
      var res = await api("PATCH", endpoints.mcpDefaults, body);
      mcpPending = {};
      mcpData = null;
      mcpTools = null;
      showStatus(res.message || "Defaults saved.");
      mcpRerender();
    }));
  }

  function mcpRenderServerDetail(detail, server) {
    var enabled = mcpPending.enabled != null ? mcpPending.enabled : server.enabled;
    // Assigned below, http transport only — referenced (via the `testCtl &&`
    // guards) both there and in the Save gate near the bottom of this
    // function, which needs the outer, function-scoped `var` in reach. The
    // auth-mode toggle rebuilds the connection ledger in place (see
    // buildConnLedger below), so these are plain assignment targets there,
    // not redeclared, to stay reachable from the Save handler afterwards.
    var testCtl = null;
    var urlRow = null;
    var headersRow = null;
    // Read fresh from server.oauth on every call rather than cached once —
    // a ping can update server.oauth in place (mcpRefreshServerOauthStatus)
    // without touching any pending edit, so re-deriving this is always safe
    // and never needs to re-seed the OAuth form's draft from it.
    function currentOauthInfo() { return mcpOauthStatusInfo(server.oauth); }

    var oauthPill = el("span", { className: "mcp-oauth-pill", style: "display:none" });
    function syncOauthPill() {
      var info = currentOauthInfo();
      if (info) {
        oauthPill.className = "mcp-oauth-pill mcp-oauth-pill--" + info.pillClass;
        oauthPill.textContent = info.label;
        oauthPill.style.display = "";
      } else {
        oauthPill.style.display = "none";
        oauthPill.textContent = "";
      }
    }
    syncOauthPill();

    var head = el("div", { className: "mcp-detail-head" },
      el("div", { className: "mcp-detail-title" },
        el("h2", { className: "mcp-server-name" }, server.name),
        el("p", { className: "muted" },
          MCP_TRANSPORT_LABELS[server.transport] || server.transport,
          oauthPill
        )
      ),
      el("div", { className: "mcp-detail-actions" },
        mcpToggle({
          on: enabled,
          label: "Server " + server.name,
          onChange: function (next) {
            if (next === server.enabled) delete mcpPending.enabled;
            else mcpPending.enabled = next;
            mcpSyncDirty();
            showStatus("Server " + server.name + " " + (next ? "enabled" : "disabled") + ". Save changes to apply it.");
          }
        }),
        el("button", {
          type: "button", className: "btn danger", onclick: function () {
            confirmAction({
              title: "Remove MCP Server",
              message: "Remove '" + server.name + "' and its available tools? This deletes its configuration immediately. Environment variables and the external server are not changed.",
              confirmLabel: "Remove server",
              loadingLabel: "Removing…",
              isDanger: true,
              onConfirm: async function () {
                var res = await api("DELETE", endpoints.mcpServers + "/" + encodeURIComponent(server.name));
                mcpPending = {};
                mcpSelected = null;
                mcpData = null;
                mcpTools = null;
                showStatus(res.message || "Server removed.");
                mcpRerender();
              }
            });
          }
        }, "Remove server")
      )
    );
    detail.appendChild(head);

    // Precedence rule from the roadmap doc: a recorded credential problem is
    // the authoritative explanation for a connection failure, so it's
    // surfaced once, prominently, rather than left to compete with (or be
    // contradicted by) a generic "unreachable" message further down. A
    // fixed slot (rather than a one-shot conditional append) lets a ping
    // refresh this without rebuilding the pane — see syncOauthPill above.
    var oauthNoticeSlot = el("div", null);
    detail.appendChild(oauthNoticeSlot);
    function syncOauthNotice() {
      clear(oauthNoticeSlot);
      var info = currentOauthInfo();
      if (info && info.status !== "ready") oauthNoticeSlot.appendChild(mcpOauthNotice(info));
    }
    syncOauthNotice();

    if (server.connection) {
      detail.appendChild(el("h3", null, "Connection"));
      var connLedger = el("div", { className: "mcp-ledger" });

      if (server.transport === "stdio" && !isAdmin()) {
        // Changing what a stdio server runs is admin-only on the server
        // (GHSA-w4cx-pc8q-3cf3): show it read-only so the operator's other
        // edits (enabled, settings) still save.
        var stdioConn = server.connection;
        [
          ["Command", "Executable launched for this server", stdioConn.command || ""],
          ["Args", "One argument per line", (stdioConn.args || []).join("\n")],
          ["Env", "Environment variables passed to the server process", Object.keys(stdioConn.env || {}).join("\n")],
        ].forEach(function (row) {
          connLedger.appendChild(el("div", { className: "mcp-setting-row mcp-connection-row" },
            mcpSettingCopy(row[0], row[1]),
            el("span", { className: "mcp-setting-control" }, el("code", { style: "white-space:pre-wrap" }, row[2] || "—"))
          ));
        });
        connLedger.appendChild(el("p", { className: "muted" },
          "Read-only. Changing a subprocess server's command, args, or environment requires the admin role."));
      } else if (server.transport === "stdio") {
        var commandRow = mcpConnectionRow(
          "Command",
          "Executable launched for this server",
          Object.prototype.hasOwnProperty.call(mcpPending, "connection.command")
            ? mcpPending["connection.command"] : server.connection.command,
          function (next) {
            if (next === server.connection.command) delete mcpPending["connection.command"];
            else mcpPending["connection.command"] = next;
            mcpSyncDirty();
          },
          { maxLength: MCP_CONNECTION_COMMAND_MAX_LENGTH }
        );
        connLedger.appendChild(commandRow);
        mcpDetailDirty.push(function () {
          commandRow.sync(Object.prototype.hasOwnProperty.call(mcpPending, "connection.command"));
        });

        var argsRow = mcpArgsTextEditor(
          "Args",
          "One argument per line",
          Object.prototype.hasOwnProperty.call(mcpPending, "connection.args")
            ? mcpPending["connection.args"] : server.connection.args,
          function (next) { mcpPending["connection.args"] = next; mcpSyncDirty(); },
          {
            argMaxLength: MCP_CONNECTION_ARG_MAX_LENGTH,
            maxCount: MCP_CONNECTION_ARGS_MAX_COUNT,
          }
        );
        connLedger.appendChild(argsRow);

        var envRow = mcpKeyValueRows(
          "Env",
          "Environment variables passed to the server process",
          Object.prototype.hasOwnProperty.call(mcpPending, "connection.env")
            ? mcpPending["connection.env"] : server.connection.env,
          function (next) { mcpPending["connection.env"] = next; mcpSyncDirty(); },
          Object.assign({
            keyMaxLength: MCP_CONNECTION_ENV_KEY_MAX_LENGTH,
            valueMaxLength: MCP_CONNECTION_ENV_VALUE_MAX_LENGTH,
            maxEntries: MCP_CONNECTION_ENV_MAX_ENTRIES,
            onDirty: mcpSyncDirty,
          }, MCP_ENV_NAME_OPTS)
        );
        connLedger.appendChild(envRow);
        mcpDetailPendingRows.push(envRow.hasPendingRow);
      } else {
        // Authentication is a mutually-exclusive mode, not a per-field edit:
        // "none" means the Headers editor below (static bearer tokens etc.),
        // "oauth2" means the fields from mcpOauthFieldsEditor instead. Both
        // directions send `connection.headers` and `connection.auth` in the
        // same PATCH as each other — never two separate requests — so there
        // is no window where the saved entry has neither (see "Atomic mode
        // switching" in the roadmap doc).
        var authSavedMode = (server.connection.auth && server.connection.auth.type === "oauth2") ? "oauth2" : "none";
        var authMode = Object.prototype.hasOwnProperty.call(mcpPending, "connection.auth")
          ? (mcpPending["connection.auth"] && mcpPending["connection.auth"].type === "oauth2" ? "oauth2" : "none")
          : authSavedMode;
        var existingAuth = server.connection.auth || {};
        var authDraft = {
          scopes: (existingAuth.scopes || []).slice(),
          client_id: existingAuth.client_id || "",
          client_secret: "",
          clearSecret: false,
          redirect_port: String(existingAuth.redirect_port || MCP_AUTH_DEFAULT_REDIRECT_PORT),
        };
        var clientSecretSet = !!existingAuth.client_secret_set;

        // A rebuild (switching auth mode) replaces urlRow/headersRow/testCtl
        // with fresh instances — these two indirection layers let the one
        // listener registered with mcpDetailDirty/mcpDetailPendingRows always
        // reach the *current* instance instead of a stale, detached one.
        var connDirtySync = function () {};
        mcpDetailDirty.push(function () { connDirtySync(); });
        var connPendingRowChecker = function () { return false; };
        mcpDetailPendingRows.push(function () { return connPendingRowChecker(); });

        var buildConnLedger = function () {
          clear(connLedger);
          urlRow = mcpUrlRow(
            "URL",
            "Streamable HTTP endpoint",
            Object.prototype.hasOwnProperty.call(mcpPending, "connection.url")
              ? mcpPending["connection.url"] : server.connection.url,
            function (next) {
              if (next === server.connection.url) delete mcpPending["connection.url"];
              else mcpPending["connection.url"] = next;
              if (testCtl) testCtl.onFieldEdited();
              mcpSyncDirty();
            },
            { maxLength: MCP_CONNECTION_URL_MAX_LENGTH, validate: mcpEndpointUrlError }
          );
          connLedger.appendChild(urlRow);
          connDirtySync = function () {
            urlRow.sync(Object.prototype.hasOwnProperty.call(mcpPending, "connection.url"));
          };

          connLedger.appendChild(el("div", { className: "mcp-setting-row mcp-connection-row" },
            mcpSettingCopy("Authentication", "How ORBIT authenticates to this server"),
            el("span", { className: "mcp-setting-control" },
              mcpAuthModeToggle(authMode, mcpPickAuthMode))
          ));

          if (authMode === "oauth2") {
            headersRow = null;
            testCtl = null;
            connPendingRowChecker = function () { return false; };
            connLedger.appendChild(mcpOauthFieldsEditor(authDraft, clientSecretSet, function () {
              mcpPending["connection.auth"] = mcpBuildOauthPayload(authDraft);
              mcpSyncDirty();
            }));
          } else {
            // headers is http-only: the stdio transport never reads it (see
            // MCPClientManager._open_session), so it isn't editable there.
            headersRow = mcpKeyValueRows(
              "Headers",
              "HTTP headers; declare ${VAR} values in .env or export them before use",
              Object.prototype.hasOwnProperty.call(mcpPending, "connection.headers")
                ? mcpPending["connection.headers"] : server.connection.headers,
              function (next) {
                mcpPending["connection.headers"] = next;
                if (testCtl) testCtl.onFieldEdited();
                mcpSyncDirty();
              },
              Object.assign({
                keyMaxLength: MCP_CONNECTION_HEADER_KEY_MAX_LENGTH,
                valueMaxLength: MCP_CONNECTION_HEADER_VALUE_MAX_LENGTH,
                maxEntries: MCP_CONNECTION_HEADER_MAX_ENTRIES,
                onDirty: mcpSyncDirty,
              }, MCP_HEADER_NAME_OPTS)
            );
            connLedger.appendChild(headersRow);
            connPendingRowChecker = headersRow.hasPendingRow;

            // A saved-but-unreachable URL is exactly what this gate exists to
            // prevent — see mcpSaveRow's isBlocked below, which requires
            // testCtl.isVerified() before a pending connection.url/headers
            // edit can be saved.
            testCtl = mcpTestConnectionButton(
              function () {
                return Object.prototype.hasOwnProperty.call(mcpPending, "connection.url")
                  ? mcpPending["connection.url"] : server.connection.url;
              },
              function () {
                return Object.prototype.hasOwnProperty.call(mcpPending, "connection.headers")
                  ? mcpPending["connection.headers"] : server.connection.headers;
              },
              mcpSyncDirty,
              // The mode the server will dial with once saved: a pending
              // edit (null = revert to the default) or the saved value.
              function () {
                if (!Object.prototype.hasOwnProperty.call(mcpPending, "protocol")) return server.effective.protocol;
                return mcpPending.protocol === null ? mcpData.defaults.protocol : mcpPending.protocol;
              },
              function () { return headersRow; }
            );
            connLedger.appendChild(testCtl.row);
          }
          mcpSyncDirty();
        };

        var mcpPickAuthMode = function (next) {
          if (next === authMode) return;
          if (next === "none" && authSavedMode === "oauth2") {
            confirmAction({
              title: "Switch to static headers",
              message: "Switching away from OAuth will permanently delete the stored credentials for this server. Switching back to OAuth later will require logging in again.",
              confirmLabel: "Switch anyway",
              isDanger: true,
              onConfirm: function () {
                authMode = "none";
                mcpPending["connection.auth"] = null;
                if (!Object.prototype.hasOwnProperty.call(mcpPending, "connection.headers")) {
                  mcpPending["connection.headers"] = server.connection.headers || {};
                }
                buildConnLedger();
              }
            });
            return;
          }
          authMode = next;
          if (authMode === "oauth2") {
            mcpPending["connection.headers"] = {};
            mcpPending["connection.auth"] = mcpBuildOauthPayload(authDraft);
          } else {
            // Reverting a not-yet-saved pick back to the mode already on
            // disk: the headers editor was hidden the whole time this was
            // pending, so `connection.headers` can only hold the `{}`
            // placeholder set above, never a real edit — safe to drop both
            // and land back on a clean, undirtied state.
            delete mcpPending["connection.auth"];
            delete mcpPending["connection.headers"];
          }
          buildConnLedger();
        };

        buildConnLedger();
      }

      detail.appendChild(connLedger);
    } else if (server.endpoint) {
      detail.appendChild(el("p", { className: "mcp-endpoint" }, server.endpoint));
    }

    // ----- Tools -----
    // Pinging is scoped to this one server (GET /mcp/tools?server=<name>) so
    // checking it never re-dials, or disturbs the known status of, every
    // other configured server. The checked-at span, ping button and tools
    // list below are built once and repainted in place by mcpDetailSync, so
    // a ping only ever touches this section — never the whole detail pane.
    var toolsCheckedAtCtl = mcpCheckedAtSpan(mcpLastChecked[server.name] || null, "mcp-last-checked");
    var toolsPingIcon = mcpPingIcon(!!mcpPinging[server.name]);
    var toolsPingLabel = el("span", null, mcpPinging[server.name] ? "Pinging…" : "Ping server");
    var toolsPingBtn = el("button", {
      type: "button",
      className: "btn btn--neutral mcp-ping-btn",
    }, toolsPingIcon, toolsPingLabel);
    toolsPingBtn.addEventListener("click", function () { mcpPingServer(server.name); });

    // Gate on the saved `enabled` flag, not the pending toggle — see the
    // matching comment in mcpRenderList. A newly-enabled-but-unsaved server
    // isn't in the live manager yet, so pinging it would just 404.
    //
    // Also gate on unsaved connection.* edits: this button re-dials the
    // server via the LIVE manager, which only knows the config on disk —
    // it has no idea a URL/headers/command/args/env field has been retyped
    // in the form above and not saved yet. Pinging while such an edit is
    // pending would silently report the *old* saved endpoint's reachability
    // (e.g. still-green against a since-abandoned remote server) while
    // looking, to the user, like it just tested what they typed. Use "Test
    // connection" above for that instead.
    function mcpHasPendingConnectionEdit() {
      return Object.keys(mcpPending).some(function (key) { return key.indexOf("connection.") === 0; });
    }
    function syncToolsHeader() {
      var pinging = !!mcpPinging[server.name];
      var pendingConnectionEdit = mcpHasPendingConnectionEdit();
      var canPing = server.enabled && !pendingConnectionEdit;
      toolsCheckedAtCtl.setTs(mcpLastChecked[server.name] || null);
      toolsPingIcon.classList.toggle("is-spinning", pinging);
      toolsPingLabel.textContent = pinging ? "Pinging…" : "Ping server";
      toolsPingBtn.disabled = pinging || !canPing;
      toolsPingBtn.title = !server.enabled
        ? "Save this server as enabled before pinging it."
        : pendingConnectionEdit
          ? "Save your connection changes first — Ping checks the saved server, not this unsaved edit. Use Test connection above to check what you've typed."
          : "";
    }
    syncToolsHeader();
    mcpDetailDirty.push(syncToolsHeader);

    var toolsHeader = el("div", { className: "panel-header-row mcp-tools-header" },
      el("h3", null, "Tools"),
      el("div", { className: "mcp-tools-header-actions" }, toolsCheckedAtCtl.node, toolsPingBtn)
    );
    detail.appendChild(toolsHeader);

    var toolsBody = el("div", { className: "mcp-tools-body" });
    function syncToolsBody() {
      clear(toolsBody);
      var stillEnabled = mcpPending.enabled != null ? mcpPending.enabled : server.enabled;
      toolsBody.appendChild(mcpRenderTools(server, stillEnabled, currentOauthInfo()));
    }
    syncToolsBody();
    detail.appendChild(toolsBody);

    // ----- Playbooks (read-only) -----
    // Tool skills (docs/roadmap/mcp-tool-skills.md, "Tool Skills" tab) are
    // bound to namespaced tool names via an mcp_tools glob, independently of
    // this server's own definition. This is a read-only cross-reference so
    // an author can see, from the server side, which playbooks already cover
    // its tools — editing happens on the Skills tab, not here.
    var playbooksBody = el("div", { className: "mcp-tools-body" });
    detail.appendChild(el("h3", null, "Playbooks"));
    detail.appendChild(playbooksBody);
    syncPlaybooks(server, playbooksBody);

    mcpDetailSync = {
      name: server.name,
      sync: function () { syncOauthPill(); syncOauthNotice(); syncToolsHeader(); syncToolsBody(); syncPlaybooks(server, playbooksBody); },
    };

    // ----- Settings ledger -----
    // Name the override count up front, so the accent bar on individual rows
    // is explained on arrival rather than only by the provenance text sitting
    // at the far right of each row.
    var specs = mcpData.settings || [];
    var summary = el("span", { className: "mcp-settings-summary" });
    function syncSummary() {
      var n = specs.filter(function (spec) {
        return Object.prototype.hasOwnProperty.call(mcpPending, spec.key)
          ? mcpPending[spec.key] !== null
          : Object.prototype.hasOwnProperty.call(server.overrides, spec.key);
      }).length;
      summary.classList.toggle("has-overrides", n > 0);
      summary.textContent = n
        ? n + " of " + specs.length + (n === 1 ? " overrides" : " override") + " the defaults"
        : "All inherited from the defaults";
    }
    syncSummary();
    mcpDetailDirty.push(syncSummary);

    // A first-time visitor has no way to know the left-edge accent means
    // "overridden" — the row's own title only surfaces on hover. Spell it
    // out once here instead of repeating an "override" label on every row.
    var overrideLegend = el("span", {
      className: "mcp-override-legend",
      tabIndex: "0",
      "aria-label": "Blue marks a setting that overrides the default",
      title: "Blue marks a setting that overrides the default",
    }, el("span", { className: "mcp-override-legend-swatch", "aria-hidden": "true" }), "= overrides default");

    detail.appendChild(el("div", { className: "panel-header-row mcp-settings-header" },
      el("h3", null, "Settings"),
      el("div", { className: "mcp-settings-header-meta" }, overrideLegend, summary)
    ));

    var ledger = el("div", { className: "mcp-ledger" });
    (mcpData.settings || []).forEach(function (spec) {
      var hasOverride = Object.prototype.hasOwnProperty.call(server.overrides, spec.key);
      var inherited = mcpData.defaults[spec.key];

      // A pending null means "revert to inherited", so provenance follows the
      // pending edit rather than what is currently on disk.
      function isOverridden() {
        return Object.prototype.hasOwnProperty.call(mcpPending, spec.key)
          ? mcpPending[spec.key] !== null
          : hasOverride;
      }
      function currentValue() {
        if (!Object.prototype.hasOwnProperty.call(mcpPending, spec.key)) {
          return server.effective[spec.key];
        }
        return mcpPending[spec.key] === null ? inherited : mcpPending[spec.key];
      }

      var row = mcpSettingRow(spec, {
        value: currentValue(),
        inheritedValue: inherited,
        isOverridden: isOverridden,
        currentValue: currentValue,
        onChange: function (next) {
          // Only a value that differs from what is on disk is worth saving:
          // typing a changed number back to its original clears the edit and
          // disables Save again.
          var saved = hasOverride ? server.overrides[spec.key] : inherited;
          if (next === saved) delete mcpPending[spec.key];
          else mcpPending[spec.key] = next;
          mcpSyncDirty();
        },
        onRevert: function () {
          // Deleting a stored override is itself a change; dropping a pending
          // one merely restores what is already saved.
          if (hasOverride) mcpPending[spec.key] = null;
          else delete mcpPending[spec.key];
        }
      });
      mcpDetailDirty.push(row.sync);
      ledger.appendChild(row);
    });
    detail.appendChild(ledger);

    detail.appendChild(mcpSaveRow(async function () {
      // A key/value pair typed into the add-row but never committed with its
      // "+" button never reaches onChange, so mcpPending — and therefore
      // Save — never sees it. Commit it here too, matching the "Add MCP
      // server" flow, so a forgotten "+" click doesn't strand the edit.
      var mapEditor = server.transport === "stdio" ? envRow : (server.transport === "http" && authMode === "none" ? headersRow : null);
      var pendingRowError = mapEditor && mapEditor.commitPendingError();
      if (pendingRowError) { showError(pendingRowError); return; }
      var body = { settings: {}, connection: {} };
      var CONNECTION_FIELDS = ["url", "command", "args", "env", "headers", "auth"];
      Object.keys(mcpPending).forEach(function (key) {
        if (key === "enabled") { body.enabled = mcpPending[key]; return; }
        var connField = CONNECTION_FIELDS.find(function (f) { return key === "connection." + f; });
        if (connField) { body.connection[connField] = mcpPending[key]; return; }
        body.settings[key] = mcpPending[key];
      });
      if (body.connection.url != null) {
        var urlError = mcpEndpointUrlError(body.connection.url);
        if (urlError) { showError(urlError); return; }
      }
      // The Test connection gate only applies to the static-headers path —
      // an OAuth server can't be ad-hoc tested until after a CLI login (see
      // mcpOauthFieldsEditor's own notice), so switching into or editing
      // within that mode never requires it.
      var resultingAuthMode = server.transport === "http" ? authMode : "none";
      if (resultingAuthMode === "none" && (body.connection.url != null || body.connection.headers != null) && !(testCtl && testCtl.isVerified())) {
        showError("Run Test connection successfully before saving your connection changes.");
        return;
      }
      if (resultingAuthMode === "oauth2" && body.connection.auth) {
        var authError = mcpOauthDraftError(authDraft);
        if (authError) { showError(authError); return; }
      }
      if (!Object.keys(body.connection).length) delete body.connection;
      var res = await api(
        "PATCH",
        endpoints.mcpServers + "/" + encodeURIComponent(server.name),
        body
      );
      mcpPending = {};
      mcpData = null;
      mcpTools = null;
      showStatus(res.message || "Saved.");
      mcpRerender();
    }, function () {
      if (server.transport !== "http" || authMode !== "none") return null;
      var pendingConnectionEdit = Object.prototype.hasOwnProperty.call(mcpPending, "connection.url")
        || Object.prototype.hasOwnProperty.call(mcpPending, "connection.headers");
      if (!pendingConnectionEdit || (testCtl && testCtl.isVerified())) return null;
      return "Run Test connection successfully before saving your connection changes.";
    }));
  }

  function mcpUnreachableNotice(server) {
    return el("div", { className: "mcp-unreachable" },
      el("strong", null, "Could not reach this server"),
      el("p", null,
        server.transport === "stdio"
          ? "Check the command runs and is on PATH. Startup logs record the underlying error."
          : "Check the URL is reachable and required headers are set. Startup logs record the underlying error."
      )
    );
  }

  // Renders an OAuth credential problem as the explanation for a connection
  // failure — used in place of mcpUnreachableNotice's generic message
  // whenever oauth_status says the real cause is the credential, not the
  // network (see "Two separate status fields" in the roadmap doc).
  function mcpOauthNotice(oauthInfo) {
    var severity = oauthInfo.status === "needs_relogin" ? "danger" : "warning";
    return el("div", { className: "mcp-oauth-notice mcp-oauth-notice--" + severity },
      el("strong", null, oauthInfo.label), el("p", null, oauthInfo.message)
    );
  }

  var mcpSkillsCache = null; // fetched lazily, once per tab session
  function syncPlaybooks(server, container) {
    clear(container);
    var discovery = (mcpTools && mcpTools.servers) ? mcpTools.servers[server.name] : null;
    if (mcpPinging[server.name]) {
      container.appendChild(el("p", { className: "muted mcp-tools-empty" },
        "Checking this server for associated playbooks…"
      ));
      return;
    }
    if (!discovery || !discovery.reachable || !discovery.tools || !discovery.tools.length) {
      container.appendChild(el("p", { className: "muted mcp-tools-empty" },
        "No tool schema is available yet, so associated playbooks cannot be determined."
      ));
      return;
    }
    // GET /admin/mcp/tools reads MCPClientManager's OpenAI-format cache,
    // whose function names are already namespaced as <server>__<tool>.
    // Prefixing them here again would produce
    // business-sample__business-sample__tool and prevent every correctly
    // authored database playbook from matching.
    var toolNames = discovery.tools.map(function (t) { return t.name; });

    var render = function (skills) {
      clear(container);
      var matches = (skills || []).filter(function (s) {
        return s.enabled && (s.mcp_tools || []).some(function (pattern) {
          return toolNames.some(function (n) { return mcpToolSkillGlobMatch(n, pattern); });
        });
      });
      if (!matches.length) {
        container.appendChild(el("p", { className: "muted mcp-tools-empty" },
          "No database-authored tool-skill playbooks are bound to this server's tools yet. " +
          "File-authored config/skills playbooks may still be active at runtime; author a database playbook on the Skills tab to list it here."
        ));
        return;
      }
      var list = el("div", { className: "mcp-tools" });
      matches.forEach(function (s) {
        list.appendChild(el("div", { className: "mcp-tool" },
          el("p", { className: "mcp-tool-name" }, s.name),
          el("p", { className: "mcp-tool-desc" }, s.description)
        ));
      });
      container.appendChild(list);
    };

    if (mcpSkillsCache) {
      render(mcpSkillsCache);
      return;
    }
    container.appendChild(el("p", { className: "muted mcp-tools-empty" }, "Loading playbooks…"));
    api("GET", endpoints.skills).then(function (skills) {
      mcpSkillsCache = skills || [];
      render(mcpSkillsCache);
    }).catch(function () {
      container.appendChild(el("p", { className: "muted mcp-tools-empty" }, "Failed to load tool-skill playbooks."));
    });
  }

  function mcpRenderTools(server, enabled, oauthInfo) {
    if (!enabled) {
      return el("p", { className: "muted mcp-tools-empty" },
        "This server is disabled, so none of its tools reach the model."
      );
    }
    if (mcpPinging[server.name]) {
      return el("p", { className: "muted mcp-tools-empty" }, "Pinging " + server.name + "…");
    }
    var blockedByOauth = oauthInfo && oauthInfo.status !== "ready";
    if (!mcpTools) {
      // Automatic discovery is skipped for a known-bad credential (see
      // mcpDiscoverMissingServers) — don't suggest a plain ping will help
      // when the real blocker is the OAuth problem shown above.
      return el("p", { className: "muted mcp-tools-empty" }, blockedByOauth
        ? "Resolve the OAuth issue above, then use Ping server to check this server's tools."
        : "Select Ping server to dial this server and list what it exposes."
      );
    }
    if (!mcpTools.available) {
      return el("p", { className: "muted mcp-tools-empty" }, mcpTools.reason);
    }
    var discovery = (mcpTools.servers || {})[server.name];
    if (!discovery) {
      // No ping this session, but the backend's startup warm-up (or a
      // previous admin session) may already know whether this server is
      // reachable — surface that instead of a blanket "not checked" when
      // it's available. The tool list itself still needs an actual ping.
      if (server.status) {
        if (!server.status.reachable) return blockedByOauth ? mcpOauthNotice(oauthInfo) : mcpUnreachableNotice(server);
        return el("p", { className: "muted mcp-tools-empty" },
          "Reachable — " + server.status.tool_count
            + (server.status.tool_count === 1 ? " tool" : " tools")
            + " available. Select Ping server to list them."
        );
      }
      return el("p", { className: "muted mcp-tools-empty" }, blockedByOauth
        ? "Resolve the OAuth issue above, then use Ping server to check this server's tools."
        : "This server hasn't been pinged yet. Select Ping server to dial it and list what it exposes."
      );
    }
    if (!discovery.reachable) return blockedByOauth ? mcpOauthNotice(oauthInfo) : mcpUnreachableNotice(server);

    var container = el("div", null);
    if (discovery.instructions) {
      // Server-authored guidance from MCP `initialize` — third-party
      // content the panel only ever displays, never feeds into a model
      // prompt or otherwise acts on (see MCPClientManager._server_instructions).
      container.appendChild(el("div", { className: "mcp-server-instructions" },
        el("p", { className: "mcp-server-instructions-label" }, "Server instructions"),
        el("p", { className: "mcp-server-instructions-text" }, discovery.instructions)
      ));
    }

    if (!discovery.tools.length) {
      container.appendChild(el("p", { className: "muted mcp-tools-empty" },
        "Connected, but this server exposes no tools."
      ));
      return container;
    }

    var list = el("div", { className: "mcp-tools" });
    discovery.tools.forEach(function (tool) {
      var nameRow = el("p", { className: "mcp-tool-name" }, tool.name);
      if (tool.annotations && tool.annotations.title) {
        nameRow.appendChild(el("span", { className: "mcp-tool-title-hint" }, " (" + tool.annotations.title + ")"));
      }
      var entry = el("div", { className: "mcp-tool" }, nameRow);
      if (tool.description) {
        entry.appendChild(el("p", { className: "mcp-tool-desc" }, tool.description));
      }
      if (tool.parameters.length) {
        var params = el("p", { className: "mcp-tool-params" });
        tool.parameters.forEach(function (p, i) {
          if (i) params.appendChild(document.createTextNode("  "));
          params.appendChild(el("span", {
            className: "mcp-param" + (p.required ? " is-required" : ""),
            title: p.description || "",
          }, p.name + (p.required ? "*" : "") + " " + p.type));
        });
        entry.appendChild(params);
      }
      // Self-reported, unverified hints (MCP spec: "clients should never
      // make tool use decisions based on ToolAnnotations received from
      // untrusted servers") — shown for operator context only.
      var hintLabels = {
        read_only_hint: "read-only", destructive_hint: "destructive",
        idempotent_hint: "idempotent", open_world_hint: "open-world",
      };
      var badges = tool.annotations
        ? Object.keys(hintLabels).filter(function (k) { return tool.annotations[k] === true; })
        : [];
      if (badges.length) {
        var badgeRow = el("p", {
          className: "mcp-tool-annotations",
          title: "Self-reported by the server, not verified by ORBIT",
        });
        badges.forEach(function (k) {
          badgeRow.appendChild(el("span", { className: "mcp-tool-annotation-badge" }, hintLabels[k]));
        });
        entry.appendChild(badgeRow);
      }
      list.appendChild(entry);
    });
    container.appendChild(list);
    return container;
  }

  // ----- Controls -----

  // Owns its own on/off state so a click never needs a re-render, which would
  // rebuild the button and drop keyboard focus mid-interaction.
  function mcpToggle(opts) {
    var on = !!opts.on;
    var track = el("button", {
      type: "button",
      className: "adapter-toggle" + (on ? " on" : ""),
      "aria-pressed": String(on),
      "aria-label": (on ? "Disable " : "Enable ") + opts.label,
    }, el("span", { className: "adapter-toggle-knob" }));

    track.setState = function (next) {
      on = !!next;
      track.classList.toggle("on", on);
      track.setAttribute("aria-pressed", String(on));
      track.setAttribute("aria-label", (on ? "Disable " : "Enable ") + opts.label);
    };
    track.addEventListener("click", function () {
      track.setState(!on);
      opts.onChange(on);
    });
    return track;
  }

  // A plain editable text field for a server's scalar connection details.
  // Unlike mcpSettingRow there is no mcp_clients-level default to
  // fall back to or revert against — the row just tracks "changed vs. what's
  // on disk", reported by the caller via row.sync(isChanged).
  function mcpConnectionRow(label, hint, value, onChange, opts) {
    opts = opts || {};
    var control = el("input", {
      type: opts.type || "text",
      className: "mcp-text",
      value: value || "",
      "aria-label": label,
      // Browser autofill/history suggestions can silently splice in or
      // drop characters while the user is still typing. These are config
      // values, never a page the browser has any business remembering, so
      // autofill and spelling assistance are switched off unconditionally
      // rather than left to per-field opt-in.
      autocomplete: opts.autocomplete || "off",
      autocorrect: "off",
      autocapitalize: "off",
      spellcheck: "false",
    });
    if (opts.maxLength) control.maxLength = opts.maxLength;
    function validate() {
      if (opts.validate) control.setCustomValidity(opts.validate(control.value) || "");
    }
    control.addEventListener("input", function () {
      validate();
      onChange(control.value);
    });
    validate();
    // Whitespace a user never meant to type (a stray leading/trailing
    // space from a paste, autofill, or a fat-fingered spacebar) is common
    // on a URL/command field and was previously rejected outright by
    // opts.validate instead of just being cleaned up. Trim on blur, not on
    // every keystroke, so this can't fight the user while they're still
    // typing mid-value.
    control.addEventListener("blur", function () {
      var trimmed = control.value.trim();
      if (trimmed !== control.value) {
        control.value = trimmed;
        onChange(trimmed);
        validate();
      }
    });

    var provenance = el("span", { className: "mcp-provenance" });
    var row = el("div", { className: "mcp-setting-row mcp-connection-row" },
      mcpSettingCopy(label, hint),
      el("span", { className: "mcp-setting-control" }, control),
      provenance
    );

    row.sync = function (isChanged) {
      row.classList.toggle("is-override", isChanged);
      clear(provenance);
      provenance.classList.toggle("is-override", isChanged);
      if (isChanged) provenance.appendChild(document.createTextNode("changed"));
    };
    row.sync(false);
    return row;
  }

  // A dedicated control for the endpoint URL, split into a fixed http/https
  // segment plus a free-text "host[:port]/path" field — instead of one plain
  // text box holding the whole "http://host/path" string.
  //
  // Every mitigation tried on a single text box (native type="url" removed,
  // autocomplete/autocorrect/autocapitalize/spellcheck all off, a
  // scheme-delimiter repair regex on every keystroke) still hasn't stopped
  // something upstream of this code — browser, OS-level text replacement, or
  // a password-manager extension reacting to a field that looks like a URL —
  // from occasionally mangling the "://" while the user types. Rather than
  // keep guessing at that layer, this removes the mangled substring from the
  // user's typing surface entirely: the scheme is a fixed label from a
  // dropdown, never retyped, so there is no "://" for anything to corrupt.
  function mcpUrlRow(label, hint, value, onChange, opts) {
    opts = opts || {};
    var match = /^(https?):\/\/(.*)$/i.exec(value || "");
    var protocol = match ? match[1].toLowerCase() : "http";
    // An unparseable stored value (e.g. mid-corruption from before this
    // control existed) is kept in full in the free-text half rather than
    // silently dropped — better a visibly odd starting value the user can
    // see and fix than one quietly discarded.
    var rest = match ? match[2] : (value || "").replace(/^https?:\/*/i, "");

    var protocolSelect = createSelect({
      className: "mcp-url-protocol",
      ariaLabel: label + " scheme",
      options: [{ value: "http", label: "http://" }, { value: "https", label: "https://" }],
      value: protocol,
    });
    var restInput = el("input", {
      type: "text",
      inputmode: "url",
      className: "mcp-text mcp-url-rest",
      value: rest,
      "aria-label": label + " host, port, and path",
      autocomplete: "off",
      autocorrect: "off",
      autocapitalize: "off",
      spellcheck: "false",
    });
    // The "://" this control supplies costs 3 characters the free-text half
    // must not also spend, or a value at the limit here would produce a
    // currentUrl() over MCP_CONNECTION_URL_MAX_LENGTH.
    function syncMaxLength() {
      if (!opts.maxLength) return;
      restInput.maxLength = Math.max(0, opts.maxLength - protocolSelect.value.length - 3);
      // maxLength only stops future typing — it doesn't retroactively trim
      // what's already there. Without this, switching http -> https (one
      // character longer) on a value already at the http limit would leave
      // the combined URL over opts.maxLength.
      if (restInput.value.length > restInput.maxLength) {
        restInput.value = restInput.value.slice(0, restInput.maxLength);
      }
    }
    syncMaxLength();

    function currentUrl() {
      return protocolSelect.value + "://" + restInput.value;
    }
    function validate() {
      if (opts.validate) restInput.setCustomValidity(opts.validate(currentUrl()) || "");
    }
    function fire() {
      validate();
      onChange(currentUrl());
    }
    protocolSelect.addEventListener("change", function () { syncMaxLength(); fire(); });
    restInput.addEventListener("input", function () {
      // A pasted full URL (the common case this control has to defend
      // against — someone copies "https://host/path" from wherever they got
      // it and pastes the whole thing here) would otherwise end up appended
      // after the selected scheme, producing "http://https://host/path".
      // Detect and absorb a re-pasted scheme into the picker instead.
      var schemeMatch = /^(https?):\/\/(.*)$/i.exec(restInput.value);
      if (schemeMatch) {
        protocolSelect.value = schemeMatch[1].toLowerCase();
        restInput.value = schemeMatch[2];
        syncMaxLength();
      }
      fire();
    });
    restInput.addEventListener("blur", function () {
      // A leading slash here would double up on the "://" this control
      // already supplies — strip it, and trim incidental whitespace, same
      // as the plain connection rows.
      var cleaned = restInput.value.trim().replace(/^\/+/, "");
      if (cleaned !== restInput.value) {
        restInput.value = cleaned;
        fire();
      }
    });
    validate();

    var provenance = el("span", { className: "mcp-provenance" });
    var row = el("div", { className: "mcp-setting-row mcp-connection-row" },
      mcpSettingCopy(label, hint),
      el("span", { className: "mcp-setting-control mcp-url-control" }, protocolSelect, restInput),
      provenance
    );
    row.sync = function (isChanged) {
      row.classList.toggle("is-override", isChanged);
      clear(provenance);
      provenance.classList.toggle("is-override", isChanged);
      if (isChanged) provenance.appendChild(document.createTextNode("changed"));
    };
    row.sync(false);
    return row;
  }

  // Two-way "Static headers" / "OAuth 2.0" picker. Deliberately plain
  // buttons rather than a <select>: the OAuth-to-headers direction needs a
  // destructive-action confirmation first (it deletes the stored token —
  // see "Token lifecycle" in the roadmap doc), and a native <select> commits
  // its displayed value before any JS runs, with no hook to revert it if the
  // confirmation is cancelled. A button only calls back when clicked, so the
  // caller can gate the actual switch behind a confirm dialog and simply
  // do nothing if the admin cancels.
  function mcpAuthModeToggle(mode, onPick) {
    var noneBtn = el("button", {
      type: "button",
      className: "btn btn--neutral mcp-auth-mode-btn" + (mode === "none" ? " is-active" : ""),
      "aria-pressed": String(mode === "none"),
    }, "Static headers");
    var oauthBtn = el("button", {
      type: "button",
      className: "btn btn--neutral mcp-auth-mode-btn" + (mode === "oauth2" ? " is-active" : ""),
      "aria-pressed": String(mode === "oauth2"),
    }, "OAuth 2.0");
    noneBtn.addEventListener("click", function () { if (mode !== "none") onPick("none"); });
    oauthBtn.addEventListener("click", function () { if (mode !== "oauth2") onPick("oauth2"); });
    return el("div", { className: "mcp-auth-mode-toggle", role: "group", "aria-label": "Authentication method" }, noneBtn, oauthBtn);
  }

  // Editable fields for an `auth: {type: oauth2, ...}` block. `draft` is
  // mutated in place by the caller's onChange; `clientSecretSet` reflects
  // the server's redacted `client_secret_set` flag (never the real secret —
  // see the secret contract in the roadmap doc) and drives the "leave blank
  // to keep" placeholder plus the explicit "remove stored secret" checkbox,
  // which only makes sense when there's something stored to remove.
  function mcpOauthFieldsEditor(draft, clientSecretSet, onChange) {
    var container = el("div", { className: "mcp-oauth-fields" });

    container.appendChild(mcpConnectionRow(
      "Scopes", "Space-separated OAuth scopes requested at login",
      draft.scopes.join(" "),
      function (next) { draft.scopes = next.split(/\s+/).filter(Boolean); onChange(); },
      {
        maxLength: MCP_AUTH_SCOPES_FIELD_MAX_LENGTH,
        autocomplete: "off",
        validate: function (value) { return mcpOauthScopesError(value.split(/\s+/).filter(Boolean)); },
      }
    ));

    container.appendChild(mcpConnectionRow(
      "Client ID", "Leave blank to use RFC 7591 dynamic client registration",
      draft.client_id,
      function (next) { draft.client_id = next; onChange(); },
      { maxLength: MCP_AUTH_CLIENT_FIELD_MAX_LENGTH, autocomplete: "off" }
    ));

    var secretInput = el("input", {
      type: "password",
      className: "mcp-text",
      autocomplete: "new-password",
      placeholder: clientSecretSet ? "Set — leave blank to keep" : "No client secret",
      maxLength: MCP_AUTH_CLIENT_FIELD_MAX_LENGTH,
    });
    secretInput.value = draft.client_secret;
    secretInput.disabled = draft.clearSecret;
    secretInput.addEventListener("input", function () {
      draft.client_secret = secretInput.value;
      onChange();
    });
    var secretControls = [secretInput];
    if (clientSecretSet) {
      var clearId = "mcp-oauth-clear-secret-" + (mcpHintIdSeq += 1);
      var clearCheckbox = el("input", { type: "checkbox", id: clearId });
      clearCheckbox.checked = draft.clearSecret;
      clearCheckbox.addEventListener("change", function () {
        draft.clearSecret = clearCheckbox.checked;
        secretInput.disabled = draft.clearSecret;
        if (draft.clearSecret) { draft.client_secret = ""; secretInput.value = ""; }
        onChange();
      });
      secretControls.push(el("label", { className: "mcp-auth-clear-secret", htmlFor: clearId },
        clearCheckbox, "Remove stored secret"
      ));
    }
    container.appendChild(el("div", { className: "mcp-setting-row mcp-connection-row" },
      mcpSettingCopy("Client secret", "Confidential clients only; omit for a public/PKCE client"),
      el("span", { className: "mcp-setting-control mcp-oauth-secret-control" }, secretControls)
    ));

    container.appendChild(mcpConnectionRow(
      "Redirect port", "Local loopback port `orbit mcp login` listens on for the OAuth callback",
      draft.redirect_port,
      // Kept as the raw string the admin typed, not a parsed-and-clamped
      // number — substituting a different port than what's displayed would
      // make the saved config and the next `orbit mcp login` disagree on
      // which callback port to use. An out-of-range/non-numeric value is
      // instead surfaced by `validate` below and must be fixed before
      // create/save will submit it (see mcpOauthDraftError at the call
      // sites).
      function (next) { draft.redirect_port = next; onChange(); },
      { maxLength: 5, autocomplete: "off", validate: mcpOauthRedirectPortError }
    ));

    container.appendChild(el("p", { className: "mcp-oauth-notice mcp-oauth-notice--warning" },
      "Saving does not log in. Run ", el("code", null, "orbit mcp login <name>"),
      " from the CLI afterwards to complete the OAuth handshake."
    ));

    return container;
  }

  // Builds the `auth` object to send to the API from an oauth draft (shared
  // by create and edit). `includeType` is always true — kept as a parameter
  // only for readability at call sites that assemble a whole `connection`.
  function mcpBuildOauthPayload(draft) {
    // Callers must check mcpOauthDraftError(draft) first — this assumes
    // draft.redirect_port has already been validated as 1-65535.
    var auth = { type: "oauth2", redirect_port: parseInt(draft.redirect_port, 10) };
    if (draft.scopes.length) auth.scopes = draft.scopes;
    if (draft.client_id) auth.client_id = draft.client_id;
    // Omitting client_secret entirely means "preserve the stored value" on
    // update (see the secret contract) — only send it when the admin typed
    // a new one or explicitly asked to remove it.
    if (draft.clearSecret) auth.client_secret = null;
    else if (draft.client_secret) auth.client_secret = draft.client_secret;
    return auth;
  }

  // Ad-hoc connectivity check for whatever URL/headers are currently typed
  // into the form, via POST /mcp/test-connection — a one-shot connect/list-
  // tools/disconnect on the backend that never touches the live
  // MCPClientManager, so it works before the server is created or saved.
  //
  // Callers gate their save/create action on .isVerified(): a passing test
  // is required before an http server's URL/headers can be persisted, since
  // otherwise the button is just a suggestion and unreachable endpoints get
  // saved anyway. Verification is tied to the exact URL/headers that were
  // tested — any further edit (even retyping the same value, since we can't
  // tell it's unchanged without also tracking that) invalidates it and
  // requires a fresh test, so a stale pass can never wave through a
  // different, untested value. The same holds for the protocol mode
  // (getProtocol: the draft or inherited `protocol` setting): the test dials
  // in that mode, and a pass in one mode does not vouch for the other.
  //
  // headersEditor (optional) is the form's Headers key/value editor: a header
  // typed into its add row but not yet "+"-added is committed before the
  // test, so the test dials with what the admin sees rather than without it.
  function mcpTestConnectionButton(getUrl, getHeaders, onVerifiedChange, getProtocol, headersEditor) {
    var btn = el("button", { type: "button", className: "btn btn--neutral" }, "Test connection");
    var status = el("span", { className: "mcp-test-status", role: "status" });
    var verifiedUrl = null;
    var verifiedHeaders = null;
    var verifiedProtocol = null;

    function setVerified(url, headers, protocol) {
      verifiedUrl = url;
      verifiedHeaders = JSON.stringify(headers || {});
      verifiedProtocol = protocol;
      if (onVerifiedChange) onVerifiedChange();
    }
    function clearVerified() {
      if (verifiedUrl === null) return;
      verifiedUrl = null;
      verifiedHeaders = null;
      verifiedProtocol = null;
      if (onVerifiedChange) onVerifiedChange();
    }

    btn.addEventListener("click", function () {
      withButton(btn, async function () {
        clear(status);
        status.classList.remove("is-ok", "is-error");
        clearVerified();
        var editor = typeof headersEditor === "function" ? headersEditor() : headersEditor;
        var pendingRowError = editor && editor.commitPendingError();
        if (pendingRowError) throw new Error(pendingRowError);
        var url = getUrl();
        var urlError = mcpEndpointUrlError(url);
        if (urlError) throw new Error(urlError);
        var headers = getHeaders();
        var protocol = getProtocol();
        var res = await api("POST", endpoints.mcpTestConnection, { transport: "http", url: url, headers: headers, protocol: protocol });
        status.classList.add(res.reachable ? "is-ok" : "is-error");
        status.textContent = res.reachable
          ? "Reachable" + (res.tool_count != null ? " · " + res.tool_count + " tool" + (res.tool_count === 1 ? "" : "s") : "")
          : "Unreachable: " + (res.error || "unknown error");
        if (res.reachable) setVerified(url, headers, protocol);
      });
    });
    // Any edit to the URL/headers fields must invalidate a prior pass —
    // callers wire their onChange handlers to also call this.
    function onFieldEdited() { clearVerified(); }

    return {
      row: el("div", { className: "mcp-test-row" }, btn, status),
      onFieldEdited: onFieldEdited,
      isVerified: function () {
        return verifiedUrl !== null && verifiedUrl === getUrl()
          && verifiedHeaders === JSON.stringify(getHeaders() || {})
          && verifiedProtocol === getProtocol();
      },
    };
  }

  // Inline SVGs (not text glyphs) so the plus/minus render at a crisp,
  // consistent weight across platforms instead of relying on font glyph
  // metrics for "+"/"-".
  function mcpIconSvg(pathD) {
    var wrapper = el("span", { className: "mcp-kv-icon", "aria-hidden": "true" });
    wrapper.innerHTML =
      '<svg viewBox="0 0 16 16" width="16" height="16" fill="none">' +
      '<path d="' + pathD + '" stroke="currentColor" stroke-width="1.75" stroke-linecap="round"/>' +
      "</svg>";
    return wrapper;
  }

  function mcpPlusIcon() {
    return mcpIconSvg("M8 3v10M3 8h10");
  }

  function mcpMinusIcon() {
    return mcpIconSvg("M3 8h10");
  }

  // Circular-arrow "retry" glyph, reused for both the per-row ping button
  // and the detail pane's ping button. Spins in place while a ping for its
  // server is in flight.
  function mcpPingIcon(spinning) {
    var icon = mcpIconSvg("M13 8a5 5 0 1 1-1.6-3.6M13 3.2V6.6H9.6");
    icon.classList.add("mcp-ping-icon");
    icon.classList.toggle("is-spinning", !!spinning);
    return icon;
  }

  // A small "current/max" counter for a value field, since a single-line
  // input scrolls rather than wraps — there's no other visible sign of how
  // close a long value is to its cap.
  function mcpKvCounter(length, max) {
    var counter = el("span", { className: "mcp-kv-counter", "aria-hidden": "true" });
    mcpKvCounterUpdate(counter, length, max);
    return counter;
  }

  function mcpKvCounterUpdate(counter, length, max) {
    counter.textContent = length + " / " + max;
    counter.classList.toggle("is-near-limit", length >= max);
  }

  // A key/value list editor for a server's env or headers map. Unlike
  // mcpConnectionRow's single scalar, onChange always reports the full
  // resulting map — the save handler sends it as a complete replacement,
  // not a diff, matching the backend's full-replace contract.
  function mcpKeyValueRows(label, hint, valueMap, onChange, opts) {
    opts = opts || {};
    var keyMaxLength = opts.keyMaxLength || MCP_CONNECTION_ENV_KEY_MAX_LENGTH;
    var valueMaxLength = opts.valueMaxLength || MCP_CONNECTION_ENV_VALUE_MAX_LENGTH;
    var maxEntries = opts.maxEntries || MCP_CONNECTION_ENV_MAX_ENTRIES;
    var keyPattern = opts.keyPattern || null;
    // HTTP header names are case-insensitive, so `X-API-Key` and `x-api-key`
    // would be sent as two values for one header; env names are not.
    var foldKey = opts.caseInsensitiveKeys ? function (k) { return k.toLowerCase(); } : function (k) { return k; };
    function hasKey(key) {
      return Object.keys(current).some(function (k) { return foldKey(k) === foldKey(key); });
    }
    var current = Object.assign({}, valueMap || {});
    var pristineJson = JSON.stringify(current);
    var commitPending = function () { return false; };
    var rowsEl = el("div", { className: "mcp-kv-rows" });
    var provenance = el("span", { className: "mcp-provenance" });

    function renderRows() {
      clear(rowsEl);
      Object.keys(current).forEach(function (mapKey) {
        var keyInput = el("input", {
          type: "text", className: "mcp-text mcp-kv-key", maxLength: keyMaxLength,
          value: mapKey, "aria-label": label + " key",
        });
        var valueInput = el("input", {
          type: "text", className: "mcp-text mcp-kv-value", maxLength: valueMaxLength,
          value: current[mapKey], "aria-label": label + " value for " + mapKey,
        });
        // A single-line input scrolls instead of wrapping, so there's no
        // visual sign a long value is anywhere near its cap — surface the
        // count explicitly rather than relying on the field "feeling" full.
        var valueCounter = mcpKvCounter(valueInput.value.length, valueMaxLength);
        valueInput.addEventListener("input", function () {
          // Belt-and-suspenders: the `maxlength` attribute above already
          // stops typing/pasting past the cap in every modern browser, but
          // truncate here too rather than trust that alone — this is the
          // same value that gets sent to the server-side cap, so a paste
          // that somehow lands past it should never reach onChange.
          if (valueInput.value.length > valueMaxLength) {
            var pos = valueInput.selectionStart;
            valueInput.value = valueInput.value.slice(0, valueMaxLength);
            valueInput.selectionStart = valueInput.selectionEnd = Math.min(pos, valueMaxLength);
          }
          mcpKvCounterUpdate(valueCounter, valueInput.value.length, valueMaxLength);
          current[mapKey] = valueInput.value;
          onChange(Object.assign({}, current));
          sync();
        });
        var valueCell = el("span", { className: "mcp-kv-value-cell" }, valueInput, valueCounter);
        var removeBtn = el("button", {
          type: "button", className: "mcp-kv-btn mcp-kv-btn--remove",
          "aria-label": "Remove " + (mapKey || "entry"),
          onclick: function () {
            delete current[mapKey];
            onChange(Object.assign({}, current));
            renderRows();
            sync();
          }
        }, mcpMinusIcon());
        keyInput.addEventListener("change", function () {
          var nextKey = keyInput.value.trim().slice(0, keyMaxLength);
          if (!nextKey || nextKey === mapKey) { keyInput.value = mapKey; return; }
          if (Object.keys(current).some(function (k) { return k !== mapKey && foldKey(k) === foldKey(nextKey); })) {
            keyInput.value = mapKey;
            return;
          }
          var value = current[mapKey];
          delete current[mapKey];
          current[nextKey] = value;
          onChange(Object.assign({}, current));
          renderRows();
          sync();
        });
        var keyCell = el("span", { className: "mcp-kv-key-cell" }, keyInput,
          el("span", { className: "mcp-kv-counter-spacer", "aria-hidden": "true" }));
        var removeBtnCell = el("span", { className: "mcp-kv-btn-cell" }, removeBtn,
          el("span", { className: "mcp-kv-counter-spacer", "aria-hidden": "true" }));
        rowsEl.appendChild(el("div", { className: "mcp-kv-row" }, keyCell, valueCell, removeBtnCell));
      });

      var atLimit = Object.keys(current).length >= maxEntries;
      var newKeyInput = el("input", {
        type: "text", className: "mcp-text mcp-kv-key", placeholder: "key",
        maxLength: keyMaxLength,
      });
      var newValueInput = el("input", {
        type: "text", className: "mcp-text mcp-kv-value", placeholder: "value",
        maxLength: valueMaxLength,
      });
      var addBtn = el("button", {
        type: "button", className: "mcp-kv-btn mcp-kv-btn--add",
        "aria-label": "Add " + label.toLowerCase() + " entry",
        onclick: function () {
          commitPending();
        }
      }, mcpPlusIcon());
      commitPending = function () {
          var newKey = newKeyInput.value.trim().slice(0, keyMaxLength);
          if (!newKey || hasKey(newKey)) return false;
          if (keyPattern && !keyPattern.test(newKey)) return false;
          if (Object.keys(current).length >= maxEntries) return false;
          current[newKey] = newValueInput.value.slice(0, valueMaxLength);
          onChange(Object.assign({}, current));
          renderRows();
          sync();
          return true;
        };
      var newValueCounter = mcpKvCounter(0, valueMaxLength);
      newKeyInput.addEventListener("input", function () {
        if (newKeyInput.value.length > keyMaxLength) newKeyInput.value = newKeyInput.value.slice(0, keyMaxLength);
        if (opts.onDirty) opts.onDirty();
      });
      newValueInput.addEventListener("input", function () {
        if (newValueInput.value.length > valueMaxLength) newValueInput.value = newValueInput.value.slice(0, valueMaxLength);
        mcpKvCounterUpdate(newValueCounter, newValueInput.value.length, valueMaxLength);
        if (opts.onDirty) opts.onDirty();
      });
      newKeyInput.disabled = atLimit;
      newValueInput.disabled = atLimit;
      addBtn.disabled = atLimit;
      var newValueCell = el("span", { className: "mcp-kv-value-cell" }, newValueInput, newValueCounter);
      var newKeyCell = el("span", { className: "mcp-kv-key-cell" }, newKeyInput,
        el("span", { className: "mcp-kv-counter-spacer", "aria-hidden": "true" }));
      var addBtnCell = el("span", { className: "mcp-kv-btn-cell" }, addBtn,
        el("span", { className: "mcp-kv-counter-spacer", "aria-hidden": "true" }));
      rowsEl.appendChild(el("div", { className: "mcp-kv-row mcp-kv-add-row" }, newKeyCell, newValueCell, addBtnCell));
      if (atLimit) {
        rowsEl.appendChild(el("p", { className: "mcp-kv-limit-hint" },
          "Limit of " + maxEntries + " entries reached."));
      }
    }

    function sync() {
      var isChanged = JSON.stringify(current) !== pristineJson;
      row.classList.toggle("is-override", isChanged);
      clear(provenance);
      provenance.classList.toggle("is-override", isChanged);
      if (isChanged) provenance.appendChild(document.createTextNode("changed"));
    }

    renderRows();
    var row = el("div", { className: "mcp-setting-row mcp-connection-row mcp-kv-editor" },
      mcpSettingCopy(label, hint),
      el("span", { className: "mcp-setting-control" }, rowsEl),
      provenance
    );
    row.sync = sync;
    row.commitPending = function () { return commitPending(); };
    row.pendingKey = function () {
      var input = rowsEl.querySelector(".mcp-kv-add-row .mcp-kv-key");
      return input ? input.value.trim() : "";
    };
    // Typed-but-not-"+"-added content: the add-row's key or value has text,
    // even though onChange (and thus mcpPending) hasn't fired yet.
    // Commits the add row and returns null, or returns why it can't be
    // committed. An empty add row is not an error. Create, Save and Test
    // connection all call this so none of them silently drops a typed row.
    row.commitPendingError = function () {
      if (commitPending() || !row.hasPendingRow()) return null;
      var noun = opts.itemNoun || "entry";
      var article = /^[aeiou]/i.test(noun) ? "an " : "a ";
      var key = row.pendingKey();
      if (!key) return "Enter " + article + noun + " name for the pending value, or clear it.";
      if (keyPattern && !keyPattern.test(key)) return opts.keyPatternError || "\"" + key + "\" is not a valid " + noun + " name.";
      if (hasKey(key)) {
        return article.charAt(0).toUpperCase() + article.slice(1) + noun + " named \"" + key + "\" already exists" + (opts.caseInsensitiveKeys ? " (names are not case-sensitive)." : ".");
      }
      return "Limit of " + maxEntries + " entries reached.";
    };
    row.hasPendingRow = function () {
      if (row.pendingKey()) return true;
      var input = rowsEl.querySelector(".mcp-kv-add-row .mcp-kv-value");
      return !!(input && input.value.trim());
    };
    sync();
    return row;
  }

  // A one-arg-per-line textarea for a stdio server's args list. Bounded to
  // the same per-arg length and entry count as the backend's `args`
  // validation (_MCP_CONNECTION_ARG_MAX_LENGTH/_MCP_CONNECTION_ARGS_MAX_COUNT
  // in admin_routes.py) — enforced by trimming on input rather than a
  // hard textarea maxlength, since a single maxlength can't distinguish
  // "one huge line" from "many short lines".
  function mcpArgsTextEditor(label, hint, argsList, onChange, opts) {
    opts = opts || {};
    var argMaxLength = opts.argMaxLength || MCP_CONNECTION_ARG_MAX_LENGTH;
    var maxCount = opts.maxCount || MCP_CONNECTION_ARGS_MAX_COUNT;
    var pristineText = (argsList || []).join("\n");
    var control = el("textarea", {
      className: "mcp-text mcp-args-textarea", rows: 4, "aria-label": label,
    });
    control.value = pristineText;
    control.addEventListener("input", function () {
      var lines = control.value.split("\n");
      if (lines.length > maxCount) lines = lines.slice(0, maxCount);
      lines = lines.map(function (line) {
        return line.length > argMaxLength ? line.slice(0, argMaxLength) : line;
      });
      var truncatedText = lines.join("\n");
      if (truncatedText !== control.value) {
        var cursor = control.selectionStart;
        control.value = truncatedText;
        control.selectionStart = control.selectionEnd = Math.min(cursor, truncatedText.length);
      }
      var next = truncatedText.split("\n");
      while (next.length && next[0].trim() === "") next.shift();
      while (next.length && next[next.length - 1].trim() === "") next.pop();
      onChange(next);
      row.sync(control.value !== pristineText);
    });

    var provenance = el("span", { className: "mcp-provenance" });
    var row = el("div", { className: "mcp-setting-row mcp-connection-row" },
      mcpSettingCopy(label, hint),
      el("span", { className: "mcp-setting-control" }, control),
      provenance
    );
    row.sync = function (isChanged) {
      row.classList.toggle("is-override", isChanged);
      clear(provenance);
      provenance.classList.toggle("is-override", isChanged);
      if (isChanged) provenance.appendChild(document.createTextNode("changed"));
    };
    row.sync(false);
    return row;
  }

  function mcpSettingRow(spec, opts) {
    var meta = mcpSettingMeta(spec.key);
    var control;

    if (spec.type === "boolean") {
      control = mcpToggle({
        on: !!opts.value,
        label: meta.label,
        onChange: opts.onChange,
      });
    } else if (spec.type === "choice") {
      control = el("select", { "aria-label": meta.label },
        (spec.options || []).map(function (option) {
          return el("option", { value: option }, option);
        })
      );
      control.value = String(opts.value);
      control.addEventListener("change", function () {
        opts.onChange(control.value);
      });
    } else if (spec.nullable) {
      // Number inputs ignore maxlength. Use bounded text inputs so typing
      // and pasting obey the same cap, while retaining fractional seconds.
      var budgetMaxLength = spec.max_length || 16;
      var budgetMax = typeof spec.max === "number" ? spec.max : 2147483647;
      var budgetInteger = spec.type === "integer";
      control = el("input", {
        type: "text",
        inputmode: budgetInteger ? "numeric" : "decimal",
        maxlength: String(budgetMaxLength),
        size: String(budgetMaxLength),
        value: opts.value == null ? "" : String(opts.value),
        placeholder: "Disabled",
        className: "mcp-number",
        "aria-label": meta.label,
        title: "Between 0 and " + budgetMax + "; blank disables; 0 skips directly to synthesis",
      });
      control.addEventListener("input", function () {
        var next = control.value.replace(budgetInteger ? /\D/g : /[^\d.]/g, "");
        if (!budgetInteger) {
          var dot = next.indexOf(".");
          if (dot !== -1) next = next.slice(0, dot + 1) + next.slice(dot + 1).replace(/\./g, "");
        }
        next = next.slice(0, budgetMaxLength);
        if (next !== control.value) {
          var caret = Math.max(0, control.selectionStart - (control.value.length - next.length));
          control.value = next;
          try { control.setSelectionRange(caret, caret); } catch (e) { /* detached */ }
        }
        var valid = next === "" || (Number.isFinite(Number(next)) && Number(next) <= budgetMax);
        control.setCustomValidity(valid ? "" : meta.label + " must be between 0 and " + budgetMax + ".");
        if (!valid) return;
        opts.onChange(control.value === "" ? null : Number(control.value));
      });
    } else {
      // Bounds come from the server so the input and the endpoint's own
      // validation cannot disagree.
      var lo = typeof spec.min === "number" ? spec.min : 0;
      var hi = typeof spec.max === "number" && spec.max > 0 ? spec.max : 2147483647;
      var maxDigits = String(hi).length;

      control = el("input", {
        type: "text",
        inputmode: "numeric",
        maxlength: String(maxDigits),
        size: String(maxDigits),
        value: String(opts.value),
        className: "mcp-number",
        "aria-label": meta.label,
        title: "Between " + lo + " and " + hi,
      });

      // type="text" + inputmode rather than type="number": number inputs still
      // accept "e", "+" and ".", ignore maxlength entirely, and report an empty
      // string for junk input, which makes the digit cap impossible to enforce.
      control.addEventListener("input", function () {
        var digits = control.value.replace(/\D+/g, "").slice(0, maxDigits);
        if (digits !== control.value) {
          var caret = control.selectionStart - (control.value.length - digits.length);
          control.value = digits;
          try { control.setSelectionRange(caret, caret); } catch (e) { /* detached */ }
        }
      });

      // Report on every keystroke so Save enables as soon as the value
      // genuinely differs, and disables again the moment it is typed back.
      // Only digits can be present by this point, so parsing is safe.
      control.addEventListener("input", function () {
        if (control.value === "") return; // mid-edit; wait for commit
        opts.onChange(parseInt(control.value, 10));
      });

      // Clamping is deferred to commit: doing it per keystroke would rewrite
      // "6" to the minimum before the user can finish typing "60".
      var commit = function () {
        var next = parseInt(control.value, 10);
        if (isNaN(next)) {
          // Emptied and left. Restore what the row currently holds; the
          // pending state already matches, so nothing needs committing.
          control.value = String(opts.currentValue());
          return;
        }
        var clamped = Math.min(hi, Math.max(lo, next));
        if (clamped !== next) {
          control.value = String(clamped);
          showError(meta.label + " must be between " + lo + " and " + hi + ".");
        }
        // Only commit a value that actually differs from the row's current
        // state. After "Use default" the pending edit is an explicit null,
        // meaning "delete this override"; blurring the field would otherwise
        // re-commit the displayed number as a plain value and resurrect the
        // override the user just cleared.
        if (clamped !== opts.currentValue()) opts.onChange(clamped);
      };
      control.addEventListener("change", commit);
      control.addEventListener("blur", commit);
    }

    var provenance = el("span", { className: "mcp-provenance" });
    var row = el("div", { className: "mcp-setting-row" },
      mcpSettingCopy(meta.label, meta.hint),
      el("span", { className: "mcp-setting-control" }, control),
      provenance
    );

    // Recomputes only the accent and the provenance cell. It deliberately does
    // not touch the control's value, which would fight the user mid-keystroke;
    // the revert path sets that explicitly.
    row.sync = function () {
      var isOverride = !opts.isDefaults && opts.isOverridden();
      row.classList.toggle("is-override", isOverride);
      // The accent bar already says "overridden" at a glance; the row's own
      // title makes that legible on hover/focus without a text label eating
      // space next to "Use default" on every overridden row.
      row.title = isOverride ? "Blue marks a setting that overrides the default" : "";
      clear(provenance);
      provenance.classList.toggle("is-override", isOverride);

      if (opts.isDefaults) {
        provenance.appendChild(document.createTextNode(spec.global_only ? "global" : "default"));
        return;
      }
      if (isOverride) {
        var revert = el("button", {
          type: "button",
          className: "mcp-revert",
          title: "Use the default of " + mcpFormatValue(spec.key, opts.inheritedValue),
        }, "Use default");
        revert.addEventListener("click", function () {
          opts.onRevert();
          if (control.setState) control.setState(opts.inheritedValue);
          else control.value = String(opts.inheritedValue);
          mcpSyncDirty();
          control.focus(); // the button that had focus is about to be removed
        });
        provenance.appendChild(revert);
        return;
      }
      provenance.appendChild(
        document.createTextNode("inherited " + mcpFormatValue(spec.key, opts.inheritedValue))
      );
    };

    row.sync();
    return row;
  }

  function hasPendingEdits() {
    return mcpHasPendingEdits();
  }

  function clearPendingEdits() {
    mcpPending = {};
  }

  // Clicking back into the Servers nav link while it's already active should
  // return to the default view (first server) instead of leaving whichever
  // server the admin drilled into selected. Routes through the same
  // unsaved-edits guard as mcpSelectServer so edits on the previous server
  // can't ride along into the default server's editor and get saved there.
  function resetSelection() {
    if (mcpSelected === null) return;
    if (mcpHasPendingEdits()) {
      confirmAction({
        title: "Unsaved Changes",
        message: "You have unsaved changes here. Discard them?",
        confirmLabel: "Discard",
        isDanger: true,
        onConfirm: function () {
          mcpPending = {};
          mcpSelected = null;
          mcpRerender();
        }
      });
      return;
    }
    mcpSelected = null;
    mcpRerender();
  }

  function dispose() {
    if (mcpCheckedAtTimer) {
      clearInterval(mcpCheckedAtTimer);
      mcpCheckedAtTimer = null;
    }
    mcpCheckedAtNodes = [];
  }

  function invalidatePlaybooksCache() { mcpSkillsCache = null; }

  return {
    render: renderMcp, renderSettings: renderMcpSettings, dispose: dispose, hasPendingEdits: hasPendingEdits, clearPendingEdits: clearPendingEdits,
    invalidatePlaybooksCache: invalidatePlaybooksCache, resetSelection: resetSelection,
  };
}
