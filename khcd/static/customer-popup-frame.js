/* Transport/lifecycle only. All form, QR, phone and image behavior is KHBL's JS. */
(function () {
  'use strict';
  function notify(type, detail) {
    window.parent.postMessage({source:'khcd-customer-popup', type:type, detail:detail || {}}, window.location.origin);
  }
  var close = window.closeKhblModal;
  // The shared QR client reads this field, while HTMX reads the body header.
  document.querySelectorAll('[name="csrfmiddlewaretoken"]').forEach(function (field) {
    field.value = document.body.dataset.popupCsrf;
  });
  window.closeKhblModal = function () { close(); notify('close'); };
  document.addEventListener('khachSaved', function (event) {
    var d = event.detail || {};
    notify('saved', {custId:d.custId, message:d.message, warnings:d.warnings || []});
  });
  document.addEventListener('htmx:configRequest', function (event) {
    event.detail.headers['X-CSRFToken'] = document.body.dataset.popupCsrf;
  });
  var qrPhoto = document.getElementById('kh-qr-photo');
  if (qrPhoto) qrPhoto.dataset.analyzeImageUrl = '/camdo/khach-hang/popup/api/banle/khach-hang/qr/doc-anh/';
  function sendPicker(name) {
    notify('picker', {name:name});
  }
  document.addEventListener('click', function (event) {
    var trigger = event.target.closest('[data-camera-picker-button]');
    if (!trigger) return;
    var qr = document.getElementById('kh-qr-photo');
    if (qr && (trigger.closest('.kh-qr__actions') || trigger.getAttribute('aria-label')?.includes('QR CCCD'))) {
      event.preventDefault(); event.stopPropagation(); sendPicker(qr.id); return;
    }
  }, true);
  (document.getElementById('kh-form') ? document.querySelectorAll('#kh-form [data-photo-input]') : []).forEach(function (input) {
    if (!['anh_truoc','anh_sau'].includes(input.name)) return;
    var actions = input.closest('[data-photo]')?.querySelector('.kh-anh__actions');
    if (!actions || actions.querySelector('[data-khcd-photo-picker]')) return;
    var button = document.createElement('button');
    button.type = 'button'; button.className = 'kh-anh__btn khbl-btn khbl-btn--outline';
    button.textContent = '📲'; button.title = 'Chọn ảnh đã lưu từ điện thoại';
    button.setAttribute('aria-label', 'Chọn ảnh CCCD từ điện thoại'); button.dataset.khcdPhotoPicker = '1';
    button.addEventListener('click', function () { if (!input.disabled) sendPicker(input.name); });
    actions.append(button);
  });
  window.addEventListener('message', function (event) {
    if (event.origin !== location.origin || event.source !== parent || event.data?.source !== 'khcd-customer-parent') return;
    var detail = event.data.detail || {}, input = detail.name === 'kh-qr-photo'
      ? document.getElementById('kh-qr-photo')
      : document.querySelector('[data-photo-input][name="' + String(detail.name || '').replace(/["\\]/g, '') + '"]');
    if (!input) return;
    if (event.data.type === 'picker-qr' && input.matches('[data-camera-qr-input]')) {
      input._cameraQrText = detail.qrText || '';
      input.dispatchEvent(new Event('change', {bubbles:true}));
    } else if (event.data.type === 'picker-file' && detail.file) {
      try { var transfer = new DataTransfer(); transfer.items.add(detail.file); input.files = transfer.files; }
      catch (_) { input._capturedFile = detail.file; }
      input.dispatchEvent(new Event('change', {bubbles:true}));
    }
  });
  function failed(event) {
    var form = document.getElementById('kh-form');
    if (!form) return;
    var box = document.getElementById('kh-luu-kq');
    var alert = document.createElement('div');
    alert.className = 'khbl-alert khbl-alert--do';
    alert.setAttribute('role','alert');
    alert.textContent = 'Chưa hoàn tất yêu cầu. Biểu mẫu vẫn được giữ lại. Nếu vừa lưu, kiểm tra kết quả trước khi gửi lại.';
    box.replaceChildren(alert);
    var token = form.querySelector('[name="save_token"]');
    if (token && event.detail && event.detail.elt && event.detail.elt.id === 'kh-form') {
      var link = document.createElement('a');
      link.href = '/camdo/khach-hang/ket-qua/' + encodeURIComponent(token.value);
      link.target = '_parent'; link.textContent = 'Kiểm tra kết quả lần lưu'; box.appendChild(link);
    }
  }
  ['htmx:responseError','htmx:sendError','htmx:timeout'].forEach(function (name) { document.addEventListener(name, failed); });
  notify('ready');
})();
