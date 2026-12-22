(() => {
  const get = id => document.getElementById(id);
  const opener = get('inventory-open');
  const dialog = get('loan-inventory');
  const touchMac = navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1;
  if (!opener || !dialog || touchMac || navigator.userAgentData?.mobile ||
      /android|iphone|ipad|ipod|mobile/i.test(navigator.userAgent)) return;

  const input = get('ki-code');
  const result = get('ki-result');
  const api = dialog.dataset.api;
  const readonly = dialog.dataset.readonly === '1';
  const highlightHold = 3000;
  const highlightFade = 650;
  const recentChecks = new Map();
  let current = null;
  let bags = [];
  let fullRevision = null;
  let liveRequest = null;
  let syncTimer;
  let page = 0;
  let before = null;
  let busy = false;
  let scanning = false;
  let scanQueue = [];

  function notify(message, tone = '') {
    result.textContent = message;
    result.dataset.tone = tone;
    result.hidden = !message;
  }

  async function request(path = '', fields, signal) {
    const options = { headers: { Accept: 'application/json' }, cache: 'no-store', signal };
    if (fields) {
      options.method = 'POST';
      options.body = new URLSearchParams({ csrf_token: dialog.dataset.csrf, ...fields });
    }
    const response = await fetch(api + path, options).catch(() => {
      throw Object.assign(Error('Mất kết nối. Kiểm tra lại kết quả vừa gửi.'), { reload: true });
    });
    if (response.redirected) throw Error('Phiên đăng nhập đã hết hạn. Tải lại trang để đăng nhập.');
    if (!response.headers.get('content-type')?.includes('application/json')) {
      throw Error('Chưa thực hiện được. Tải lại trang rồi thử lại.');
    }
    const data = await response.json();
    if (!response.ok) throw Object.assign(Error(data.error), {
      reload: data.stale || data.uncertain, gone: data.gone, invalidCode: response.status === 400
    });
    return data;
  }

  function locked() {
    return readonly || !current?.editable;
  }

  function controls() {
    const viewing = get('ki-work').hidden === false;
    get('ki-start').hidden = readonly;
    get('ki-scan').hidden = locked();
    get('ki-clear').hidden = locked();
    get('ki-finish').hidden = locked();
    get('ki-save').hidden = locked();
    get('ki-history').hidden = !viewing;
    for (const button of dialog.querySelectorAll('#ki-start button, #ki-history-rows button, .ki-actions button, #ki-bags button, #ki-history, #ki-more, #ki-close')) {
      button.disabled = busy;
    }
  }

  async function operate(task) {
    if (busy) return;
    busy = true;
    controls();
    try {
      await task();
    } catch (error) {
      if (error.gone || error.reload) {
        try {
          if (current && !error.gone) await openSession(current.id);
          else await history();
        } catch { error.message += ' Mở lại Lịch sử để đối chiếu.'; }
      }
      notify(error.message || 'Mất kết nối với KHCD. Thử lại sau khi kiểm tra kết quả.', 'error');
    } finally {
      busy = false;
      controls();
      syncWhileOpen();
    }
  }

  function button(label) {
    const node = document.createElement('button');
    node.type = 'button';
    node.className = 'btn btn-small';
    node.textContent = label;
    return node;
  }

  function empty(table, message, columns = 5) {
    const cell = table.insertRow().insertCell();
    cell.colSpan = columns;
    cell.textContent = message;
  }

  function stateLabel(row) {
    if (row.closed_at) return 'Đã chốt ' + row.closed_at + ' · ' + row.closed_by;
    return row.editable ? 'Chưa chốt' : 'Chưa chốt · Hết hạn kiểm tiếp';
  }

  async function history(append = false) {
    stopSync();
    scanQueue = [];
    current = null;
    get('ki-work').hidden = true;
    get('ki-setup').hidden = false;
    get('ki-more').hidden = true;
    const table = get('ki-history-rows');
    if (!append) table.replaceChildren();
    const data = await request(append ? '?before=' + before : '');
    for (const item of data.sessions) {
      const row = table.insertRow();
      for (const text of ['#' + item.id + ' · ' + item.started_at, item.scope_label, item.created_username, stateLabel(item)]) {
        row.insertCell().textContent = text;
      }
      for (const key of ['checked', 'missing', 'total', 'liquidation']) {
        const count = row.insertCell();
        count.className = 'right';
        const value = item.counts?.[key];
        count.textContent = value == null ? '—' : value.toLocaleString('vi');
        if (key === 'liquidation' && value > 0) count.classList.add('ki-history-urgent');
      }
      const action = button(item.editable && !readonly ? 'Kiểm tiếp' : 'Xem');
      action.addEventListener('click', () => operate(() => openSession(item.id)));
      const actions = document.createElement('div');
      actions.className = 'ki-history-actions';
      actions.append(action);
      if (!item.closed_at && !readonly) {
        const remove = button('Xóa');
        remove.classList.add('ki-delete-draft');
        remove.setAttribute('aria-label', `Xóa phiên #${item.id}`);
        remove.addEventListener('click', () => operate(async () => {
          if (!await KHDialog.confirm({ title: `Xóa phiên kiểm kê #${item.id}?`,
            message: 'Danh sách bao và các lượt quét của phiên này sẽ bị xóa.', danger: true })) return;
          await request(`/${item.id}/delete`, { revision: item.revision });
          await history();
          notify(`Đã xóa phiên kiểm kê #${item.id}.`, 'good');
          get('ki-history-title').focus();
        }));
        actions.append(remove);
      }
      row.insertCell().append(actions);
    }
    if (!table.rows.length) empty(table, 'Chưa có phiên kiểm kê.', 9);
    get('ki-more').hidden = !data.more;
    before = data.sessions.at(-1)?.id;
  }

  function assetText(item) {
    const weight = item.weight ? ` · ${item.weight} ${item.unit || ''}` : '';
    return item.description + (item.code ? ' · ' + item.code : '') + weight;
  }

  function bagStatus(bag) {
    return bag.overdue_days > 0 ? `Quá hẹn +${bag.overdue_days} ngày` : (bag.reminder_status || bag.status);
  }

  function bagDetails(bag) {
    const result = [bagStatus(bag), bag.safe];
    if (bag.liquidation_days != null) {
      result.push(`Cần thanh lý · +${bag.liquidation_days} ngày so với hạn chót ${bag.liquidation_cutoff} ngày quá hẹn`);
    }
    return result.concat(bag.warnings, bag.items.map(assetText));
  }

  function displayBag(bag) {
    const last = get('ki-last');
    last.textContent = [bag.sku, ...bagDetails(bag)].join(' · ');
    last.title = last.textContent;
    last.hidden = false;
  }

  function bagKey(bag) {
    return `${bag.source}:${bag.id}`;
  }

  function rememberNewChecks(nextBags) {
    const previous = new Map(bags.filter(bag => bag.checked_at).map(bag => [bagKey(bag), bag.check_key || bag.checked_at]));
    const stamp = performance.now();
    for (const bag of nextBags) {
      if (bag.checked_at && previous.get(bagKey(bag)) !== (bag.check_key || bag.checked_at)) {
        recentChecks.set(bagKey(bag), stamp);
      }
    }
  }

  function renderTable() {
    const now = performance.now();
    const fade = matchMedia('(prefers-reduced-motion: reduce)').matches ? 0 : highlightFade;
    const duration = highlightHold + fade;
    for (const [key, stamp] of recentChecks) {
      if (now - stamp >= duration) recentChecks.delete(key);
    }
    const filter = get('ki-filter').value;
    const pageSize = filter === 'checked' ? 100 : 50;
    const query = get('ki-search').value.trim().toLocaleUpperCase('vi');
    const subset = bags.filter(bag => (filter === 'all' || Boolean(bag.checked_at) === (filter === 'checked')) &&
      (!query || bag.sku.toLocaleUpperCase('vi').includes(query)));
    const pages = Math.max(1, Math.ceil(subset.length / pageSize));
    page = Math.min(page, pages - 1);
    const body = get('ki-bags');
    body.replaceChildren();
    for (const bag of subset.slice(page * pageSize, (page + 1) * pageSize)) {
      const row = body.insertRow();
      const code = button(bag.sku);
      code.classList.add('ki-bag-code');
      code.title = 'Xem chi tiết ' + bag.sku;
      code.addEventListener('click', () => {
        const details = bagDetails(bag);
        if (bag.checked_at) details.push(bag.checked_at, bag.checked_by, bag.method === 'manual' ? 'Nhập tay' : 'Máy quét');
        KHDialog.notify({ title: bag.sku, message: details.filter(Boolean).join(' · ') });
      });
      row.insertCell().append(code);
      const safe = row.insertCell();
      safe.textContent = bag.safe;
      safe.title = bag.safe;
      const status = row.insertCell();
      status.textContent = bagStatus(bag);
      if (bag.liquidation_days != null) {
        const alert = document.createElement('span');
        alert.className = 'ki-liquidation';
        alert.textContent = `Cần thanh lý · +${bag.liquidation_days} ngày`;
        status.append(' · ', alert);
      }
      if (bag.warnings.length) status.append(' · ' + bag.warnings.join(' · '));
      status.title = bagDetails(bag).join(' · ');
      status.classList.toggle('ki-warn', bag.warnings.length > 0 || bag.overdue_days > 0);
      const recorded = row.insertCell();
      recorded.textContent = 'Chưa kiểm';
      if (bag.checked_at) {
        const [date, time] = bag.checked_at.split(' ');
        const method = bag.method === 'manual' ? 'Nhập tay' : 'Quét';
        recorded.textContent = [`${date.slice(0, 5)} ${time}`, bag.checked_by, method].filter(Boolean).join(' · ');
        recorded.title = [bag.checked_at, bag.checked_by, method].filter(Boolean).join(' · ');
      }
      const cell = row.insertCell();
      if (bag.checked_at && !locked()) {
        const remove = button('×');
        remove.setAttribute('aria-label', 'Bỏ mã ' + bag.sku);
        remove.addEventListener('click', () => operate(async () => {
          const data = await change('remove', { source: bag.source, loan_id: bag.id });
          updateBag(data.bag, bag);
          get('ki-last').hidden = true;
          notify('Đã bỏ kết quả kiểm ' + bag.sku + '.');
          render();
          input.focus();
        }));
        cell.append(remove);
      }
      const stamp = bag.checked_at ? recentChecks.get(bagKey(bag)) : undefined;
      if (stamp !== undefined) {
        const highlight = { backgroundColor: '#fff0c2' };
        const frames = fade ? [highlight, { ...highlight, offset: highlightHold / duration },
          { backgroundColor: 'transparent' }] : [highlight, highlight];
        row.animate(frames, duration).currentTime = now - stamp;
      }
    }
    if (!subset.length) empty(body, 'Chưa có bao khớp bộ lọc.');
    get('ki-total').textContent = `${subset.length.toLocaleString('vi')} bao`;
    get('ki-pages').hidden = pages === 1;
    get('ki-page').textContent = `${page + 1} / ${pages}`;
    get('ki-prev').disabled = page === 0;
    get('ki-next').disabled = page + 1 === pages;
    controls();
  }

  function render() {
    const expected = bags.filter(bag => bag.expected);
    const scanned = bags.filter(bag => bag.checked_at);
    const expectedChecked = scanned.filter(bag => bag.expected).length;
    const counts = { expected: expected.length, checked: expectedChecked, missing: expected.length - expectedChecked,
      extra: scanned.length - expectedChecked,
      warnings: scanned.filter(bag => bag.warnings.length || bag.liquidation_days != null).length };
    for (const [key, value] of Object.entries(counts)) get('ki-' + key).textContent = value.toLocaleString('vi');
    get('ki-session-label').textContent = `Phiên #${current.id} · ${current.scope_label} · ${current.started_at}`;
    get('ki-session-state').textContent = stateLabel(current);
    get('ki-sync').hidden = !current.editable;
    const legacy = get('ki-legacy');
    legacy.textContent = `${current.legacy_pending} phiếu nguồn cũ đang cầm cần xác minh trên toàn sổ.`;
    legacy.hidden = !current.legacy_pending;
    get('ki-excel').href = api + '/' + current.id + '/excel';
    renderTable();
  }

  function showSession(data) {
    recentChecks.clear();
    current = data.session;
    bags = data.bags;
    fullRevision = current.revision;
    get('ki-sync').textContent = 'Đồng bộ trực tiếp';
    page = 0;
    get('ki-setup').hidden = true;
    get('ki-work').hidden = false;
    get('ki-last').hidden = true;
    get('ki-filter').value = 'checked';
    get('ki-search').value = '';
    input.value = '';
    render();
    if (!locked()) input.focus();
  }

  async function openSession(id) {
    showSession(await request('/' + id));
    notify('');
  }

  async function refreshSession(watchSignal) {
    const previous = current;
    const path = `/${previous.id}?revision=${fullRevision}` + (watchSignal ? '&wait=1' : '');
    const data = await request(path, undefined, watchSignal || AbortSignal.timeout?.(6000));
    const retry = data.retry_ms ?? (data.bags ? 0 : 250);
    if (current !== previous || !dialog.open || (watchSignal && busy)) return retry;
    current = data.session;
    if (data.bags) {
      if (current.clear_revision !== previous.clear_revision) recentChecks.clear();
      rememberNewChecks(data.bags);
      bags = data.bags;
      fullRevision = current.revision;
    }
    get('ki-sync').textContent = 'Đồng bộ trực tiếp';
    if (previous.editable && !current.editable) {
      input.value = '';
      get('ki-last').hidden = true;
      notify(current.closed_at ? 'Phiên đã được chốt từ máy khác.' : 'Phiên đã hết hạn kiểm tiếp.', 'warn');
    } else if (current.clear_revision !== previous.clear_revision) {
      input.value = '';
      get('ki-last').hidden = true;
      notify('Máy khác vừa Clear All. Phiên đã sẵn sàng để kiểm lại.', 'warn');
    }
    if (data.bags || previous.editable !== current.editable) render();
    return retry;
  }

  function canSync() {
    return !busy && dialog.open && current?.editable && !get('ki-work').hidden;
  }

  function stopSync() {
    clearTimeout(syncTimer);
    liveRequest?.abort();
  }

  async function syncWhileOpen() {
    clearTimeout(syncTimer);
    if (liveRequest || !canSync()) return;
    const previous = current;
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 18000);
    let retry = 0;
    liveRequest = controller;
    try {
      retry = await refreshSession(controller.signal) || 0;
    } catch (error) {
      if (canSync() && current === previous) {
        if (error.gone) {
          await operate(async () => { await history(); notify(error.message, 'warn'); });
        } else {
          get('ki-sync').textContent = 'Chưa đồng bộ · ' + error.message;
          retry = 1500;
        }
      }
    } finally {
      clearTimeout(timeout);
      liveRequest = null;
      if (canSync()) syncTimer = setTimeout(syncWhileOpen, retry);
    }
  }

  async function change(action, fields = {}) {
    const revision = action === 'scan' ? current.revision : fullRevision;
    const data = await request(`/${current.id}/${action}`, { revision, ...fields });
    current = data.session;
    // A scan response carries one bag. If another PC wrote in between, ask for
    // the full list on the next sync instead of marking that list up to date.
    if (fullRevision === revision && current.revision === revision + (data.duplicate ? 0 : 1)) {
      fullRevision = current.revision;
    }
    return data;
  }

  function updateBag(bag, key = bag) {
    if (bag?.checked_at) rememberNewChecks([bag]);
    else recentChecks.delete(bagKey(key));
    bags = bags.filter(item => item.id !== key.id || item.source !== key.source);
    if (bag?.checked_at) bags.unshift(bag);
    else if (bag) bags.push(bag);
  }

  async function recordScans() {
    scanning = true;
    await operate(async () => {
      while (scanQueue.length && dialog.open) {
        const { code, method } = scanQueue.shift();
        try {
          const data = await change('scan', { code, method });
          updateBag(data.bag);
          displayBag(data.bag);
          const prefix = data.duplicate ? 'Đã kiểm lúc ' + data.bag.checked_at : 'Đã ghi nhận';
          const hasWarning = data.bag.warnings.length || data.bag.liquidation_days != null;
          notify(`${prefix} · ${data.bag.sku} · ${bagStatus(data.bag)}`, data.duplicate || hasWarning ? 'warn' : 'good');
          page = 0;
          render();
        } catch (error) {
          get('ki-last').hidden = true;
          if (error.invalidCode) {
            notify(error.message, 'error');
            continue;
          }
          if (scanQueue.length && !error.gone) error.message += ` Còn ${scanQueue.length} mã chưa gửi, hãy quét lại các bao đó.`;
          scanQueue = [];
          throw error;
        }
      }
    });
    scanning = false;
    if (dialog.open && !locked()) input.focus();
  }

  let startKey;
  let startScope;
  get('ki-start').addEventListener('submit', event => {
    event.preventDefault();
    const scope = event.target.elements.scope.value;
    if (!startKey || startScope !== scope) startKey = crypto.randomUUID();
    startScope = scope;
    operate(async () => {
      showSession(await request('', { scope, request_key: startKey }));
      startKey = null;
      notify('Đã mở phiên. Có thể quét bao.');
    });
  });

  get('ki-scan').addEventListener('submit', event => {
    event.preventDefault();
    const code = input.value.trim();
    if (!code || locked()) return;
    if (busy && !scanning) return;
    if (scanQueue.length >= 20) { notify('Đang chờ ghi nhận các mã đã quét.', 'warn'); return; }
    scanQueue.push({ code, method: event.submitter?.value || 'scanner' });
    input.value = '';
    if (!busy) recordScans();
  });

  opener.hidden = false;
  opener.addEventListener('click', () => {
    dialog.showModal();
    notify('');
    operate(() => history());
  });
  get('ki-history').addEventListener('click', () => operate(async () => { notify(''); await history(); }));
  get('ki-more').addEventListener('click', () => operate(() => history(true)));
  get('ki-close').addEventListener('click', () => dialog.close());
  get('ki-save').addEventListener('click', () => dialog.close());
  dialog.addEventListener('cancel', event => { if (busy) event.preventDefault(); });
  dialog.addEventListener('close', () => { stopSync(); scanQueue = []; opener.focus(); });
  document.addEventListener('visibilitychange', syncWhileOpen);
  get('ki-clear').addEventListener('click', () => operate(async () => {
    await refreshSession();
    if (locked()) return;
    if (!await KHDialog.confirm({ title: 'Clear All kết quả phiên này?', message: 'Tất cả máy đang mở cùng phiên sẽ kiểm lại từ đầu.', danger: true })) return;
    showSession(await change('clear'));
    notify('Đã xóa kết quả quét. Có thể kiểm kê lại.');
  }));
  get('ki-finish').addEventListener('click', () => operate(async () => {
    await refreshSession();
    if (locked()) return;
    const missing = bags.filter(bag => bag.expected && !bag.checked_at).length;
    if (!await KHDialog.confirm({ title: 'Chốt phiên kiểm kê?', message: `Còn ${missing.toLocaleString('vi')} bao chưa kiểm. Chốt phiên sẽ dừng ghi nhận trên mọi máy.` })) return;
    await change('close');
    get('ki-last').hidden = true;
    notify('Đã chốt phiên kiểm kê.', 'good');
    render();
  }));
  get('ki-filter').addEventListener('change', () => { page = 0; renderTable(); });
  get('ki-search').addEventListener('input', () => { page = 0; renderTable(); });
  get('ki-prev').addEventListener('click', () => { page -= 1; renderTable(); });
  get('ki-next').addEventListener('click', () => { page += 1; renderTable(); });
})();
