/* Trang Biên nhận: nút Hôm nay + popup XEM (tải mảnh HTML /camdo/bien-nhan/<id>/xem vào <dialog>). CSP: không inline. */
(() => {
  const form = document.querySelector('.ll-filter');
  const todayBtn = form && form.querySelector('[data-today]');
  if (todayBtn) todayBtn.addEventListener('click', () => {
    const now = new Date(), iso = new Date(now.getTime() - now.getTimezoneOffset() * 60000).toISOString().slice(0, 10);
    form.querySelector('[name=d1]').value = iso; form.querySelector('[name=d2]').value = iso;
    form.querySelector('[name=q]').value = ''; form.requestSubmit ? form.requestSubmit() : form.submit();
  });

  const dialog = document.getElementById('ll-modal');
  if (!dialog) return;
  const body = dialog.querySelector('[data-modal-body]');
  let opener = null, controller = null;

  const close = () => { if (dialog.open) dialog.close(); };
  dialog.addEventListener('close', () => { if (controller) controller.abort(); controller = null; if (opener) { opener.focus(); opener = null; } });
  dialog.addEventListener('click', event => {
    if (event.target.closest('[data-modal-close]')) return close();
    // Bấm ra vùng nền (backdrop) thì đóng; bấm trong nội dung thì giữ.
    const r = dialog.getBoundingClientRect();
    if (event.target === dialog && (event.clientX < r.left || event.clientX > r.right || event.clientY < r.top || event.clientY > r.bottom)) close();
  });

  async function open(url, trigger) {
    opener = trigger || null;
    dialog.setAttribute('aria-label',trigger?.dataset.modalLabel||'Chi tiết biên nhận');
    body.innerHTML = '<p class="ll-loading">Đang tải biên nhận…</p>';
    if (!dialog.open) dialog.showModal();
    if (controller) controller.abort();
    controller = new AbortController();
    try {
      const response = await fetch(url, { headers: { 'Accept': 'text/html' }, cache: 'no-store', signal: controller.signal });
      if (!response.ok || response.redirected) throw new Error(response.status === 404 ? 'Không tìm thấy biên nhận này.' : 'Chưa đọc được biên nhận. Kiểm tra kết nối hoặc đăng nhập lại.');
      body.innerHTML = await response.text();
      body.scrollTop = 0;
      const first = body.querySelector('.lm-close'); if (first) first.focus();
    } catch (error) {
      if (error.name === 'AbortError') return;
      body.innerHTML = '<p class="ll-error">' + error.message + '</p><p class="ll-loading"><button type="button" class="btn" data-modal-close>Đóng</button></p>';
    }
  }

  document.addEventListener('click', event => {
    const trigger = event.target.closest('[data-view]');
    if (!trigger) return;
    event.preventDefault();
    open(trigger.dataset.view, trigger);
  });

  // Mở thẳng popup khi URL có #xem=<id> (vd. quay về từ trang khác).
  const match = /^#xem=(\d+)$/.exec(location.hash);
  if (match) { const trigger = document.querySelector('tr[data-loan="' + match[1] + '"] [data-view]'); if (trigger) open(trigger.dataset.view, trigger); }

  const liquidation=document.getElementById('ll-liquidation'), liquidationForm=liquidation?.querySelector('[data-liquidation-form]'), reminders=document.getElementById('ll-liquidation-reminders');
  if(liquidation&&liquidationForm){
    const money=value=>new Intl.NumberFormat('vi-VN',{maximumFractionDigits:0}).format(Number(value||0))+' đ';
    const cell=(tag,value,cls)=>{const e=document.createElement(tag);e.textContent=value??'';if(cls)e.className=cls;return e;};
    const emptyRow=(tbody,span,text)=>{const tr=document.createElement('tr'),td=cell('td',text,'ll-empty');td.colSpan=span;tr.append(td);tbody.append(tr);};
    const params=()=>{const p=new URLSearchParams();for(const k of ['d1','d2','q','state'])p.set(k,liquidationForm.elements[k].value||'');return p;};
    async function request(url,data){
      const response=await fetch(url,{method:'POST',body:data,headers:{Accept:'application/json'},cache:'no-store'});
      let result={};try{result=await response.json();}catch{}
      if(!response.ok||response.redirected||!result.ok)throw new Error(result.error||result.message||'Không hoàn tất được thao tác.');return result;
    }
    function amountForm(row){
      const form=document.createElement('form');form.className='ll-liquidation-amount';form.dataset.amountItem=row.current_item_id;
      const csrf=document.createElement('input');csrf.type='hidden';csrf.name='csrf_token';csrf.value=liquidationForm.elements.csrf_token.value;
      const input=document.createElement('input');input.name='amount';input.inputMode='numeric';input.autocomplete='off';input.placeholder='Nhập tiền';input.setAttribute('aria-label','Tiền thanh lý thực tế');
      if(row.realized_amount!==null&&row.realized_amount!==undefined){input.value=String(row.realized_amount).replace(/\B(?=(\d{3})+(?!\d))/g,'.');input.readOnly=true;}
      input.addEventListener('input',()=>{const n=input.value.replace(/\D/g,'');input.value=n?new Intl.NumberFormat('vi-VN').format(Number(n)):'';});
      form.append(csrf,input);
      if(row.realized_amount===null||row.realized_amount===undefined){const save=cell('button','LƯU','btn btn-small btn-primary');save.type='submit';form.append(save);}
      else form.append(cell('small','Đã ghi nhận doanh thu','ll-realized-tag'));
      return form;
    }
    function renderQueue(rows){
      const tbody=liquidation.querySelector('[data-liquidation-queue]');tbody.replaceChildren();
      for(const row of rows){
        const tr=document.createElement('tr');tr.dataset.queue=row.queue_id;
        tr.append(cell('td',row.sku,'code'),cell('td',row.customer_name),cell('td',row.principal===null?'—':money(row.principal),'right'),cell('td',row.interest===null?'—':money(row.interest),'right'));
        const actual=cell('td','');
        if(row.status==='LIQUIDATED'&&row.current_item_id)actual.append(amountForm(row));else actual.textContent=row.realized_amount!==null&&row.realized_amount!==undefined?money(row.realized_amount):'—';tr.append(actual);
        const status=cell('td',row.status==='PENDING'?(row.blocked||'Chưa thanh lý'):row.realized_amount!==null?'Đã thanh lý · đã ghi doanh thu':'Đã thanh lý',row.status==='PENDING'?'ll-state-pending':'ll-state-done');tr.append(status);
        const action=cell('td','');action.className='right ll-row-actions';
        if(row.status==='PENDING'){const remove=cell('button','×','btn btn-small ll-remove');remove.type='button';remove.dataset.remove=row.queue_id;remove.title='Bỏ phiếu khỏi danh sách';action.append(remove);}
        else if(row.undo_allowed){const undo=cell('button','Hoàn tác','btn btn-small');undo.type='button';undo.dataset.undo=row.current_item_id;action.append(undo);}
        else if(!row.current_item_id){const view=cell('a','MỞ','btn btn-small');view.href='/camdo/lap-phieu?receipt='+encodeURIComponent(row.sku);action.append(view);}
        else {const lock=cell('span',row.realized_amount!==null?'Đã ghi doanh thu':'Hết ngày hoàn tác','ll-muted');action.append(lock);}
        tr.append(action);tbody.append(tr);
      }
      if(!rows.length)emptyRow(tbody,7,'Chưa có phiếu trong danh sách xác nhận. Quét mã biên nhận để thêm.');
    }
    function renderReminderCounts(counts){
      document.querySelector('[data-liquidation-eligible-count]').textContent=counts.eligible;
      liquidation.querySelector('[data-liquidation-reminding-count]').textContent=counts.reminding;
    }
    let reminderFilter='';
    function renderReminders(data){
      renderReminderCounts(data.counts);
      const date=value=>value?new Date(value.replace(' ','T')).toLocaleString('vi-VN',{day:'2-digit',month:'2-digit',year:'numeric',hour:'2-digit',minute:'2-digit'}):'—';
      const tbody=reminders.querySelector('[data-liquidation-waiting]');tbody.replaceChildren();
      const rows=reminderFilter==='eligible'?data.waiting:reminderFilter==='soon'?data.reminding:[...data.waiting,...data.reminding];
      reminders.querySelector('[data-reminders-heading]').textContent=reminderFilter==='eligible'?'CẦN THANH LÝ':reminderFilter==='soon'?'SẮP THANH LÝ':'ĐÃ GỬI THÔNG BÁO THANH LÝ';
      reminders.querySelector('[data-export-reminders]').search=reminderFilter?'?group='+reminderFilter:'';
      for(const row of rows){
        const tr=document.createElement('tr');tr.className='ll-reminder-row is-'+row.reminder_status;
        const status=cell('td','');status.append(cell('span',row.reminder_label,'ll-reminder-status is-'+row.reminder_status));
        tr.append(cell('td',row.sku,'code'),cell('td',row.customer_name),cell('td',date(row.sent_at)),cell('td',`${row.days_since_sent} ngày`,'right'),cell('td',`${row.overdue_days} ngày`,'right'),status);
        tbody.append(tr);
      }
      if(!rows.length)emptyRow(tbody,6,'Chưa có phiếu đã gửi thông báo thanh lý thành công.');
      reminders.querySelector('[data-reminders-total]').textContent=rows.length;
      reminders.querySelector('[data-waiting-total]').textContent=data.waiting.length;
      reminders.querySelector('[data-reminding-total]').textContent=data.reminding.length;
    }
    async function loadReminders(){
      const tbody=reminders.querySelector('[data-liquidation-waiting]');
      if(reminders.open){tbody.replaceChildren();emptyRow(tbody,6,'Đang tải…');}
      try{
        const response=await fetch('/camdo/bien-nhan/thanh-ly/nhac',{headers:{Accept:'application/json'},cache:'no-store'});
        const data=await response.json();if(!response.ok)throw new Error(data.error||'Không tải được danh sách nhắc.');renderReminders(data);
      }catch(error){
        renderReminderCounts({eligible:'!',reminding:'!'});
        tbody.replaceChildren();emptyRow(tbody,6,error.message);
      }
    }
    loadReminders();
    let revision='',loadingVersion=0;
    async function loadLiquidation(){
      const version=++loadingVersion;
      revision='';
      liquidation.querySelector('[data-liquidation-approve]').disabled=true;
      liquidation.querySelector('[data-liquidation-clear]').disabled=true;
      const msg=liquidation.querySelector('[data-liquidation-message]');
      msg.replaceChildren();
      try{
        const response=await fetch('/camdo/bien-nhan/thanh-ly?'+params().toString(),{headers:{Accept:'application/json'},cache:'no-store'});
        const data=await response.json();if(!response.ok)throw new Error(data.error||'Không tải được danh sách thanh lý.');
        if(version!==loadingVersion)return;
        revision=data.revision||'';
        renderReminderCounts(data.counts);
        renderQueue(data.rows);
        liquidation.querySelector('[data-liquidation-count]').childNodes[0].textContent=`${data.rows.length} phiếu · Chờ duyệt: `;
        liquidation.querySelector('[data-pending-count]').textContent=data.pending_count;
        liquidation.querySelector('[data-sum-count]').textContent=data.summary.count;
        liquidation.querySelector('[data-sum-principal]').textContent=money(data.summary.principal);
        liquidation.querySelector('[data-sum-interest]').textContent=money(data.summary.interest);
        liquidation.querySelector('[data-sum-total]').textContent=money(data.summary.total);
        liquidation.querySelector('[data-sum-realized]').textContent=money(data.summary.realized);
        liquidation.querySelector('[data-liquidation-approve]').disabled=!revision||data.rows.some(row=>row.blocked);
        liquidation.querySelector('[data-liquidation-clear]').disabled=!revision;
        const confirmed=data.state==='LIQUIDATED';
        liquidation.querySelector('[data-liquidation-approve]').hidden=confirmed;
        liquidation.querySelector('[data-liquidation-clear]').hidden=confirmed;
        liquidation.querySelector('[data-sum-label]').textContent=confirmed?'Đã duyệt':'Chờ duyệt';
        if(data.scanned){
          if(data.scanned.queued)msg.textContent=`${data.scanned.sku} đã nằm trong danh sách (${data.scanned.queue_status==='PENDING'?'Chưa thanh lý':'Đã thanh lý'}).`;
          else if(data.scanned.loan_state==='ACTIVE')msg.textContent='Nhấn Enter để kiểm tra điều kiện thanh lý.';
          else msg.textContent=`${data.scanned.sku} không ở trạng thái Đang cầm nên không thể thêm.`;
        }
      }catch(error){msg.textContent=error.message;}
    }
    async function scan(){
      if(liquidationForm.elements.state.value==='LIQUIDATED'){await loadLiquidation();return;}
      const sku=liquidationForm.elements.q.value.trim();if(!sku){liquidationForm.elements.q.focus();return;}
      const form=new FormData();form.set('csrf_token',liquidationForm.elements.csrf_token.value);form.set('sku',sku);
      try{const result=await request('/camdo/bien-nhan/thanh-ly/scan',form);liquidationForm.elements.q.value='';await loadLiquidation();liquidation.querySelector('[data-liquidation-message]').textContent=result.already?`${sku} đã có trong danh sách (${result.status==='PENDING'?'Chưa thanh lý':'Đã thanh lý'}).`:`Đã thêm ${sku} vào danh sách xác nhận.`;liquidationForm.elements.q.focus();}
      catch(error){const msg=liquidation.querySelector('[data-liquidation-message]');msg.textContent=error.message;}
    }
    liquidationForm.elements.q.addEventListener('keydown',event=>{if(event.key==='Enter'){event.preventDefault();scan();}});
    liquidationForm.elements.state.addEventListener('change',loadLiquidation);
    liquidation.querySelector('[data-liquidation-filter]').addEventListener('click',loadLiquidation);
    liquidation.querySelector('[data-liquidation-reminders]').addEventListener('click',()=>{reminderFilter='';if(reminders&&!reminders.open)reminders.showModal();loadReminders();});
    reminders?.querySelector('[data-reminders-close]').addEventListener('click',()=>reminders.close());
    reminders?.addEventListener('click',event=>{if(event.target===reminders){const r=reminders.getBoundingClientRect();if(event.clientX<r.left||event.clientX>r.right||event.clientY<r.top||event.clientY>r.bottom)reminders.close();}});
    liquidation.querySelector('[data-liquidation-clear]').addEventListener('click',async()=>{
      const seen=revision;if(!seen)return;
      if(!window.KHDialog||!await KHDialog.confirm({title:'Xóa tất cả phiếu Chưa thanh lý đang chờ Duyệt?'}))return;
      const form=new FormData();form.set('csrf_token',liquidationForm.elements.csrf_token.value);
      form.set('revision',seen);
      try{await request('/camdo/bien-nhan/thanh-ly/clear',form);await loadLiquidation();}catch(error){await loadLiquidation();await KHDialog.notify({title:'Không xóa được danh sách',message:error.message});}
    });
    liquidation.querySelector('[data-liquidation-approve]').addEventListener('click',async()=>{
      const seen=revision;if(!seen)return;
      const n=liquidation.querySelector('[data-pending-count]').textContent;
      if(!window.KHDialog||!await KHDialog.confirm({title:`Duyệt thanh lý ${n} phiếu đang chờ?`,message:'Chốt trạng thái và thống kê gốc + lãi. Chưa ghi doanh thu cho đến khi nhập tiền thanh lý thực tế.'}))return;
      const form=new FormData();form.set('csrf_token',liquidationForm.elements.csrf_token.value);
      form.set('revision',seen);
      try{const result=await request('/camdo/bien-nhan/thanh-ly/approve',form);await loadLiquidation();await KHDialog.notify({title:`Đã Duyệt ${result.approved.length} phiếu`,message:`Gốc ${money(result.principal)} · Lãi ${money(result.interest)}${result.errors.length?' · Bỏ qua '+result.errors.length+' phiếu lỗi.':''}`});}
      catch(error){await loadLiquidation();await KHDialog.notify({title:'Chưa Duyệt được',message:error.message});}
    });
    liquidation.addEventListener('submit',async event=>{
      const form=event.target.closest('[data-amount-item]');if(!form)return;event.preventDefault();
      try{await request(`/camdo/bien-nhan/thanh-ly/items/${form.dataset.amountItem}/amount`,new FormData(form));await loadLiquidation();}
      catch(error){await KHDialog.notify({title:'Chưa ghi được tiền thanh lý',message:error.message});}
    });
    liquidation.addEventListener('click',async event=>{
      const remove=event.target.closest('[data-remove]');
      if(remove){if(!window.KHDialog||!await KHDialog.confirm({title:'Bỏ phiếu khỏi danh sách xác nhận thanh lý?'}))return;const form=new FormData();form.set('csrf_token',liquidationForm.elements.csrf_token.value);try{await request(`/camdo/bien-nhan/thanh-ly/${remove.dataset.remove}/remove`,form);await loadLiquidation();}catch(error){await KHDialog.notify({title:'Không thể bỏ phiếu',message:error.message});}return;}
      const undo=event.target.closest('[data-undo]');if(undo){if(!window.KHDialog||!await KHDialog.confirm({title:'Hoàn tác phiên thanh lý này?',message:'Phiếu sẽ về Chưa thanh lý. Chỉ thực hiện trong ngày và trước khi ghi tiền thực tế.'}))return;const form=new FormData();form.set('csrf_token',liquidationForm.elements.csrf_token.value);try{await request(`/camdo/bien-nhan/thanh-ly/items/${undo.dataset.undo}/undo`,form);await loadLiquidation();}catch(error){await KHDialog.notify({title:'Không thể Hoàn tác',message:error.message});}}
    });
    liquidation.querySelector('[data-liquidation-close]').addEventListener('click',()=>{reminders?.close();liquidation.close();});
    liquidation.addEventListener('click',event=>{if(event.target===liquidation){const r=liquidation.getBoundingClientRect();if(event.clientX<r.left||event.clientX>r.right||event.clientY<r.top||event.clientY>r.bottom)liquidation.close();}});
    document.querySelector('[data-liquidation-open]')?.addEventListener('click',()=>{if(!liquidation.open)liquidation.showModal();loadLiquidation();setTimeout(()=>liquidationForm.elements.q.focus(),30);});
    if(location.hash==='#thanh-ly')document.querySelector('[data-liquidation-open]')?.click();
    if(['#can-thanh-ly','#nhac-thanh-ly'].includes(location.hash)){reminderFilter=location.hash==='#can-thanh-ly'?'eligible':'soon';liquidation.showModal();loadLiquidation();reminders?.showModal();loadReminders();}
  }
})();
