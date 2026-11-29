(() => {
  const picker = document.querySelector('[data-credit-picker]');
  if (!picker) return;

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

  function connectMentees(form) {
    const rows = form.querySelector('[data-mentee-rows]');
    const template = form.querySelector('[data-mentee-template]');
    const add = form.querySelector('[data-mentee-add]');
    const total = form.querySelector('[data-mentee-total]');
    const zeroNotice = form.querySelector('[data-mentee-zero]');
    const limit = Number(form.dataset.menteeLimit);

    function updateScores() {
      let totalMonths = 0;
      let validRows = 0;
      for (const row of rows.children) {
        const start = row.querySelector('[data-credit-start]');
        const end = row.querySelector('[data-credit-end]');
        const output = row.querySelector('[data-mentee-points]');
        end.setCustomValidity('');
        if (!start.value || !end.value || !start.validity.valid || !end.validity.valid) {
          output.value = '—';
          continue;
        }
        const months = completeMonths(start.value, end.value);
        output.value = `${months} 个月 · ${months / 2} 分`;
        totalMonths += months;
        validRows += 1;
      }
      total.value = validRows ? `${totalMonths / 2} 分` : '—';
      const isZero = validRows > 0 && validRows === rows.children.length && totalMonths === 0;
      zeroNotice.hidden = !isZero;
      if (isZero) {
        rows.firstElementChild.querySelector('[data-credit-end]').setCustomValidity(zeroNotice.textContent.trim());
      }
    }

    function updateRows() {
      add.disabled = rows.children.length >= limit;
      for (const row of rows.children) {
        row.querySelector('[data-mentee-remove]').hidden = rows.children.length === 1;
      }
      updateScores();
    }

    for (const row of rows.children) connectDates(row, updateScores);
    add.hidden = false;
    updateRows();

    add.addEventListener('click', () => {
      if (rows.children.length >= limit) return;
      const row = template.content.firstElementChild.cloneNode(true);
      rows.append(row);
      connectDates(row, updateScores);
      updateRows();
      row.querySelector('[data-mentee-name]').focus();
    });

    rows.addEventListener('click', (event) => {
      if (!(event.target instanceof Element)) return;
      const remove = event.target.closest('[data-mentee-remove]');
      if (!remove || rows.children.length === 1) return;
      const row = remove.closest('[data-mentee-row]');
      const next = row.nextElementSibling || row.previousElementSibling;
      row.remove();
      updateRows();
      next.querySelector('[data-mentee-name]').focus();
    });
  }

  function register(entry) {
    const key = entry.dataset.creditEntry;
    selected.set(key, entry);
    entry.querySelector('[data-credit-remove]').hidden = false;
    const mentees = entry.querySelector('[data-mentee-form]');
    if (mentees) connectMentees(mentees);
    else connectDates(entry);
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
})();
