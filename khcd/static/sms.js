/* sms.js — trang GỬI SMS: chọn tất cả, đếm tin, xác nhận hủy. CSP: không inline. */
(() => {
  const chon = document.getElementById('sm-chon');
  if (chon) {
    const template = document.getElementById('sm-candidate-rows');
    const source = template?.content.querySelector('tbody'), pageBody = document.querySelector('[data-sm-page]');
    const all = document.querySelector('[data-all]'), btn = chon.querySelector('[data-submit]'), count = chon.querySelector('[data-count]');
    const exportForm = document.getElementById('sm-export'), exportBtn = exportForm?.querySelector('[data-export]');
    const pages = document.querySelector('[data-sm-pages]'), pageLabel = document.querySelector('[data-sm-page-label]');
    const PAGE_SIZE = 50, selected = new Set(); let page = 0;
    const rows = source ? [...source.querySelectorAll('tr')] : [];
    const eligible = [...source.querySelectorAll('input[data-pick]')].map(input => input.value);
    const render = () => {
      if (!pageBody) return;
      const totalPages = Math.max(1, Math.ceil(rows.length / PAGE_SIZE)); page = Math.max(0, Math.min(page, totalPages - 1));
      const fragment = document.createDocumentFragment();
      rows.slice(page * PAGE_SIZE, (page + 1) * PAGE_SIZE).forEach(row => {
        const copy = row.cloneNode(true), input = copy.querySelector('input[data-pick]');
        copy.querySelectorAll('details.sm-mute').forEach(popup => popup.removeAttribute('open'));
        if (input) { input.checked = selected.has(input.value); input.addEventListener('change', () => {
          input.checked ? selected.add(input.value) : selected.delete(input.value); sync();
        }); }
        fragment.append(copy);
      });
      pageBody.replaceChildren(fragment);
      if (pages) pages.hidden = rows.length <= PAGE_SIZE;
      if (pageLabel) pageLabel.textContent = `Trang ${page + 1}/${totalPages} · ${rows.length} phiếu`;
      const prev = document.querySelector('[data-sm-prev]'), next = document.querySelector('[data-sm-next]');
      if (prev) prev.disabled = page === 0; if (next) next.disabled = page >= totalPages - 1;
      sync();
    };
    const sync = () => {
      if (count) count.textContent = selected.size;
      if (btn) btn.disabled = !selected.size;
      if (exportBtn) exportBtn.disabled = !selected.size;
      if (all) { all.checked = eligible.length > 0 && eligible.every(id => selected.has(id)); all.indeterminate = selected.size > 0 && !all.checked; }
    };
    document.querySelector('[data-sm-prev]')?.addEventListener('click', () => { page--; render(); });
    document.querySelector('[data-sm-next]')?.addEventListener('click', () => { page++; render(); });
    if (all) all.addEventListener('change', () => { selected.clear(); if (all.checked) eligible.forEach(id => selected.add(id)); render(); });
    render();
    chon.addEventListener('submit', e => {
      if (!selected.size) { e.preventDefault(); return; }
      chon.querySelectorAll('[data-sm-selected]').forEach(el => el.remove());
      selected.forEach(id => { const input = document.createElement('input'); input.type='hidden'; input.name='loan'; input.value=id; input.dataset.smSelected='1'; chon.append(input); });
    });
    exportForm?.addEventListener('submit', e => {
      if (!selected.size) { e.preventDefault(); return; }
      exportForm.querySelectorAll('[data-sm-selected]').forEach(el => el.remove());
      selected.forEach(id => { const input = document.createElement('input'); input.type='hidden'; input.name='loan'; input.value=id; input.dataset.smSelected='1'; exportForm.append(input); });
    });
  }
  document.addEventListener('click', event => {
    document.querySelectorAll('details.sm-mute[open]').forEach(popup => {
      if (!popup.contains(event.target)) popup.open = false;
    });
  });
  document.addEventListener('toggle', event => {
    const current = event.target;
    if (!current.matches?.('details.sm-mute') || !current.open) return;
    document.querySelectorAll('details.sm-mute[open]').forEach(popup => {
      if (popup !== current) popup.open = false;
    });
  }, true);
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape') document.querySelectorAll('details.sm-mute[open]').forEach(popup => { popup.open = false; });
  });
  const bulk = document.getElementById('sm-bulk');
  if (bulk) {
    const picks = [...document.querySelectorAll('[data-pick-msg]')], all = document.querySelector('[data-all-msg]'), btns = [...bulk.querySelectorAll('[data-bulk]')], count = bulk.querySelector('[data-bulk-count]');
    const sync = () => { const n = picks.filter(p => p.checked).length; if (count) count.textContent = n; btns.forEach(b => { b.disabled = !n; }); if (all) { all.checked = !!n && n === picks.length; all.indeterminate = n > 0 && n < picks.length; } };
    picks.forEach(p => p.addEventListener('change', sync));
    if (all) all.addEventListener('change', () => { picks.forEach(p => { p.checked = all.checked; }); sync(); });
    sync();
    // Hủy / XÓA nhóm: hỏi lại bằng hộp thoại chung rồi mới gửi đúng nút đã bấm (giữ formaction).
    bulk.querySelectorAll('[data-confirm-btn]').forEach(b => b.addEventListener('click', async e => {
      if (b.dataset.ok) { delete b.dataset.ok; return; }
      e.preventDefault();
      const ok = window.KHDialog ? await KHDialog.confirm({ title: b.dataset.confirmBtn, danger: true }) : confirm(b.dataset.confirmBtn);
      if (ok) { b.dataset.ok = '1'; bulk.requestSubmit ? bulk.requestSubmit(b) : b.click(); }
    }));
    bulk.addEventListener('submit', e => { const sub = e.submitter; if (sub && !sub.hasAttribute('formaction') && !bulk.querySelector('[name=gio]').value) e.preventDefault(); });
  }
  document.querySelectorAll('[data-auto-submit]').forEach(el => el.addEventListener('change', () => el.form.submit()));
  // XEM: dựng đúng nội dung tin ZNS (mẫu 635511) từ 6 biến đã chụp của dòng — chỉ gán textContent, không innerHTML.
  const xem = document.getElementById('sm-xem');
  if (xem) {
    const dat = (k, v) => xem.querySelectorAll('[data-x="' + k + '"]').forEach(el => { el.textContent = v || '…'; });
    document.addEventListener('click', e => {
      const b = e.target.closest('[data-xem-tin]'); if (!b) return;
      const d = b.dataset; dat('anh_chi', d.anhChi); dat('ten', d.ten); dat('ma', d.ma); dat('ngay', d.ngay); dat('days', d.days); dat('notes', d.notes);
      dat('rule', d.rule); dat('gio', d.gio ? 'Hẹn gửi ' + d.gio : '');
      xem.showModal();
    });
    xem.addEventListener('click', e => { if (e.target === xem || e.target.closest('[data-close-xem]')) xem.close(); });
  }
  const rules = document.getElementById('sm-rules');
  if (rules) {
    document.querySelectorAll('[data-open-rules]').forEach(b => b.addEventListener('click', () => rules.showModal()));
    rules.querySelectorAll('[data-close-rules]').forEach(b => b.addEventListener('click', () => rules.close()));
  }
  document.querySelectorAll('form[data-confirm]').forEach(f => f.addEventListener('submit', async e => {
    if (f.dataset.ok) return; e.preventDefault();
    const ok = window.KHDialog ? await KHDialog.confirm({ title: f.dataset.confirm, danger: true }) : confirm(f.dataset.confirm);
    if (ok) { f.dataset.ok = '1'; f.requestSubmit ? f.requestSubmit() : f.submit(); }
  }));
})();
