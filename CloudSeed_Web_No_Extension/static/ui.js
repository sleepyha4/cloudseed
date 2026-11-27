(() => {
  'use strict';
  const $ = selector => document.querySelector(selector);
  const urls = $('#urls'), download = $('#download'), queue = $('#queue');
  const feedback = $('#feedback'), status = $('#connection');
  const doneDownloads = new Set();
  let actionInProgress = false, lastJson = '', polling = false;

  const esc = x => String(x ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  function notify(message, isError = false) {
    feedback.textContent = message || '';
    feedback.className = isError ? 'error' : '';
  }
  function setConnection(online) {
    status.textContent = online ? 'Server online' : 'Server starting / offline';
    status.className = 'status ' + (online ? 'good' : 'bad');
  }
  async function api(endpoint, method = 'GET', data = null) {
    const options = {method, credentials: 'same-origin', cache: 'no-store'};
    if (data !== null) {
      options.headers = {'Content-Type': 'application/json'};
      options.body = JSON.stringify(data);
    }
    const response = await fetch(endpoint, options);
    let result;
    try { result = await response.json(); }
    catch { throw new Error('The server returned an unexpected response. Try refreshing.'); }
    if (!response.ok || !result.ok) throw new Error(result.error || `Request failed (${response.status}).`);
    return result;
  }
  function parseUrls(raw) {
    const matches = (raw.match(/https?:\/\/[^\s<>"']+/gi) || []).map(s => s.replace(/[),;]+$/g, ''));
    return [...new Set(matches)];
  }
  function saveFile(id) {
    // A same-origin attachment download, not an external redirect or popup.
    const a = document.createElement('a');
    a.href = `/api/download/${encodeURIComponent(id)}`;
    a.download = '';
    a.hidden = true;
    document.body.appendChild(a);
    a.click();
    a.remove();
  }
  function formatJob(job) {
    const state = job.status || 'queued';
    const name = job.output_name || (job.artist && job.title ? `${job.artist} - ${job.title}` : job.url || 'Preparing link');
    const detail = state === 'failed' ? job.error : state === 'ready' ?
      [job.source_quality || 'Source quality unknown', 'Ready to save'].join(' · ') :
      job.detail || 'Waiting in queue';
    const buttons = state === 'ready' ? `<div class="job-actions"><a href="/api/download/${encodeURIComponent(job.id)}" download>Save file</a></div>` :
      state === 'failed' ? `<div class="job-actions"><button type="button" data-retry="${esc(job.id)}">Retry</button></div>` : '';
    const bar = ['queued','preparing','downloading'].includes(state) ? `<progress class="progress-meter" value="${Math.max(0, Math.min(100, Number(job.progress)||0))}" max="100"></progress>` : '';
    return `<div class="job"><div class="job-top"><span class="job-name">${esc(name)}</span><span class="job-status ${esc(state)}">${esc(state === 'ready' ? 'READY' : state.toUpperCase())}</span></div><div class="job-info">${esc(detail)}</div>${bar}${buttons}</div>`;
  }
  async function refresh() {
    if (polling) return;
    polling = true;
    try {
      const result = await api('/api/jobs');
      setConnection(true);
      const jobs = result.jobs || [];
      const json = JSON.stringify(jobs);
      if (json !== lastJson) {
        lastJson = json;
        queue.innerHTML = jobs.length ? jobs.slice(-150).reverse().map(formatJob).join('') : '<div class="queue-empty">Nothing queued. Paste a link above to start.</div>';
      }
      $('#retry').disabled = !jobs.some(j => j.status === 'failed');
      $('#clear').disabled = !jobs.some(j => ['ready', 'failed'].includes(j.status));
      for (const job of jobs) {
        if (job.status === 'ready' && !doneDownloads.has(job.id)) {
          doneDownloads.add(job.id);
          // Do not auto-download jobs reloaded from old visits; only this tab's submissions.
          if (sessionStorage.getItem(`cloudseed_auto_${job.id}`) === '1') {
            sessionStorage.removeItem(`cloudseed_auto_${job.id}`);
            saveFile(job.id);
          }
        }
      }
    } catch (err) {
      setConnection(false);
      if (!actionInProgress && !feedback.textContent) notify('The free server may be starting after inactivity. This page will reconnect automatically.');
    } finally { polling = false; }
  }
  async function add() {
    if (actionInProgress) return;
    const list = parseUrls(urls.value);
    if (!list.length) return notify('Paste a SoundCloud track or playlist link first.', true);
    if (list.length > 8) return notify('Add up to 8 links at a time.', true);
    actionInProgress = true; download.disabled = true;
    notify('Adding to download queue…');
    try {
      const result = await api('/api/jobs', 'POST', {urls: list});
      for (const job of result.jobs) sessionStorage.setItem(`cloudseed_auto_${job.id}`, '1');
      notify(`${result.jobs.length} link${result.jobs.length === 1 ? '' : 's'} added. Files will download automatically when ready.`);
      urls.value = '';
      lastJson = '';
      await refresh();
    } catch (err) {
      notify(err.message || 'Could not start download.', true);
    } finally { actionInProgress = false; download.disabled = false; }
  }
  async function retry(id) {
    try {
      const result = await api('/api/retry', 'POST', {id});
      doneDownloads.delete(id);
      sessionStorage.setItem(`cloudseed_auto_${id}`, '1');
      notify('Retry queued.');
      lastJson = ''; await refresh();
    } catch (err) { notify(err.message, true); }
  }
  download.addEventListener('click', add);
  $('#retry').addEventListener('click', async () => {
    try {
      const result = await api('/api/jobs');
      for (const job of result.jobs.filter(j => j.status === 'failed')) await retry(job.id);
    } catch (err) { notify(err.message, true); }
  });
  $('#clear').addEventListener('click', async () => {
    try { await api('/api/clear', 'POST', {}); lastJson = ''; await refresh(); notify('Finished downloads cleared. Files already saved to your computer are unaffected.'); }
    catch (err) { notify(err.message, true); }
  });
  queue.addEventListener('click', event => {
    const button = event.target.closest('button[data-retry]');
    if (button) retry(button.dataset.retry);
  });
  urls.addEventListener('keydown', event => {
    if ((event.ctrlKey || event.metaKey) && event.key === 'Enter') add();
  });
  const prefill = new URLSearchParams(location.search).get('url');
  if (prefill && prefill.startsWith('https://soundcloud.com/')) urls.value = prefill;
  refresh();
  setInterval(refresh, 2500);
})();
