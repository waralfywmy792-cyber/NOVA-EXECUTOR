const CACHE_NAME = "nova-shell-v3";
const SHELL = ["/", "/web/app.css", "/web/app.js", "/web/icon.svg", "/manifest.webmanifest"];
self.addEventListener("install", event => {
  event.waitUntil(caches.open(CACHE_NAME).then(cache => cache.addAll(SHELL)));
  self.skipWaiting();
});
self.addEventListener("activate", event => {
  event.waitUntil(caches.keys().then(keys => Promise.all(keys.filter(key => key !== CACHE_NAME).map(key => caches.delete(key)))));
  self.clients.claim();
});
self.addEventListener("fetch", event => {
  const request = event.request;
  const url = new URL(request.url);
  if (request.method !== "GET" || url.origin !== self.location.origin) return;
  // API, docs and health answers are never cached: stale approvals,
  // metrics or readiness would mislead more than an honest failure.
  if (url.pathname.startsWith("/v1/") || url.pathname === "/docs" ||
      url.pathname.startsWith("/openapi") || url.pathname === "/health" ||
      url.pathname === "/ready") return;
  if (request.mode === "navigate") {
    // Network first for the page itself so a new deploy shows up at
    // once; the cached shell is only the offline fallback.
    event.respondWith(
      fetch(request)
        .then(response => {
          const copy = response.clone();
          caches.open(CACHE_NAME).then(cache => cache.put("/", copy));
          return response;
        })
        .catch(() => caches.match("/")));
    return;
  }
  if (SHELL.includes(url.pathname)) {
    // Stale-while-revalidate for shell assets: instant start from
    // cache, refreshed in the background for the next visit.
    event.respondWith(caches.match(request).then(cached => {
      const refresh = fetch(request).then(response => {
        if (response.ok) {
          const copy = response.clone();
          caches.open(CACHE_NAME).then(cache => cache.put(request, copy));
        }
        return response;
      }).catch(() => cached);
      return cached || refresh;
    }));
  }
});

/* ---------------------------------------------------------------------
   Enhanced workspace, second half: related memories, agent dispatch
   cards, keyboard shortcuts and installing the enhanced renderers.

   This file is also loaded as a normal page script right after
   /web/app.js. In the service-worker scope there is no document, so
   everything below is skipped there; in the page it runs once and
   installs the enhanced loaders through window.NovaWorkspace.
   --------------------------------------------------------------------- */
if (typeof document !== 'undefined' && window.NovaWorkspace) {
(() => {
  'use strict';

  const {
    showToast, hideToast, novaApi, isUnavailable, listFrom, make, badge,
    formatDate, setStatus, initToolControls, initSandbox,
    loadToolsEnhanced, loadMemoryEnhanced, searchMemories, renderMemoryCards,
  } = window.NovaWorkspace;

  function localRelatedMemories(memory) {
    const words = (text) => new Set(
      String(text || '').toLowerCase().match(/[a-z0-9\u0600-\u06ff]{3,}/g) || []);
    const ownWords = words(memory.title + ' ' + memory.content);
    const ownTags = new Set(memory.tags || []);
    return window.NovaWorkspace.getAllMemories()
      .filter((candidate) => candidate.id !== memory.id)
      .map((candidate) => {
        let score = 0;
        for (const tag of candidate.tags || []) if (ownTags.has(tag)) score += 3;
        for (const word of words(candidate.title + ' ' + candidate.content)) {
          if (ownWords.has(word)) score += 1;
        }
        return { candidate, score };
      })
      .filter((entry) => entry.score > 0)
      .sort((a, b) => b.score - a.score)
      .slice(0, 6)
      .map((entry) => entry.candidate);
  }

  async function loadRelatedMemories(memory) {
    const box = $('memory-related');
    if (!box) return;
    box.hidden = false;
    $('memory-related-title').textContent =
      'RELATED TO: ' + String(memory.title || 'memory').toUpperCase();
    setStatus('memory-related-status', 'Looking for related memories…');
    $('memory-related-list').replaceChildren();
    box.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    try {
      const data = await novaApi(
        '/v1/memory/' + encodeURIComponent(memory.id) + '/related');
      const items = listFrom(data, ['related', 'memories', 'results', 'items'])
        .filter((item) => item.id !== memory.id);
      renderMemoryCards(items, $('memory-related-list'),
        'No related memories were returned for this one yet.', false);
      setStatus('memory-related-status', items.length
        ? items.length + ' related ' + (items.length === 1 ? 'memory' : 'memories') + ' from the server.'
        : '');
    } catch (error) {
      const items = localRelatedMemories(memory);
      renderMemoryCards(items, $('memory-related-list'),
        'No obviously related memories among the ones already loaded.', false);
      setStatus('memory-related-status', isUnavailable(error)
        ? 'Related memories are not available on this server yet; these matches were ' +
          'calculated on your device from shared tags and words.'
        : 'Related memories could not be loaded (' + error.message +
          '); showing on-device matches from shared tags and words instead.');
    }
  }

  function initMemoryControls() {
    const form = $('memory-search-form');
    if (!form) return;
    form.addEventListener('submit', (event) => {
      event.preventDefault();
      return searchMemories($('memory-search').value);
    });
    $('memory-search-clear').addEventListener('click', () => loadMemoryEnhanced(false));
    $('memory-related-close').addEventListener('click', () => {
      $('memory-related').hidden = true;
    });
  }

  /* ---------- dispatch: stages, dependencies, progress, actions ----------
     Optional server actions, each handled gracefully if absent:
       POST /v1/dispatch/{id}/retry
       POST /v1/dispatch/{id}/cancel
       POST /v1/dispatch/{id}/steps/{index}/note   body: {note, text}
     The existing POST /v1/dispatch/{id}/advance marks a step done. */

  // Remembered per page load so a missing endpoint is explained once
  // and its button disabled, instead of failing silently every tap.
  // Refresh clears this, in case the server was updated meanwhile.
  const dispatchUnavailableActions = new Set();

  function stepStatusKind(status) {
    const value = String(status || '').toLowerCase();
    if (['done', 'completed', 'complete', 'success'].includes(value)) return 'ok';
    if (['failed', 'error', 'cancelled', 'canceled'].includes(value)) return 'danger';
    if (['running', 'in_progress', 'active'].includes(value)) return 'warn';
    return '';
  }

  function dispatchProgress(dispatch) {
    const steps = Array.isArray(dispatch.steps) ? dispatch.steps : [];
    if (dispatch.progress_percent !== undefined && dispatch.progress_percent !== null) {
      return Math.max(0, Math.min(100, Number(dispatch.progress_percent) || 0));
    }
    if (dispatch.progress !== undefined && dispatch.progress !== null) {
      const raw = Number(dispatch.progress) || 0;
      return Math.max(0, Math.min(100, raw <= 1 ? raw * 100 : raw));
    }
    if (!steps.length) return 0;
    const done = steps.filter((step) =>
      ['done', 'completed', 'complete'].includes(String(step.status).toLowerCase())).length;
    return Math.round((done * 100) / steps.length);
  }

  function dependencyLabel(step) {
    const depends = step.depends_on ?? step.dependsOn ?? step.dependencies;
    if (depends === null || depends === undefined || depends === '') {
      return 'No dependency — can start first';
    }
    const list = Array.isArray(depends) ? depends : [depends];
    const labels = list.map((entry) =>
      typeof entry === 'number' ? 'step ' + (entry + 1) : String(entry));
    return 'Depends on ' + labels.join(', ');
  }

  async function dispatchAction(dispatch, action, button, statusNode) {
    const labels = { retry: 'Retry', cancel: 'Cancel' };
    if (action === 'cancel' && button.dataset.confirming !== 'true') {
      button.dataset.confirming = 'true';
      button.textContent = 'Tap again to cancel';
      statusNode.textContent = 'Cancelling stops this dispatch. Tap the button again to confirm.';
      window.setTimeout(() => {
        delete button.dataset.confirming;
        button.textContent = labels.cancel;
      }, 4000);
      return;
    }
    button.disabled = true;
    button.textContent = action === 'retry' ? 'Retrying…' : 'Cancelling…';
    try {
      await novaApi('/v1/dispatch/' + encodeURIComponent(dispatch.id) + '/' + action, {
        method: 'POST',
        body: '{}',
      });
      showToast(action === 'retry' ? 'Dispatch retry requested.' : 'Dispatch cancelled.', 'success');
      await loadDispatchEnhanced(false);
    } catch (error) {
      button.disabled = false;
      button.textContent = labels[action];
      delete button.dataset.confirming;
      if (isUnavailable(error)) {
        dispatchUnavailableActions.add(action);
        button.disabled = true;
        button.title = 'Not available on this server yet';
        statusNode.textContent =
          labels[action] + ' is not available on this server yet, so nothing changed. ' +
          'Refresh after the server is updated to try again.';
      } else {
        statusNode.textContent = labels[action] + ' failed: ' + error.message;
      }
      showToast(labels[action] + ' did not go through.', 'error');
    }
  }

  async function advanceDispatch(dispatch, button, statusNode) {
    button.disabled = true;
    button.textContent = 'Saving…';
    try {
      await novaApi('/v1/dispatch/' + encodeURIComponent(dispatch.id) + '/advance', {
        method: 'POST',
        body: JSON.stringify({ result: '' }),
      });
      showToast('Step marked done. The next stage is now active.', 'success');
      await loadDispatchEnhanced(false);
    } catch (error) {
      button.disabled = false;
      button.textContent = 'Mark current step done';
      statusNode.textContent = 'Could not advance this dispatch: ' + error.message;
    }
  }

  function stepNoteForm(dispatch, step, index, statusNode) {
    const details = make('details', 'step-note');
    details.append(make('summary', '', 'Add a note to this step'));
    const form = make('form', 'note-form');
    const input = document.createElement('input');
    input.type = 'text';
    input.maxLength = 500;
    input.required = true;
    input.placeholder = 'Note for step ' + (index + 1);
    input.setAttribute('aria-label', 'Note for step ' + (index + 1));
    const submit = make('button', 'small-action', 'Save note');
    submit.type = 'submit';
    if (dispatchUnavailableActions.has('note')) {
      submit.disabled = true;
      submit.title = 'Not available on this server yet';
    }
    form.append(input, submit);
    form.addEventListener('submit', async (event) => {
      event.preventDefault();
      const note = input.value.trim();
      if (!note) return;
      submit.disabled = true;
      submit.textContent = 'Saving…';
      try {
        await novaApi(
          '/v1/dispatch/' + encodeURIComponent(dispatch.id) +
            '/steps/' + index + '/note',
          { method: 'POST', body: JSON.stringify({ note, text: note }) });
        showToast('Note saved on step ' + (index + 1) + '.', 'success');
        await loadDispatchEnhanced(false);
      } catch (error) {
        submit.disabled = false;
        submit.textContent = 'Save note';
        if (isUnavailable(error)) {
          dispatchUnavailableActions.add('note');
          submit.disabled = true;
          statusNode.textContent =
            'Step notes are not available on this server yet, so your note was NOT saved. ' +
            'It is still in the box above if you want to copy it.';
        } else {
          statusNode.textContent = 'Note could not be saved: ' + error.message;
        }
      }
    });
    details.append(form);
    return details;
  }

  function renderDispatchCard(dispatch) {
    const steps = Array.isArray(dispatch.steps) ? dispatch.steps : [];
    const status = String(dispatch.status || 'unknown');
    const progress = dispatchProgress(dispatch);
    const card = make('article', 'task-row dispatch-card');

    const head = make('div', 'card-head');
    head.append(make('b', '', dispatch.instruction || 'Dispatch'));
    head.append(badge(status, stepStatusKind(status)));
    card.append(head);

    const created = formatDate(dispatch.created_at);
    if (created) card.append(make('small', 'card-meta', 'Created ' + created));

    const progressWrap = make('div', 'progress-wrap');
    const bar = make('div', 'progress-bar');
    bar.setAttribute('role', 'progressbar');
    bar.setAttribute('aria-valuemin', '0');
    bar.setAttribute('aria-valuemax', '100');
    bar.setAttribute('aria-valuenow', String(progress));
    bar.setAttribute('aria-label', 'Dispatch progress');
    const fill = make('span', 'progress-fill');
    fill.style.width = progress + '%';
    bar.append(fill);
    progressWrap.append(bar, make('span', 'progress-label', progress + '%'));
    card.append(progressWrap);

    const doneCount = steps.filter((step) =>
      ['done', 'completed', 'complete'].includes(String(step.status).toLowerCase())).length;
    card.append(make('small', 'card-meta',
      steps.length
        ? doneCount + ' of ' + steps.length + ' stages done. Stages run in dependency order.'
        : 'No stages were returned for this dispatch.'));

    const statusNode = make('p', 'panel-status');
    statusNode.setAttribute('role', 'status');
    statusNode.setAttribute('aria-live', 'polite');

    if (steps.length) {
      const timeline = make('ol', 'step-timeline');
      steps.forEach((step, position) => {
        const index = step.index !== undefined && step.index !== null ? step.index : position;
        const item = make('li', 'step-item step-' + (stepStatusKind(step.status) || 'pending'));
        const stepHead = make('div', 'card-head');
        stepHead.append(make('b', '',
          'Step ' + (Number(index) + 1) + ' · ' +
          (step.agent_name || step.agent || 'Agent')));
        stepHead.append(badge(String(step.status || 'pending'), stepStatusKind(step.status)));
        item.append(stepHead);
        if (step.title) item.append(make('small', '', step.title));
        item.append(make('small', 'card-meta', dependencyLabel(step)));
        const result = step.result || step.output || step.summary;
        if (result) item.append(make('p', 'step-result', 'Result so far: ' + result));
        const notes = Array.isArray(step.notes) ? step.notes.join('\n') : step.note;
        if (notes) item.append(make('p', 'step-result', 'Note: ' + notes));
        const failure = step.error || step.failure_reason;
        if (failure) item.append(make('p', 'step-error', 'Problem: ' + failure));
        item.append(stepNoteForm(dispatch, step, index, statusNode));
        timeline.append(item);
      });
      card.append(timeline);
    }

    card.append(statusNode);

    const actions = make('div', 'button-row');
    const lower = status.toLowerCase();
    if (steps.some((step) => String(step.status).toLowerCase() === 'running')) {
      const advance = make('button', 'small-action', 'Mark current step done');
      advance.type = 'button';
      advance.addEventListener('click', () => advanceDispatch(dispatch, advance, statusNode));
      actions.append(advance);
    }
    if (['failed', 'error', 'cancelled', 'canceled'].includes(lower)) {
      const retry = make('button', 'small-action', 'Retry');
      retry.type = 'button';
      if (dispatchUnavailableActions.has('retry')) {
        retry.disabled = true;
        retry.title = 'Not available on this server yet';
      }
      retry.addEventListener('click', () => dispatchAction(dispatch, 'retry', retry, statusNode));
      actions.append(retry);
    }
    if (['running', 'pending', 'queued', 'in_progress', 'active'].includes(lower)) {
      const cancel = make('button', 'small-action danger-action', 'Cancel');
      cancel.type = 'button';
      if (dispatchUnavailableActions.has('cancel')) {
        cancel.disabled = true;
        cancel.title = 'Not available on this server yet';
      }
      cancel.addEventListener('click', () => dispatchAction(dispatch, 'cancel', cancel, statusNode));
      actions.append(cancel);
    }
    if (actions.children.length) card.append(actions);
    return card;
  }

  async function loadDispatchEnhanced(force) {
    if (!token) return;
    if (force) dispatchUnavailableActions.clear();
    try {
      const data = await novaApi('/v1/dispatch');
      const items = listFrom(data, ['assignments', 'dispatches', 'items', 'results']);
      const list = $('dispatch-list');
      list.replaceChildren();
      if (!items.length) {
        list.append(make('p', 'chat-intro',
          'No dispatches yet. Describe an instruction above and NOVA will split it across agents.'));
        setStatus('dispatch-summary', '');
        return;
      }
      const counts = {};
      for (const item of items) {
        const key = String(item.status || 'unknown').toLowerCase();
        counts[key] = (counts[key] || 0) + 1;
      }
      setStatus('dispatch-summary',
        items.length + ' dispatch' + (items.length === 1 ? '' : 'es') + ': ' +
        Object.entries(counts).map(([key, count]) => count + ' ' + key).join(' · ') + '.');
      for (const dispatch of items) list.append(renderDispatchCard(dispatch));
    } catch (error) {
      $('dispatch-message').textContent = error.message;
    }
  }

  /* ---------- keyboard shortcuts + toast dismissal ---------- */

  function isTypingTarget(target) {
    return Boolean(target) && (
      target.isContentEditable ||
      ['INPUT', 'TEXTAREA', 'SELECT'].includes(target.tagName));
  }

  function panelButtons() {
    const byPanel = new Map();
    document.querySelectorAll('.nav[data-panel]').forEach((button) => {
      if (!byPanel.has(button.dataset.panel)) byPanel.set(button.dataset.panel, button);
    });
    return [...byPanel.values()];
  }

  function toggleShortcutHelp(force) {
    const help = $('shortcut-help');
    if (!help) return;
    help.hidden = force !== undefined ? !force : !help.hidden;
    if (!help.hidden) {
      help.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    }
  }

  function initShortcuts() {
    const openButton = $('shortcut-help-open');
    if (openButton) openButton.addEventListener('click', () => toggleShortcutHelp(true));
    const closeButton = $('shortcut-help-close');
    if (closeButton) closeButton.addEventListener('click', () => toggleShortcutHelp(false));
    const toast = $('toast');
    if (toast) toast.addEventListener('click', hideToast);

    document.addEventListener('keydown', (event) => {
      if (event.key === 'Escape') {
        toggleShortcutHelp(false);
        hideToast();
        return;
      }
      // Never steal keys while the person is typing, and never fight
      // the browser/OS over Ctrl or Cmd combinations. Alt+digit,
      // "/" and "?" outside text fields are the only shortcuts.
      if (isTypingTarget(event.target) || event.ctrlKey || event.metaKey) return;

      if (event.altKey && /^[1-9]$/.test(event.key)) {
        const button = panelButtons()[Number(event.key) - 1];
        if (button) {
          event.preventDefault();
          button.click();
          showToast('Opened ' + button.textContent.trim().replace(/\s+/g, ' ') + '.');
        }
        return;
      }
      if (event.altKey) return;

      if (event.key === '/') {
        event.preventDefault();
        if (!$('tools-panel').hidden) {
          $('tool-search').focus();
        } else if (!$('memory-panel').hidden) {
          $('memory-search').focus();
        } else {
          const toolsButton = panelButtons()
            .find((button) => button.dataset.panel === 'tools-panel');
          if (toolsButton) toolsButton.click();
          window.setTimeout(() => $('tool-search').focus(), 60);
        }
      } else if (event.key === '?') {
        event.preventDefault();
        toggleShortcutHelp();
      }
    });
  }


  /* ---------- browser policy + URL pre-flight ---------- */

  async function loadBrowserPolicy() {
    const node = $('browser-policy');
    if (!node || !token) return;
    try {
      const policy = await novaApi('/v1/browser/policy');
      node.textContent = policy.configured
        ? 'Ready: ' + policy.allowlisted_hosts + ' allowlisted host' +
          (policy.allowlisted_hosts === 1 ? '' : 's') +
          ' · up to ' + policy.max_links + ' links and ' +
          policy.max_text_chars.toLocaleString() + ' characters of text per page · ' +
          policy.timeout_seconds + 's timeout.'
        : 'No hosts are allowlisted on this server yet, so page reading is ' +
          'switched off. The owner sets NOVA_INTEGRATION_ALLOWED_HOSTS to enable it.';
    } catch (error) {
      node.textContent = isUnavailable(error)
        ? 'Browser policy is not available on this server yet.'
        : 'Could not load the browser policy: ' + error.message;
    }
  }

  function initBrowserTools() {
    const validate = $('browser-validate');
    const refresh = $('browser-policy-refresh');
    if (refresh) refresh.addEventListener('click', loadBrowserPolicy);
    if (!validate) return;
    validate.addEventListener('click', async () => {
      const input = $('browser-url');
      const message = $('browser-message');
      const url = input.value.trim();
      if (!url) {
        input.reportValidity();
        return;
      }
      validate.disabled = true;
      validate.textContent = 'Checking…';
      try {
        const result = await novaApi('/v1/browser/validate', {
          method: 'POST',
          body: JSON.stringify({ url }),
        });
        message.textContent =
          'URL accepted for ' + result.host + '. Nothing was fetched. ' +
          'Use “Request approval to read” and approve it in Approvals.';
        showToast('URL check passed for ' + result.host + '.', 'success');
      } catch (error) {
        message.textContent = isUnavailable(error)
          ? 'URL checking is not available on this server yet; requesting ' +
            'approval still validates the address first.'
          : 'URL refused: ' + error.message;
        showToast('That URL was refused.', 'error');
      } finally {
        validate.disabled = false;
        validate.textContent = 'Check URL first';
      }
    });
  }

  /* ---------- sandbox syntax check + published limits ---------- */

  async function loadSandboxLimits() {
    const node = $('sandbox-limits');
    if (!node || !token) return;
    try {
      const data = await novaApi('/v1/sandbox/limits');
      const limits = data.limits || data;
      node.textContent =
        'Limits: ' + limits.max_code_chars.toLocaleString() + ' characters · ' +
        limits.max_steps.toLocaleString() + ' steps · ' + limits.max_seconds +
        ' seconds · output up to ' + limits.max_output_chars.toLocaleString() +
        ' characters. No imports, files or network.';
    } catch (error) {
      node.textContent = isUnavailable(error) ? '' :
        'Could not load sandbox limits: ' + error.message;
    }
  }

  function initSandboxCheck() {
    const button = $('sandbox-check');
    if (!button) return;
    button.addEventListener('click', async () => {
      const code = $('sandbox-code').value;
      const status = $('sandbox-status');
      if (!code.trim()) {
        status.textContent = 'Write some code first, then check its syntax.';
        return;
      }
      button.disabled = true;
      button.textContent = 'Checking…';
      try {
        const result = await novaApi('/v1/sandbox/check', {
          method: 'POST',
          body: JSON.stringify({ code }),
        });
        if (!result.valid_syntax) {
          status.textContent = 'Syntax problem: ' + result.error +
            ' Nothing was run.';
        } else if (result.blocked_imports && result.blocked_imports.length) {
          status.textContent = 'Syntax is fine, but imports are blocked in ' +
            'the sandbox: ' + result.blocked_imports.join(', ') +
            '. Nothing was run.';
        } else {
          status.textContent = 'Syntax looks good (' + result.ast_nodes +
            ' nodes, ' + result.code_lines + ' lines). Nothing was run yet — ' +
            'use “Run safely” when you are ready.';
        }
      } catch (error) {
        status.textContent = isUnavailable(error)
          ? 'Syntax checking is not available on this server yet.'
          : 'Syntax check failed: ' + error.message;
      } finally {
        button.disabled = false;
        button.textContent = 'Check syntax only';
      }
    });
  }

  /* ---------- tools summary line ---------- */

  async function loadToolSummary() {
    const node = $('tool-summary-line');
    if (!node || !token) return;
    try {
      const data = await novaApi('/v1/tools/summary');
      const summary = data.summary || data;
      const risks = summary.by_risk || {};
      node.textContent =
        summary.total + ' tools · ' + (risks.low || 0) + ' low risk · ' +
        (risks.medium || 0) + ' medium · ' + (risks.high || 0) +
        ' high (approval required for ' + summary.approval_required + ').';
    } catch (error) {
      if (!isUnavailable(error)) {
        node.textContent = 'Could not load the tool summary: ' + error.message;
      }
    }
  }

  /* ---------- system health (readiness + your metrics) ---------- */

  function healthCell(label, value) {
    const cell = make('div', 'health-cell');
    cell.append(make('small', '', label), make('b', '', String(value)));
    return cell;
  }

  async function loadSystemHealth() {
    const grid = $('health-grid');
    const status = $('health-status');
    if (!grid || !status) return;
    status.textContent = 'Checking system health…';
    grid.replaceChildren();
    try {
      const ready = await fetch('/ready').then(async (response) => {
        const body = await response.json().catch(() => ({}));
        if (!response.ok && body.status !== 'not_ready') {
          throw new Error('readiness returned HTTP ' + response.status);
        }
        return body;
      });
      grid.append(
        healthCell('Status', ready.status || 'unknown'),
        healthCell('Database', ready.database || 'unknown'),
        healthCell('DB latency',
          ready.database_latency_ms !== undefined
            ? ready.database_latency_ms + ' ms' : '—'),
        healthCell('Uptime',
          ready.uptime_seconds !== undefined
            ? Math.round(ready.uptime_seconds) + 's' : '—'),
        healthCell('Version', ready.version || '—'),
        healthCell('Environment', ready.environment || '—'));
      const degraded = ready.degraded || [];
      status.textContent = degraded.length
        ? 'Running, with optional parts not configured: ' +
          degraded.join(', ').replaceAll('_', ' ') + '.'
        : 'All configured checks are passing.';
    } catch (error) {
      status.textContent = 'Could not read system health: ' + error.message;
      return;
    }
    if (!token) return;
    try {
      const metrics = await novaApi('/v1/metrics');
      const derived = metrics.derived || {};
      grid.append(
        healthCell('Requests', metrics.runtime.total_requests),
        healthCell('Error rate',
          derived.error_rate_percent !== undefined
            ? derived.error_rate_percent + '%' : '—'),
        healthCell('Pending approvals',
          derived.attention ? derived.attention.pending_approvals : '—'),
        healthCell('Tools',
          metrics.tools ? metrics.tools.total : '—'));
    } catch (error) {
      if (!isUnavailable(error)) {
        status.textContent += ' Metrics unavailable: ' + error.message;
      }
    }
  }

  function initSystemHealth() {
    const button = $('refresh-health');
    if (button) button.addEventListener('click', loadSystemHealth);
    // Load each panel's live data when the section is opened, instead
    // of firing every request on sign-in.
    const loaders = {
      'browser-panel': loadBrowserPolicy,
      'sandbox-panel': loadSandboxLimits,
      'tools-panel': loadToolSummary,
      'workspace-panel': loadSystemHealth,
    };
    document.querySelectorAll('.nav[data-panel]').forEach((nav) => {
      const loader = loaders[nav.dataset.panel];
      if (loader) nav.addEventListener('click', () => loader());
    });
  }

  /* ---------- install the enhanced renderers ---------- */

  function installEnhancedWorkspace() {
    initToolControls();
    initSandbox();
    initMemoryControls();
    initShortcuts();
    initBrowserTools();
    initSandboxCheck();
    initSystemHealth();

    // Swap the compact originals for the enhanced versions. Refresh
    // buttons captured the original function references, so rebind
    // them; every other caller looks the name up when it runs and
    // therefore gets the enhanced version automatically. Refresh also
    // re-checks endpoints that were previously unavailable.
    const refreshTools = $('refresh-tools');
    if (refreshTools) {
      refreshTools.removeEventListener('click', loadTools);
      refreshTools.addEventListener('click', () => loadToolsEnhanced());
    }
    const refreshMemory = $('refresh-memory');
    if (refreshMemory) {
      refreshMemory.removeEventListener('click', loadMemory);
      refreshMemory.addEventListener('click', () => loadMemoryEnhanced(true));
    }
    const refreshDispatch = $('refresh-dispatch');
    if (refreshDispatch) {
      refreshDispatch.removeEventListener('click', loadDispatch);
      refreshDispatch.addEventListener('click', () => loadDispatchEnhanced(true));
    }

    loadTools = loadToolsEnhanced;
    loadMemory = loadMemoryEnhanced;
    loadDispatch = loadDispatchEnhanced;
  }


  window.NovaWorkspace.loadRelatedMemories = loadRelatedMemories;
  installEnhancedWorkspace();
})();
}
