(() => {
  'use strict';
  const banner = document.querySelector('[data-kk-health]');
  if (!banner) return;
  let busy = false;
  async function check() {
    if (document.hidden || busy) return;
    busy = true;
    try {
      const response = await fetch(banner.dataset.kkHealth, {cache:'no-store',headers:{Accept:'application/json'}});
      if (!response.ok || response.redirected) throw Error();
      const data = await response.json();
      const down = !data.kk.customers || !data.kk.employees;
      const note = data.kk.employees ? 'Danh sách nhân viên trực tuyến.' :
        data.roster_at ? 'Nhân viên đồng bộ lúc '+data.roster_at+' · hiệu lực '+data.hours+' giờ.' :
        'Hết hạn dữ liệu nhân viên. Chỉ tra cứu.';
      banner.hidden = !down && !data.reviews;
      banner.textContent = down ? 'KK gián đoạn · Dùng hồ sơ đã lưu. '+note+' Tạm dừng lập phiếu mới.' : '';
      if(data.reviews) {
        const link=document.createElement('a');
        link.href=banner.dataset.reviews;
        link.textContent='Đối soát KK · '+data.reviews+' phiên cần kiểm tra';
        banner.append(' ',link);
      }
      document.body.classList.toggle('kk-offline',down);
      document.dispatchEvent(new CustomEvent('khcd:kk',{detail:{down}}));
    } catch {
      banner.hidden=false;
      banner.textContent='Chưa kiểm tra được kết nối. Xem lại trạng thái trước khi giao tiền hoặc tài sản.';
    } finally { busy=false; }
  }
  check();
  setInterval(check,30000);
  document.addEventListener('visibilitychange',check);
})();
