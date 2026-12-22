(() => {
  const dialogs = new Map([...document.querySelectorAll('.rp-report-dialog')].map((dialog) => [dialog.id, dialog]));
  document.querySelectorAll('[data-open-report-dialog]').forEach((button) => {
    button.addEventListener('click', () => dialogs.get(button.dataset.openReportDialog)?.showModal());
  });
  document.querySelectorAll('[data-report-close]').forEach((button) => {
    button.addEventListener('click', () => button.closest('dialog')?.close());
  });
  dialogs.forEach((dialog) => {
    dialog.addEventListener('click', (event) => { if (event.target === dialog) dialog.close(); });
    if (dialog.dataset.autoOpen === 'true') dialog.showModal();
  });
})();
