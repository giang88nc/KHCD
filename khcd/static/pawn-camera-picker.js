(() => {
  'use strict';
  const dialog = document.getElementById('pawn-camera-picker');
  if (!dialog) return;

  const status = document.getElementById('pawn-camera-picker-status');
  const grid = document.getElementById('pawn-camera-picker-grid');
  const photoUrlBase = dialog.dataset.photoUrl;
  const placeholderId = '00000000-0000-0000-0000-000000000000';
  let targetFrame = null;
  let targetName = '';
  let targetMessageSource = 'khcd-pawn-parent';
  let observer = null;
  const urls = new Set();
  const thumbnailQueue = [];
  let activeThumbnails = 0;
  function drainThumbnails() {
    while (activeThumbnails < 4 && thumbnailQueue.length) {
      const job = thumbnailQueue.shift(); activeThumbnails++;
      Promise.resolve().then(job).finally(() => { activeThumbnails--; drainThumbnails(); });
    }
  }
  // The customer editor uses KHBL's separate QR image input name.
  const allowedNames = new Set(['anh_truoc', 'anh_sau', 'anh_sp1', 'anh_sp2', 'anh_qr', 'kh-qr-photo']);

  function release() {
    observer?.disconnect();
    observer = null;
    urls.forEach((url) => URL.revokeObjectURL(url));
    urls.clear();
    thumbnailQueue.length = 0;
    grid.replaceChildren();
  }

  function close() {
    if (dialog.open) dialog.close();
  }

  function photoUrl(id, thumb = false) {
    const path = photoUrlBase.replace(placeholderId, encodeURIComponent(id));
    return thumb ? `${path}?thumb=1` : path;
  }

  async function fetchImage(url) {
    const response = await fetch(url, { cache: 'no-store', credentials: 'same-origin' });
    if (!response.ok) {
      const problem = await response.json().catch(() => ({}));
      throw new Error(problem.error || 'Ảnh đã xóa hoặc hết hạn. Tải lại danh sách ảnh.');
    }
    if (!/^image\//i.test(response.headers.get('Content-Type') || '')) throw new Error('Chưa nhận được ảnh. Hãy tải lại trang và đăng nhập.');
    const blob = await response.blob();
    if (!blob.size) throw new Error('Ảnh trống.');
    return blob;
  }

  async function choose(photo, button) {
    button.disabled = true;
    status.textContent = 'Đang nạp ảnh vào ô hiện tại…';
    try {
      let qrText = '';
      if (['kh-qr-photo', 'anh_qr'].includes(targetName)) {
        const qrResponse = await fetch(`${photoUrl(photo.id)}?qr=1`, { cache: 'no-store', credentials: 'same-origin' });
        if (qrResponse.ok) {
          const qrData = await qrResponse.json().catch(() => ({}));
          if (qrData.qr_text) {
            qrText = qrData.qr_text;
            if (targetName === 'kh-qr-photo') {
              targetFrame?.postMessage({ source: targetMessageSource, type: 'picker-qr', detail: { name: targetName, qrText } }, location.origin);
              close();
              return;
            }
          }
        }
      }
      const blob = await fetchImage(photoUrl(photo.id));
      const filename = (photo.filename || 'camera.jpg').replace(/[\\/:*?"<>|]/g, '_');
      const file = new File([blob], filename, { type: blob.type || 'image/jpeg', lastModified: Date.now() });
      targetFrame?.postMessage({
        source: targetMessageSource,
        type: 'picker-file', detail: { name: targetName, file, qrText },
      }, location.origin);
      close();
    } catch (error) {
      button.disabled = false;
      status.textContent = error.message || 'Không nạp được ảnh.';
    }
  }

  function loadThumb(photo, image) {
    if (image.dataset.loading || image.src) return;
    image.dataset.loading = '1';
    thumbnailQueue.push(async () => {
      if (!dialog.open || !image.isConnected) return;
      for (const thumb of [true, false]) {
        let objectUrl;
        try {
          const blob = await fetchImage(photoUrl(photo.id, thumb));
          if (!dialog.open || !image.isConnected) return;
          objectUrl = URL.createObjectURL(blob); urls.add(objectUrl); image.src = objectUrl;
          if (image.decode) await image.decode();
          return;
        } catch (_) {
          if (objectUrl) { URL.revokeObjectURL(objectUrl); urls.delete(objectUrl); image.removeAttribute('src'); }
          if (!dialog.open || !image.isConnected) return;
        }
      }
      image.alt = 'Không tải được ảnh xem trước';
      image.title = 'Bấm để thử chọn ảnh gốc hoặc mở lại thư viện.';
      delete image.dataset.loading;
    });
    drainThumbnails();
  }

  async function open(frame, name, requester) {
    targetFrame = frame;
    targetName = name;
    targetMessageSource = requester === 'khcd-customer-popup' ? 'khcd-customer-parent' : 'khcd-pawn-parent';
    release();
    status.textContent = 'Đang tải ảnh…';
    if (!dialog.open) dialog.showModal();
    try {
      const response = await fetch(dialog.dataset.listUrl, {
        cache: 'no-store', credentials: 'same-origin', headers: { Accept: 'application/json' },
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(data.error || 'Không tải được danh sách ảnh Camera.');
      const photos = Array.isArray(data.photos) ? data.photos : [];
      status.textContent = photos.length ? `${photos.length} ảnh · ảnh tự hết hạn sau 1h` : 'Chưa có ảnh lưu từ điện thoại.';
      if (!photos.length) return;
      photos.forEach((photo, index) => {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'pawn-camera-picker__card';
        const image = document.createElement('img');
        image.alt = photo.filename || 'Ảnh Camera';
        image.loading = 'eager';
        image.decoding = 'async';
        const nameLine = document.createElement('b');
        nameLine.textContent = photo.filename || 'Ảnh Camera';
        const detail = document.createElement('small');
        const stamp = String(photo.created_at || '').replace('T', ' ').slice(0, 16);
        detail.textContent = [photo.employee_name, stamp].filter(Boolean).join(' · ');
        button.append(image, nameLine, detail);
        if (photo.qr_state === 'readable') {
          const badge = document.createElement('span');
          badge.className = 'pawn-camera-picker__qr'; badge.textContent = 'QR';
          badge.title = 'Ảnh đã nhận diện được mã QR'; badge.setAttribute('aria-label', badge.title);
          button.append(badge);
        }
        button.addEventListener('click', () => choose(photo, button));
        grid.append(button);
        if (index < 8) loadThumb(photo, image);
        else if ('IntersectionObserver' in window) {
          observer ||= new IntersectionObserver((entries) => entries.forEach((entry) => {
            if (entry.isIntersecting) {
              loadThumb(entry.target._cameraPhoto, entry.target);
              observer.unobserve(entry.target);
            }
          }), { root: grid, rootMargin: '180px' });
          image._cameraPhoto = photo;
          observer.observe(image);
        } else loadThumb(photo, image);
      });
    } catch (error) {
      status.textContent = error.message || 'Không tải được danh sách ảnh Camera.';
    }
  }

  window.addEventListener('message', (event) => {
    if (event.origin !== location.origin || !['khcd-pawn-photos','khcd-customer-popup'].includes(event.data?.source) || event.data.type !== 'picker') return;
    if (!allowedNames.has(event.data.detail?.name)) return;
    open(event.source, event.data.detail.name, event.data.source);
  });
  document.getElementById('pawn-camera-picker-close').addEventListener('click', close);
  dialog.addEventListener('close', () => { release(); targetFrame = null; targetName = ''; targetMessageSource = 'khcd-pawn-parent'; });
  dialog.addEventListener('click', (event) => { if (event.target === dialog) close(); });
  dialog.addEventListener('cancel', (event) => { event.preventDefault(); close(); });
})();
