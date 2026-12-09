"use strict";
const tabs = document.querySelectorAll('[data-tab]');
const panels = document.querySelectorAll('[data-panel]');
function showTab(name) {
  tabs.forEach(tab => { const active = tab.dataset.tab === name; tab.classList.toggle('selected', active); tab.setAttribute('aria-pressed', String(active)); });
  panels.forEach(panel => panel.classList.toggle('hidden-section', panel.dataset.panel !== name));
}
tabs.forEach(tab => tab.addEventListener('click', () => showTab(tab.dataset.tab)));
document.querySelectorAll('[data-test-service]').forEach(button => {
  button.addEventListener('click', async () => {
    const service = button.dataset.testService;
    const result = document.querySelector('[data-test-result="' + service + '"]');
    button.disabled = true;
    result.textContent = 'Testing…';
    result.className = 'test-result';
    try {
      const notification = button.hasAttribute('data-test-notification');
      const endpoint = notification ? '/api/test-notification/' : '/api/test-connection/';
      const headers = {'Accept': 'application/json'};
      if (notification) headers['X-Auditor-Action'] = 'test-notification';
      const response = await fetch(endpoint + service, {
        method: 'POST',
        headers,
        credentials: 'same-origin'
      });
      const data = await response.json();
      result.textContent = data.message || 'Unable to complete test.';
      result.classList.add(data.ok ? 'test-success' : 'test-failure');
    } catch (error) {
      result.textContent = 'Request failed. Please try again.';
      result.classList.add('test-failure');
    } finally {
      button.disabled = false;
    }
  });
});

const previewButton = document.getElementById('family-preview-button');
if (previewButton) previewButton.addEventListener('click', async () => {
  const box = document.getElementById('family-preview');
  previewButton.disabled = true;
  try {
    const response = await fetch('/api/family-message-preview', {headers: {'Accept': 'application/json'}, credentials: 'same-origin'});
    const data = await response.json();
    box.textContent = data.ok ? data.text : (data.message || 'The preview could not be built.');
  } catch (error) {
    box.textContent = 'Request failed. Please try again.';
  }
  box.classList.remove('hidden-section');
  previewButton.disabled = false;
});

// Track unsaved edits in this page only. Keep field values out of status text and storage.
const editor = document.getElementById('settings-form');
const draftStatus = document.getElementById('settings-draft-status');
if (editor && draftStatus) {
  const fields = Array.from(editor.querySelectorAll('[id^="field-"]'));
  const initial = new Map(fields.map(field => [field, field.value]));
  function updateDraft() {
    const paused = editor.querySelector('fieldset').disabled;
    let changed = 0;
    fields.forEach(field => {
      const dirty = field.value !== initial.get(field);
      field.closest('.setting-row').classList.toggle('draft-changed', dirty);
      if (dirty) changed++;
    });
    draftStatus.textContent = paused ? 'Editing paused until previous settings are restored.' : changed ?
      changed + (changed === 1 ? ' unsaved field edit' : ' unsaved field edits') + (editor.dataset.preview === 'true' ? ' · choose Apply Requested Settings to submit' : ' · not saved yet') : 'No unsaved field edits';
  }
  fields.forEach(field => {
    field.addEventListener('input', updateDraft);
    field.addEventListener('change', updateDraft);
  });
  updateDraft();
}

// Require a fresh warning acknowledgment every time settings are applied with deletion enabled.
const deletionSwitch = document.getElementById('field-ALLOW_PERMANENT_DELETE');
const deletionWarning = document.getElementById('removal-deletion-warning');
const deletionAck = document.getElementById('acknowledge-removal-deletion');
if (deletionSwitch && deletionWarning && deletionAck) {
  function updateDeletionWarning() {
    const on = deletionSwitch.value === 'true';
    deletionWarning.hidden = !on;
    deletionAck.required = on;
    if (!on) deletionAck.checked = false;
  }
  deletionSwitch.addEventListener('change', () => { deletionAck.checked = false; updateDeletionWarning(); });
  editor.addEventListener('submit', event => {
    if (deletionSwitch.value === 'true' && !deletionAck.checked) {
      event.preventDefault(); showTab('Safety'); deletionAck.focus();
    }
  });
  editor.addEventListener('invalid', event => {
    if (event.target === deletionAck) { showTab('Safety'); deletionAck.focus(); }
  }, true);
  updateDeletionWarning();
}

const orphanSwitch = document.getElementById('field-ORPHAN_CLEANUP_ENABLED');
const orphanWarning = document.getElementById('orphan-quarantine-warning');
const orphanAck = document.getElementById('acknowledge-orphan-quarantine');
if (editor && orphanSwitch && orphanWarning && orphanAck) {
  function updateOrphanWarning() {
    const on = orphanSwitch.value === 'true';
    orphanWarning.hidden = !on; orphanAck.required = on;
    if (!on) orphanAck.checked = false;
  }
  orphanSwitch.addEventListener('change', () => { orphanAck.checked = false; updateOrphanWarning(); });
  editor.addEventListener('submit', event => {
    if (orphanSwitch.value === 'true' && !orphanAck.checked) {
      event.preventDefault(); showTab('Safety'); orphanAck.focus();
    }
  });
  editor.addEventListener('invalid', event => {
    if (event.target === orphanAck) { showTab('Safety'); orphanAck.focus(); }
  }, true);
  updateOrphanWarning();
}

const seasonDeleteSwitch = document.getElementById('field-ALLOW_TV_SEASON_DELETE');
const seasonDeleteWarning = document.getElementById('season-deletion-warning');
const seasonDeleteAck = document.getElementById('acknowledge-season-deletion');
if (seasonDeleteSwitch && seasonDeleteWarning && seasonDeleteAck) {
  function updateSeasonDeleteWarning() {
    const enabled = seasonDeleteSwitch.value === 'true';
    seasonDeleteWarning.hidden = !enabled;
    seasonDeleteAck.required = enabled;
    if (!enabled) seasonDeleteAck.checked = false;
  }
  seasonDeleteSwitch.addEventListener('change', updateSeasonDeleteWarning);
  seasonDeleteAck.addEventListener('invalid', () => showTab('Safety'));
  updateSeasonDeleteWarning();
}

// Only show the token just entered or generated. Never load a saved secret into the page.
const apiTokenField = document.getElementById('field-INTEGRATION_API_TOKEN');
document.getElementById('generate-api-token')?.addEventListener('click', () => {
  const bytes = crypto.getRandomValues(new Uint8Array(32));
  apiTokenField.value = Array.from(bytes, byte => byte.toString(16).padStart(2,'0')).join('');
  apiTokenField.dispatchEvent(new Event('input', {bubbles:true}));
});
document.getElementById('reveal-api-token')?.addEventListener('click', () => {
  apiTokenField.type = apiTokenField.type === 'password' ? 'text' : 'password';
});

const actionTokenField = document.getElementById('field-ACTION_API_TOKEN');
document.getElementById('generate-action-token')?.addEventListener('click', () => {
  const bytes = crypto.getRandomValues(new Uint8Array(32));
  actionTokenField.value = Array.from(bytes, byte => byte.toString(16).padStart(2,'0')).join('');
  actionTokenField.dispatchEvent(new Event('input', {bubbles:true}));
});
document.getElementById('reveal-action-token')?.addEventListener('click', () => {
  actionTokenField.type = actionTokenField.type === 'password' ? 'text' : 'password';
});
