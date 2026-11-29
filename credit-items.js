(() => {
  function connectDates(entry, onChange) {
    const start = entry.querySelector('[data-credit-start]');
    const end = entry.querySelector('[data-credit-end]');
    const latestStart = start.max;
    const earliestEnd = end.min;
    const updateBounds = () => {
      start.max = end.value && (!latestStart || end.value < latestStart) ? end.value : latestStart;
      end.min = start.value && (!earliestEnd || start.value > earliestEnd) ? start.value : earliestEnd;
    };
    const update = () => {
      updateBounds();
      onChange?.();
    };
    for (const input of [start, end]) {
      input.addEventListener('input', update);
      input.addEventListener('change', update);
    }
    updateBounds();
  }

  function completeMonths(start, end) {
    const [startYear, startMonth, startDay] = start.split('-').map(Number);
    const [endYear, endMonth, endDay] = end.split('-').map(Number);
    const afterEnd = new Date(0);
    afterEnd.setUTCFullYear(endYear, endMonth - 1, endDay + 1);
    const year = afterEnd.getUTCFullYear();
    const month = afterEnd.getUTCMonth();
    const monthEnd = new Date(0);
    monthEnd.setUTCFullYear(year, month + 1, 0);
    const anniversaryDay = Math.min(startDay, monthEnd.getUTCDate());
    const months = (year - startYear) * 12 + month + 1 - startMonth;
    return months - Number(afterEnd.getUTCDate() < anniversaryDay);
  }

  function connectRows(form, kind, connectRow, updateScores) {
    const selector = (field) => `[data-${kind}-${field}]`;
    const rows = form.querySelector(selector('rows'));
    const template = form.querySelector(selector('template'));
    const add = form.querySelector(selector('add'));
    const limit = Number(form.getAttribute(`data-${kind}-limit`));
    const update = () => updateScores?.(rows.children);

    function updateRows() {
      add.disabled = rows.children.length >= limit;
      for (const row of rows.children) {
        row.querySelector(selector('remove')).hidden = rows.children.length === 1;
      }
      update();
    }

    for (const row of rows.children) connectRow?.(row, update);
    add.hidden = false;
    updateRows();

    add.addEventListener('click', () => {
      if (rows.children.length >= limit) return;
      const row = template.content.firstElementChild.cloneNode(true);
      rows.append(row);
      connectRow?.(row, update);
      updateRows();
      row.querySelector(selector('name')).focus();
    });

    rows.addEventListener('click', (event) => {
      if (!(event.target instanceof Element)) return;
      const remove = event.target.closest(selector('remove'));
      if (!remove || rows.children.length === 1) return;
      const row = remove.closest(selector('row'));
      const next = row.nextElementSibling || row.previousElementSibling;
      row.remove();
      updateRows();
      next.querySelector(selector('name')).focus();
    });
  }

  function connectMentees(form) {
    const total = form.querySelector('[data-mentee-total]');
    const zeroNotice = form.hasAttribute('data-mentee-admin') ? null : form.querySelector('[data-mentee-zero]');

    function connectMentee(row, update) {
      connectDates(row, update);
      const name = row.querySelector('[data-mentee-name]');
      name.addEventListener('input', update);
      name.addEventListener('change', update);
    }

    function updateScores(rows) {
      const periodsByName = new Map();
      const conflictingRows = new Set();
      let totalMonths = 0;
      let validRows = 0;
      for (const row of rows) {
        const start = row.querySelector('[data-credit-start]');
        const end = row.querySelector('[data-credit-end]');
        const output = row.querySelector('[data-mentee-points]');
        row.querySelector('[data-mentee-overlap]').hidden = true;
        end.setCustomValidity('');
        if (!start.value || !end.value || !start.validity.valid || !end.validity.valid) {
          output.value = '—';
          continue;
        }
        const months = completeMonths(start.value, end.value);
        output.value = `${months} 个月 · ${months / 2} 分`;
        totalMonths += months;
        validRows += 1;

        const name = row.querySelector('[data-mentee-name]').value
          .normalize('NFKC').replace(/[\p{White_Space}\u001c-\u001f]/gu, '').toLowerCase();
        if (!name) continue;
        const periods = periodsByName.get(name) || [];
        for (const period of periods) {
          if (start.value <= period.end && period.start <= end.value) {
            conflictingRows.add(row);
            conflictingRows.add(period.row);
          }
        }
        periods.push({row, start: start.value, end: end.value});
        periodsByName.set(name, periods);
      }

      for (const row of conflictingRows) {
        const note = row.querySelector('[data-mentee-overlap]');
        note.hidden = false;
        row.querySelector('[data-credit-end]').setCustomValidity(note.textContent.trim());
      }
      if (total) total.value = validRows ? `${totalMonths / 2} 分` : '—';
      if (!zeroNotice) return;

      const isZero = conflictingRows.size === 0 && validRows > 0 && validRows === rows.length && totalMonths === 0;
      zeroNotice.hidden = !isZero;
      if (isZero) {
        rows[0].querySelector('[data-credit-end]').setCustomValidity(zeroNotice.textContent.trim());
      }
    }

    connectRows(form, 'mentee', connectMentee, updateScores);
  }

  function connectInterviews(form) {
    const total = form.querySelector('[data-interview-total]');

    function connectName(row, update) {
      const input = row.querySelector('[data-interview-name]');
      input.addEventListener('input', update);
      input.addEventListener('change', update);
    }

    function updateScores(rows) {
      let filled = 0;
      for (const row of rows) {
        if (row.querySelector('[data-interview-name]').value.trim()) filled += 1;
      }
      total.value = filled ? `${filled / 2} 分` : '—';
    }

    connectRows(form, 'interview', connectName, updateScores);
  }

  function connectProjectScore(entry, score) {
    const start = entry.querySelector('[data-credit-start]');
    const end = entry.querySelector('[data-credit-end]');
    const total = score.querySelector('[data-project-total]');
    const note = score.querySelector('[data-project-note]');
    const rate = Number(score.dataset.projectRate);
    const requiredMonths = Number(score.dataset.projectRequiredMonths || 0);

    function updateScore() {
      end.setCustomValidity('');
      note.hidden = true;
      if (!start.value || !end.value || !start.validity.valid || !end.validity.valid) {
        total.value = '—';
        return;
      }

      const months = completeMonths(start.value, end.value);
      const invalidDuration = requiredMonths ? months !== requiredMonths : months === 0;
      const points = requiredMonths && invalidDuration ? '—' : `${months * rate} 分`;
      total.value = `${months} 个月 · ${points}`;
      if (invalidDuration) {
        note.hidden = false;
        end.setCustomValidity(note.textContent.trim());
      }
    }

    connectDates(entry, updateScore);
    updateScore();
  }

  function connectEntry(entry) {
    const project = entry.querySelector('[data-project-score]');
    if (project) {
      connectProjectScore(entry, project);
      return;
    }

    const mentees = entry.querySelector('[data-mentee-form]');
    if (mentees) {
      connectMentees(mentees);
    } else {
      connectDates(entry);
      const interviews = entry.querySelector('[data-interview-form]');
      if (interviews) connectInterviews(interviews);
      const papers = entry.querySelector('[data-paper-form]');
      if (papers) connectRows(papers, 'paper');
    }
  }

  function connectPicker(picker) {
    const basket = picker.querySelector('#credit-basket');
    const entries = basket.querySelector('[data-credit-entries]');
    const basketTitle = basket.querySelector('#credit-basket-title');
    const empty = basket.querySelector('[data-credit-empty]');
    const submit = basket.querySelector('button[type="submit"]');
    const basketLink = picker.querySelector('[data-credit-basket-link]');
    const count = basketLink.querySelector('[data-credit-count]');
    const feedback = picker.querySelector('[data-credit-feedback]');
    const choices = new Map(Array.from(picker.querySelectorAll('[data-credit-add]'), (button) => [button.dataset.creditAdd, button]));
    const selected = new Map();

    function updateBasket() {
      count.textContent = String(selected.size);
      empty.hidden = selected.size > 0;
      basketLink.hidden = selected.size === 0;
      submit.disabled = selected.size === 0;
    }

    function showChoiceState(key) {
      const button = choices.get(key);
      const added = selected.has(key);
      button.textContent = added ? '已添加' : '添加';
      button.setAttribute('aria-disabled', String(added));
      const label = button.closest('.credit-choice').querySelector('strong').textContent;
      button.setAttribute('aria-label', `${button.textContent} ${label}`);
    }

    function register(entry) {
      const key = entry.dataset.creditEntry;
      selected.set(key, entry);
      entry.querySelector('[data-credit-remove]').hidden = false;
      connectEntry(entry);
      showChoiceState(key);
    }

    entries.querySelectorAll('[data-credit-entry]').forEach(register);
    for (const button of choices.values()) button.hidden = false;
    updateBasket();

    picker.addEventListener('click', (event) => {
      if (!(event.target instanceof Element)) return;
      const add = event.target.closest('[data-credit-add]');
      if (add) {
        if (selected.has(add.dataset.creditAdd)) return;
        const template = add.closest('.credit-choice').querySelector('template');
        const entry = template.content.firstElementChild.cloneNode(true);
        entries.append(entry);
        register(entry);
        updateBasket();
        feedback.textContent = `已添加 ${entry.querySelector('legend').textContent}。`;
        return;
      }

      const remove = event.target.closest('[data-credit-remove]');
      if (remove) {
        const entry = remove.closest('[data-credit-entry]');
        const next = entry.nextElementSibling || entry.previousElementSibling;
        const key = entry.dataset.creditEntry;
        const label = entry.querySelector('legend').textContent;
        selected.delete(key);
        entry.remove();
        showChoiceState(key);
        updateBasket();
        feedback.textContent = `已移除 ${label}。`;
        (next?.querySelector('[data-credit-remove]') || basketTitle).focus();
      }
    });
  }

  function connectAdminEditor(editor) {
    const item = editor.querySelector('[data-admin-credit-item]');
    const fields = editor.querySelector('[data-admin-credit-entry]');
    const original = fields.querySelector('[data-credit-entry]');
    const drafts = new Map([[original.dataset.creditEntry, original]]);
    const templates = new Map(Array.from(editor.querySelectorAll('[data-admin-credit-template]'),
      (template) => [template.dataset.adminCreditTemplate, template]));
    connectEntry(original);

    item.addEventListener('change', () => {
      const key = item.value;
      const draft = drafts.get(key);
      if (draft) {
        fields.replaceChildren(draft);
        return;
      }

      const template = templates.get(key);
      if (!template) return;
      const entry = template.content.firstElementChild.cloneNode(true);
      fields.replaceChildren(entry);
      connectEntry(entry);
      drafts.set(key, entry);
    });

    const scoreGroups = editor.querySelectorAll('[data-review-score]');
    function updateScoreMode() {
      const mode = editor.querySelector('input[name="score_mode"]:checked')?.value;
      for (const group of scoreGroups) {
        const active = group.dataset.reviewScore === mode;
        group.hidden = !active;
        group.querySelector('input').disabled = !active;
      }
    }

    for (const option of editor.querySelectorAll('input[name="score_mode"]')) {
      option.addEventListener('change', updateScoreMode);
    }
    updateScoreMode();
  }

  const picker = document.querySelector('[data-credit-picker]');
  if (picker) connectPicker(picker);

  const editedEntry = document.querySelector('[data-credit-editor] [data-credit-entry]');
  if (editedEntry) connectEntry(editedEntry);

  const adminEditor = document.querySelector('[data-admin-credit-editor]');
  if (adminEditor) connectAdminEditor(adminEditor);
})();
