function draftPrefix(user) {
  return 'gigalegs:gym-draft:' + user + ':';
}

function readDraft(key) {
  try {
    return JSON.parse(localStorage.getItem(key));
  } catch {
    return null;
  }
}

function showStatus(element, message) {
  element.textContent = message;
  element.hidden = !message;
}

function showDraftLinks(section) {
  const prefix = draftPrefix(section.dataset.user);
  const list = section.querySelector('ul');
  list.replaceChildren();
  try {
    for (const key of Object.keys(localStorage).sort().reverse()) {
      if (!key.startsWith(prefix)) continue;
      const match = key.slice(prefix.length).match(/^(\/do\/[^/]+):(\d{4}-\d{2}-\d{2})$/);
      const draft = readDraft(key);
      if (!match || !draft) continue;
      const [, path, day] = match;
      const link = document.createElement('a');
      link.href = path + '?day=' + day;
      link.textContent = 'Resume ' + draft.title + ' · ' + (draft.fields.day || day);
      const item = document.createElement('li');
      item.append(link);
      list.append(item);
    }
  } catch {
    // Browser storage can be unavailable.
  }
  section.hidden = !list.children.length;
}

function restoreFields(inputs, values) {
  for (const input of inputs) {
    if (!Object.hasOwn(values, input.name)) continue;
    if (input.type === 'checkbox') input.checked = values[input.name];
    else input.value = values[input.name];
  }
}

function inputValue(input) {
  return input.type === 'checkbox' ? input.checked : input.value;
}

function setupGym(form) {
  const { user, day, title } = form.dataset;
  const key = draftPrefix(user) + location.pathname + ':' + day;
  const stored = readDraft(key);
  const draft = stored ?? { title, fields: {}, exercises: {} };
  const draftStatus = form.querySelector('#gym-draft-status');
  const saveStatus = form.querySelector('#gym-save-status');
  const saveButton = form.querySelector('button[type="submit"]');
  const pending = new Set();
  const unrestored = new Set();
  let saving = false;
  let saved = false;

  function persistDraft() {
    try {
      localStorage.setItem(key, JSON.stringify(draft));
      showStatus(draftStatus, 'Draft saved on this device.');
    } catch {
      showStatus(draftStatus, 'Device storage is unavailable. Keep this workout open until you save.');
    }
  }

  function refreshSaveButton() {
    saveButton.disabled = saving || pending.size > 0 || unrestored.size > 0;
  }

  function cardDraft(card) {
    return draft.exercises[card.dataset.slot] ??= { option: card.dataset.option, values: {} };
  }

  async function swapExercise(card, option, restoring = false) {
    const slot = card.dataset.slot;
    const status = card.querySelector('[data-exercise-status]');
    const select = card.querySelector('select');
    const restoreFocus = !restoring && select === document.activeElement;
    pending.add(slot);
    refreshSaveButton();
    card.inert = true;
    showStatus(status, '');
    try {
      const query = new URLSearchParams({ day, option });
      const response = await fetch(form.action + '/' + encodeURIComponent(slot) + '?' + query);
      if (!response.ok) throw new Error('Exercise unavailable');
      const template = document.createElement('template');
      template.innerHTML = await response.text();
      const replacement = template.content.querySelector('[data-slot]');
      if (replacement?.dataset.slot !== slot || replacement.dataset.option !== option) {
        throw new Error('Unexpected exercise');
      }

      const entry = cardDraft(card);
      entry.option = option;
      restoreFields(replacement.querySelectorAll('input'), entry.values[option] ?? {});
      card.replaceWith(replacement);
      unrestored.delete(slot);
      if (!restoring) persistDraft();
      if (restoreFocus) replacement.querySelector('select').focus({ preventScroll: true });
    } catch {
      select.value = card.dataset.option;
      if (restoring) unrestored.add(slot);
      showStatus(status, restoring
        ? 'Couldn’t restore ' + option + '. Select it again to retry.'
        : 'Couldn’t switch exercises. Your entries are still here. Try again.');
    } finally {
      card.inert = false;
      pending.delete(slot);
      refreshSaveButton();
    }
  }

  function recordInput(event) {
    const input = event.target;
    if (!(input instanceof HTMLInputElement) || !input.name) return;
    const card = input.closest('[data-slot]');
    if (card) {
      const entry = cardDraft(card);
      // Record the visible working weights as well as the manually entered values.
      entry.values[card.dataset.option] = Object.fromEntries(
        Array.from(card.querySelectorAll('input'), field => [field.name, inputValue(field)])
      );
    } else {
      draft.fields[input.name] = inputValue(input);
    }
    persistDraft();
  }

  const headerInputs = form.querySelectorAll('input:not([data-slot] input)');
  const cards = form.querySelectorAll('[data-slot]');
  // Upgrade a draft from the old logger if this tab still has it.
  if (!stored) {
    const legacyKey = 'gym-draft:' + location.pathname + ':' + day;
    try {
      const legacy = JSON.parse(sessionStorage.getItem(legacyKey));
      if (legacy) {
        const legacyFields = inputs => Object.fromEntries(
          Array.from(inputs).filter(input => Object.hasOwn(legacy, input.name))
            .map(input => [input.name, legacy[input.name]])
        );
        draft.fields = legacyFields(headerInputs);
        for (const card of cards) {
          cardDraft(card).values[card.dataset.option] = legacyFields(card.querySelectorAll('input'));
        }
        persistDraft();
        if (localStorage.getItem(key)) sessionStorage.removeItem(legacyKey);
      }
    } catch {
      // Storage availability varies by browser.
    }
  }
  restoreFields(headerInputs, draft.fields);
  if (stored) showStatus(draftStatus, 'Draft restored from this device.');

  for (const card of cards) {
    const entry = draft.exercises[card.dataset.slot];
    if (!entry) continue;
    if (entry.option === card.dataset.option) {
      restoreFields(card.querySelectorAll('input'), entry.values[entry.option] ?? {});
    } else {
      swapExercise(card, entry.option, true);
    }
  }

  form.addEventListener('input', recordInput);
  form.addEventListener('change', event => {
    const select = event.target;
    if (select instanceof HTMLSelectElement) {
      swapExercise(select.closest('[data-slot]'), select.value);
    }
  });

  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (saveButton.disabled) return;
    const data = new FormData(form);
    const snapshot = JSON.stringify(draft);
    saving = true;
    refreshSaveButton();
    form.inert = true;
    showStatus(saveStatus, 'Saving session…');
    try {
      const response = await fetch(form.action, {
        method: 'POST',
        headers: { Accept: 'application/json' },
        body: data,
      });
      if (!response.ok) throw new Error('Session save failed');
      const { url } = await response.json();
      saved = true;
      try {
        if (localStorage.getItem(key) === snapshot) localStorage.removeItem(key);
      } catch {
        // The server has already recorded the session.
      }
      location.assign(url);
    } catch {
      saving = false;
      form.inert = false;
      refreshSaveButton();
      showStatus(saveStatus, 'Couldn’t confirm the save. Check History before trying again.');
    }
  });

  window.addEventListener('pageshow', event => {
    if (event.persisted && saved) location.reload();
  });
}

const gymForm = document.getElementById('gymform');
if (gymForm) setupGym(gymForm);
const gymDrafts = document.getElementById('gym-drafts');
if (gymDrafts) {
  showDraftLinks(gymDrafts);
  window.addEventListener('pageshow', () => showDraftLinks(gymDrafts));
}
