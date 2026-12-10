"use strict";
const mediaViewButtons = document.querySelectorAll('[data-view]');
function setMediaView(view) {
  const selectedView = view === 'table' ? 'table' : 'posters';
  document.querySelectorAll('.lifecycle-panel .table-wrap').forEach(table =>
    table.classList.toggle('hidden-section', selectedView !== 'table'));
  document.querySelectorAll('.media-poster-list').forEach(list =>
    list.classList.toggle('hidden-section', selectedView !== 'posters'));
  mediaViewButtons.forEach(button => {
    const selected = button.dataset.view === selectedView;
    button.classList.toggle('selected', selected);
    button.setAttribute('aria-pressed', String(selected));
  });
  try { localStorage.setItem('auditor-media-view', selectedView); } catch (_) {}
}
mediaViewButtons.forEach(button => button.addEventListener('click', () => setMediaView(button.dataset.view)));
try { setMediaView(localStorage.getItem('auditor-media-view') || 'posters'); }
catch (_) { setMediaView('posters'); }
const tabs = document.querySelectorAll('[data-tab]');
const panels = document.querySelectorAll('[data-panel]');
const workspaces = document.querySelectorAll('[data-workspace]');
// Library names come from the page so registered libraries get their own tab.
const libraryPickers = Array.from(document.querySelectorAll('.library-picker [data-tab]'));
const libraryNames = libraryPickers.map(tab => tab.dataset.tab);
const libraryLabels = Object.fromEntries(libraryPickers.map(tab => [tab.dataset.libraryName, tab.dataset.tab]));
let lastLibrary = libraryNames[0] || 'Movies';
const descriptions = {
  Overview: 'Collection status at a glance · live freshness unverified.',
  Review: 'Inspect coverage gaps and collection findings. No tracking changes are performed.',
  Library: 'Browse movie and TV folders by lifecycle stage.',
  'Audit Preview': 'Scheduler observations, recorded outcomes and separate timer estimates.',
  Activity: 'Inspect recent action log entries for both libraries.',
  History: 'Review recorded audit attempts and their reported outcomes.'
};
function openSection(name) {
  if (name === 'Library') name = lastLibrary;
  if (!Array.from(panels).some(panel => panel.dataset.panel === name)) name = 'Overview';
  const isLibrary = libraryNames.includes(name);
  if (isLibrary) lastLibrary = name;
  const workspace = isLibrary ? 'Library' : name;
  document.body.classList.toggle('viewing-overview', workspace === 'Overview');
  document.body.classList.toggle('viewing-review', workspace === 'Review');
  document.body.classList.toggle('viewing-library', isLibrary);
  document.body.classList.toggle('viewing-history', workspace === 'History');
  closeInspector(false);
  document.getElementById('library-layout').classList.toggle('hidden-section', !isLibrary);
  tabs.forEach(tab => {
    const selected = tab.dataset.tab === name;
    tab.classList.toggle('selected', selected);
    tab.setAttribute('aria-pressed', String(selected));
  });
  workspaces.forEach(link => {
    if (link.dataset.workspace === workspace) link.setAttribute('aria-current', 'page');
    else link.removeAttribute('aria-current');
  });
  panels.forEach(panel => panel.classList.toggle('hidden-section', panel.dataset.panel !== name));
  document.getElementById('library-toolbar').classList.toggle('hidden-section', !isLibrary);
  document.querySelectorAll('[data-workspace-context]').forEach(element =>
    element.classList.toggle('hidden-section', !element.dataset.workspaceContext.split(' ').includes(workspace)));
  document.getElementById('workspace-title').textContent = workspace === 'Audit Preview' ? 'Scans' : workspace;
  document.getElementById('workspace-description').textContent = descriptions[workspace];
  if (isLibrary) filterLibrary();
}
workspaces.forEach(link => link.addEventListener('click', event => {
  if (link.dataset.workspace === 'Review' || document.body.dataset.initialWorkspace === 'Review') return;
  if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
  event.preventDefault();
  openSection(link.dataset.workspace);
  history.replaceState(null, '', link.getAttribute('href'));
}));
tabs.forEach(tab => tab.addEventListener('click', () => openSection(tab.dataset.tab)));
document.querySelectorAll('[data-open-library]').forEach(button =>
  button.addEventListener('click', () => {
    if (document.body.dataset.initialWorkspace === 'Review') {
      location.assign('/#' + encodeURIComponent(button.dataset.openLibrary));
      return;
    }
    openSection(button.dataset.openLibrary);
  }));
let inspectorTrigger = null;
function closeInspector(returnFocus) {
  document.getElementById('title-inspector').classList.add('hidden-section');
  document.getElementById('library-layout').classList.remove('has-selection');
  if (inspectorTrigger) {
    inspectorTrigger.setAttribute('aria-expanded', 'false');
    if (returnFocus && inspectorTrigger.getClientRects().length) inspectorTrigger.focus();
  }
  inspectorTrigger = null;
}
function activeLibrary() {
  return Array.from(panels).find(panel => libraryNames.includes(panel.dataset.panel) && !panel.classList.contains('hidden-section'));
}
function filterLibrary() {
  const section = activeLibrary();
  if (!section) return;
  const query = document.getElementById('library-search').value.trim().toLowerCase();
  const direction = document.getElementById('library-sort').value === 'desc' ? -1 : 1;
  section.querySelectorAll('tbody, .media-poster-list').forEach(container => {
    Array.from(container.querySelectorAll('[data-media-title]')).sort((a, b) =>
      direction * a.dataset.mediaTitle.localeCompare(b.dataset.mediaTitle, undefined, {numeric: true})).forEach(row => {
        row.classList.toggle('library-filtered-out', !row.dataset.mediaTitle.toLowerCase().includes(query));
        container.append(row);
      });
  });
  const stage = section.querySelector('.lifecycle-panel:not(.hidden-section)');
  const rows = stage ? Array.from(stage.querySelectorAll('tbody [data-media-title]')) : [];
  const matched = rows.filter(row => !row.classList.contains('library-filtered-out')).length;
  const itemLabel = stage?.dataset.stagePanel === 'TV:Holding' ? 'shows and seasons' : 'folders';
  document.getElementById('library-results').textContent = 'Showing ' + matched + ' of ' + rows.length + ' ' + itemLabel + ' in this stage · ' + section.dataset.panel;
  document.getElementById('library-no-matches').classList.toggle('hidden-section', matched > 0 || !query || rows.length === 0);
}
document.getElementById('library-search').addEventListener('input', () => {closeInspector(false); filterLibrary();});
document.getElementById('library-sort').addEventListener('change', filterLibrary);
document.getElementById('close-inspector').addEventListener('click', () => closeInspector(true));
document.getElementById('title-inspector').addEventListener('keydown', event => {
  if (event.key === 'Escape') {event.preventDefault(); closeInspector(true);}
});
document.querySelectorAll('.inspect-title').forEach(button => button.addEventListener('click', () => {
  closeInspector(false);
  const row = button.closest('[data-media-title]');
  const section = button.closest('[data-panel]');
  const stage = button.closest('[data-stage-panel]').dataset.stagePanel.split(':')[1];
  const source = row.querySelector('.media-detail-source');
  document.getElementById('inspector-title').textContent = row.dataset.mediaTitle;
  document.getElementById('inspector-library').textContent = section.dataset.panel + ' · ' + stage;
  const clock = row.querySelector('span[title]');
  document.getElementById('inspector-since').textContent = clock ? clock.textContent : 'Unknown';
  document.getElementById('inspector-explanation').replaceChildren(...Array.from(source.querySelectorAll('p')).map(p => p.cloneNode(true)));
  const keep = document.getElementById('inspector-keep');
  if (keep) {
    const keepButton = document.getElementById('inspector-keep-button');
    keepButton.dataset.library = row.dataset.mediaLibrary || '';
    keepButton.dataset.title = row.dataset.mediaTitle;
    keepButton.disabled = false;
    const removeButton = document.getElementById('inspector-remove-button');
    removeButton.dataset.library = keepButton.dataset.library;
    removeButton.dataset.title = keepButton.dataset.title;
    removeButton.disabled = false;
    removeButton.classList.toggle('hidden-section', stage !== 'Waiting');
    const seasonBox = document.getElementById('inspector-season');
    seasonBox.classList.toggle('hidden-section', row.dataset.mediaLibrary !== 'TV' || stage === 'Keep');
    document.getElementById('inspector-season-number').value = '';
    keep.classList.toggle('hidden-section', stage === 'Keep' || !row.dataset.mediaLibrary);
  }
  document.getElementById('title-inspector').classList.remove('hidden-section');
  document.getElementById('library-layout').classList.add('has-selection');
  button.setAttribute('aria-expanded', 'true');
  inspectorTrigger = button;
  document.getElementById('close-inspector').focus();
}));
const keepButton = document.getElementById('inspector-keep-button');
if (keepButton) keepButton.addEventListener('click', async () => {
  if (!confirm('Keep "' + keepButton.dataset.title + '"? It will never be deleted, and the next live scan treats it as Keep. You can remove protection under Action requests.')) return;
  keepButton.disabled = true;
  try {
    const response = await fetch('/api/protect-title', {method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({csrf: keepButton.dataset.csrf, library: keepButton.dataset.library, title: keepButton.dataset.title})});
    const result = await response.json();
    if (result.ok) { alert('Protected. The next live scan will move it to Keep.'); closeInspector(true); }
    else { alert(result.message); keepButton.disabled = false; }
  } catch (_) { alert('The request could not be sent.'); keepButton.disabled = false; }
});
const removeButton = document.getElementById('inspector-remove-button');
if (removeButton) removeButton.addEventListener('click', async () => {
  if (!confirm('Mark "' + removeButton.dataset.title + '" for removal? The next live scan moves it to Holding (Leaving Soon). Normal timers and protections still apply, and nothing is deleted without deletion enabled. You can clear the mark under Action requests.')) return;
  removeButton.disabled = true;
  try {
    const response = await fetch('/api/remove-title', {method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({csrf: removeButton.dataset.csrf, library: removeButton.dataset.library, title: removeButton.dataset.title})});
    const result = await response.json();
    if (result.ok) { alert('Marked. The next live scan will move it to Holding.'); closeInspector(true); }
    else { alert(result.message); removeButton.disabled = false; }
  } catch (_) { alert('The request could not be sent.'); removeButton.disabled = false; }
});
const seasonButton = document.getElementById('inspector-season-button');
if (seasonButton) seasonButton.addEventListener('click', async () => {
  const number = parseInt(document.getElementById('inspector-season-number').value, 10);
  const show = document.getElementById('inspector-remove-button').dataset.title;
  if (!(number >= 1 && number <= 99)) { alert('Enter a season number from 1 to 99.'); return; }
  if (!confirm('Mark Season ' + number + ' of "' + show + '" for removal? The next live scan stages it in Leaving Soon (one season per show per scan). Keep tags and protection still win, and nothing is deleted without season deletion enabled. You can clear the mark under Action requests.')) return;
  seasonButton.disabled = true;
  try {
    const response = await fetch('/api/remove-title', {method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({csrf: seasonButton.dataset.csrf, library: 'TV', title: show, season: number})});
    const result = await response.json();
    if (result.ok) { alert('Marked. The next live scan will stage that season.'); closeInspector(true); }
    else alert(result.message);
  } catch (_) { alert('The request could not be sent.'); }
  seasonButton.disabled = false;
});
document.querySelectorAll('.adopt-season').forEach(button => button.addEventListener('click', async () => {
  const giveBack = button.dataset.return === '1';
  const what = giveBack
    ? 'Return "' + button.dataset.name + '" to "' + button.dataset.show + '"? If it is not tracked yet it is adopted first. The next live scan then moves it back into the show folder after the usual checks (one season per show per scan). If the show has the one-season tag, a later scan may stage an older season again.'
    : 'Adopt "' + button.dataset.name + '" of "' + button.dataset.show + '"? Nothing is moved. It is recorded as a staged season with a fresh grace period, and Sonarr is set not to monitor that season.';
  if (!confirm(what)) return;
  button.disabled = true;
  try {
    const response = await fetch(giveBack ? '/api/return-season' : '/api/adopt-season', {method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({csrf: button.dataset.csrf, title: button.dataset.show, name: button.dataset.name})});
    const result = await response.json();
    if (result.ok) { alert(giveBack ? 'Return requested. The next live scan moves it back.' : 'Adopted. It is now tracked as a staged season.'); location.reload(); return; }
    alert(result.message);
  } catch (_) { alert('The request could not be sent.'); }
  button.disabled = false;
}));
document.body.classList.add('dashboard-ready');
let initialWorkspace = document.body.dataset.initialWorkspace || 'Overview';
if (initialWorkspace !== 'Review') {
  try { initialWorkspace = decodeURIComponent(location.hash.slice(1)) || initialWorkspace; } catch (_) {}
}
openSection(initialWorkspace);
document.querySelectorAll('[data-stage-tab]').forEach(tab => tab.addEventListener('click', () => {
  const section = tab.closest('[data-panel]');
  closeInspector(false);
  section.querySelectorAll('[data-stage-tab]').forEach(item => {
    const selected = item === tab;
    item.classList.toggle('selected', selected);
    item.setAttribute('aria-selected', String(selected));
  });
  section.querySelectorAll('[data-stage-panel]').forEach(panel =>
    panel.classList.toggle('hidden-section', panel.dataset.stagePanel !== tab.dataset.stageTab));
  filterLibrary();
}));
document.querySelectorAll('.rescue-choice').forEach(choice => choice.addEventListener('change', async () => {
  const destination = choice.value;
  if (!destination) return;
  const title = choice.dataset.title;
  const library = choice.dataset.library;
  if (!confirm('Rescue ' + title + ' (' + library + ') to ' + destination + '? Live mode moves media.')) { choice.value = ''; return; }
  choice.disabled = true;
  try {
    const response = await fetch('/api/rescue', {method:'POST', credentials:'same-origin',
      headers:{'Content-Type':'application/json'},
      body:JSON.stringify({title, library, destination})});
    const data = await response.json();
    alert(data.message || 'Request failed.');
    if (data.ok) location.reload();
  } catch (error) { alert('Unable to request rescue.'); }
  finally { choice.disabled = false; choice.value = ''; }
}));
const button = document.getElementById('run-now');
let runRequestPending = false;
let runStatusPending = false;
const runButtonLabel = button?.textContent;
const runDefaultHint = document.getElementById('run-result')?.textContent;
function scanProgressText(progress) {
  const labels={starting:'Starting scan',inventory:'Inspecting media folders',
    jellyfin:'Checking Jellyfin protection',arr:'Checking Radarr / Sonarr records',
    planning:'Evaluating lifecycle decisions',revalidation:'Rechecking inventory',
    execution:'Applying verified actions',saving:'Saving recorded results'};
  if (!progress || !Object.hasOwn(labels,progress.phase)) return 'A scan is in progress. Another scan cannot start yet.';
  let text=labels[progress.phase];
  if (typeof progress.library === 'string' && progress.library) text+=' · '+progress.library;
  if (Number.isInteger(progress.checked) && Number.isInteger(progress.total) &&
      progress.checked >= 0 && progress.total >= progress.checked && progress.total <= 100000) {
    text+=' · '+progress.checked+' of '+progress.total+' title checks finished';
  }
  if (Number.isInteger(progress.elapsed_seconds) && progress.elapsed_seconds >= 0) {
    const seconds=progress.elapsed_seconds;
    text+=' · Elapsed '+Math.floor(seconds/60)+'m '+(seconds%60)+'s';
  }
  return text+'. Progress is observational; completed actions appear in results.';
}

// The server words the banner; fetch it again whenever the scan state it shows is out of date.
async function refreshStatusBanner(state) {
  const banner = document.querySelector('.status-banner');
  const now = state.running ? 'running' : state.queued ? 'queued' : state.blocked === true ? 'blocked' : 'idle';
  if (!banner || banner.dataset.scanState === now) return;
  const response = await fetch(location.pathname + location.search, {credentials:'same-origin', cache:'no-store',
    signal:AbortSignal.timeout(15000)});
  if (!response.ok) return;
  const next = new DOMParser().parseFromString(await response.text(), 'text/html').querySelector('.status-banner');
  if (next) banner.replaceWith(next);
}

async function refreshRunButton() {
  if (!button || runButtonLabel === 'Daily schedule only' || runStatusPending || runRequestPending) return;
  runStatusPending = true;
  try {
    const response = await fetch('/api/run-status', {credentials:'same-origin', cache:'no-store',
      signal:AbortSignal.timeout(8000)});
    if (!response.ok) throw Error('Status unavailable');
    const state = await response.json();
    if (state.ok !== true || typeof state.running !== 'boolean' || typeof state.queued !== 'boolean') throw Error('Invalid status');
    if (runRequestPending) return;
    const blocked = state.blocked === true;
    button.disabled = state.running || state.queued || blocked;
    button.textContent = state.running ? 'Scan running…' : blocked ? 'Review required' : state.queued ? 'Scan queued…' : runButtonLabel;
    if (blocked && !state.running) document.getElementById('run-result').textContent =
      'The scheduler is blocked or has an uncertain outcome. Review the retained operation and settings before another scan. The previous attempt is historical.';
    else if (state.running || state.queued) document.getElementById('run-result').textContent =
      state.running ? scanProgressText(state.progress) : 'A scan is queued.';
    else if (button.dataset.wasBusy === 'true') document.getElementById('run-result').textContent = runDefaultHint;
    button.dataset.wasBusy = String(state.running || state.queued || blocked);
    refreshStatusBanner(state).catch(() => {});  // Tried again at the next status check.
  } catch (error) {
    // Leave the button's current state alone if the status check fails.
    if (button.dataset.wasBusy === 'true') document.getElementById('run-result').textContent =
      'Scan status could not be refreshed. The last observed busy state is retained; completion is unverified.';
  } finally { runStatusPending = false; }
}
if (button) {
  refreshRunButton();
  setInterval(refreshRunButton, 5000);
}
button?.addEventListener('click', async () => {
  const live=button.dataset.live === 'true';
  const message=live ? ('Run a live scan now? This can move ' + (button.dataset.libraryLimit === '5' ? (libraryNames.join('|') === 'Movies|TV Shows' ? 'up to five Movies and five TV shows (' : 'up to five titles in each library (') + button.dataset.actionLimit + ' total maximum)' : button.dataset.actionLimit === '2' ? 'one Movie and one TV show' : 'one title') + '. Live scans must start at least 15 minutes apart, and another scan cannot run concurrently. ' + (button.dataset.deletion === 'true' ? 'Removal deletion is ENABLED: up to one entire title per library can be deleted through Radarr/Sonarr. The auditor cannot restore deleted files.' : 'Permanent deletion is disabled.') + (button.dataset.orphanCleanup === 'true' ? ' Verified metadata-only orphan folders may be moved to recoverable quarantine.' : '')) : 'Start an audit using your saved configuration? In Live Mode this may move or delete media.';
  if (button.dataset.preview !== 'true' && !confirm(message)) return;
  runRequestPending = true;
  button.disabled = true;
  const output = document.getElementById('run-result');
  output.textContent = 'Requesting audit…';
  try {
    const response = await fetch('/api/run-now', {method:'POST', credentials:'same-origin',
      ...(live ? {headers:{'Content-Type':'application/json'},body:JSON.stringify({run_live_scan:true})} : {})});
    const data = await response.json();
    output.textContent = data.message || 'Request failed.';
    if (data.next_allowed_at) output.textContent += ' Next eligible: ' + new Date(data.next_allowed_at).toLocaleString();
    if (response.status === 401) output.textContent = 'Please open Settings to sign in, then try again.';
  } catch (error) { output.textContent = 'Unable to request an audit.'; }
  finally { runRequestPending = false; await refreshRunButton(); }
});

// Reuse the Library stage and Details controls when navigating from Overview.
document.querySelectorAll('[data-open-workspace]').forEach(button =>
  button.addEventListener('click', () => openSection(button.dataset.openWorkspace)));
document.querySelectorAll('[data-open-title]').forEach(button => button.addEventListener('click', () => {
  document.getElementById('library-search').value = '';
  openSection(libraryLabels[button.dataset.library] || lastLibrary);
  const section = activeLibrary();
  const stageButton = Array.from(section.querySelectorAll('[data-stage-tab]')).find(tab =>
    tab.dataset.stageTab === button.dataset.library + ':' + button.dataset.stage);
  stageButton.click();
  const row = Array.from(section.querySelectorAll('[data-media-title]')).find(item =>
    item.dataset.mediaTitle === button.dataset.openTitle && item.getClientRects().length);
  row?.querySelector('.inspect-title').click();
}));

// Page through the history already on screen. Do not poll or rerun requests.
const historyEntries = Array.from(document.querySelectorAll('[data-history-result]'));
if (historyEntries.length) {
  const resultFilter = document.getElementById('history-filter');
  const previous = document.getElementById('history-previous');
  const next = document.getElementById('history-next');
  let historyPage = 0;
  function renderHistory() {
    const matching = historyEntries.filter(entry => resultFilter.value === 'all' || entry.dataset.historyResult === resultFilter.value);
    const pages = Math.max(1, Math.ceil(matching.length / 5));
    historyPage = Math.max(0, Math.min(historyPage, pages - 1));
    const visible = new Set(matching.slice(historyPage * 5, historyPage * 5 + 5));
    historyEntries.forEach(entry => {entry.hidden = !visible.has(entry);});
    document.getElementById('history-page-status').textContent = matching.length ?
      'Showing ' + (historyPage * 5 + 1) + '–' + Math.min(historyPage * 5 + 5, matching.length) + ' of ' + matching.length + ' attempts' : '0 matching attempts';
    document.getElementById('history-no-results').hidden = matching.length !== 0;
    previous.disabled = historyPage === 0;
    next.disabled = historyPage >= pages - 1;
  }
  resultFilter.addEventListener('change', () => {historyPage = 0; renderHistory();});
  previous.addEventListener('click', () => {historyPage--; renderHistory();});
  next.addEventListener('click', () => {historyPage++; renderHistory();});
  renderHistory();
}
