"""Batch confirmation for pawn liquidation, kept separate from revenue until proceeds are entered."""
import uuid,json
from datetime import datetime, timedelta
from decimal import Decimal
from flask import Blueprint, request, send_file, session
from . import db, loan_conversion as C, live_loans as live
from .domain import BusinessError, money, now, parse_date, today
from .xlsx import workbook

bp=Blueprint('liquidation',__name__,url_prefix='/camdo/bien-nhan/thanh-ly')

@bp.errorhandler(BusinessError)
def business_error(error):
    return {'error':str(error)},400

def ready():
    names=('cd_liquidation_batches','cd_liquidation_items','cd_liquidation_queue')
    rows=db.all("SELECT TABLE_NAME FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME IN (%s,%s,%s)",names)
    return len(rows)==len(names) and C.ready()

def require_ready():
    live.require_live()
    if not ready():raise BusinessError('Chưa nâng cấp bảng xác nhận thanh lý. Chạy scripts/migrate_live.py trước khi ghi.')

def _snapshot_name(raw):
    try:value=json.loads(raw) if isinstance(raw,str) else raw
    except (ValueError,TypeError):value={}
    return (value.get('name') or value.get('CustName') or 'Chưa có tên') if isinstance(value,dict) else 'Chưa có tên'

def _interest(p,at=None):
    """Same daily/monthly rule as operation 6, including min 5,000 and 1,000 total rounding."""
    at=at or today();start=parse_date(p['interest_from']);days=max(1,(at-start).days)
    principal=Decimal(str(p['principal_balance'] or 0));rate=Decimal(str(p['monthly_rate'] or 0))
    carry=Decimal(str(live.unpack(p['terms_json']).get('interest_carry','0') or 0))
    interest=max(Decimal(5000),money(principal*rate*days/Decimal(3000)+carry))
    total=principal+interest
    rounded=(total/Decimal(1000)).to_integral_value(rounding='ROUND_CEILING')*Decimal(1000)
    return days,rounded-principal

def estimated_interest(p,day):
    if p['principal_balance']<=0 or parse_date(p['interest_from'])>day:
        return Decimal(0)
    return _interest(p,day)[1]


def _revision(rows):
    # The day matters because the displayed estimate changes at midnight.
    return C.digest([today(), sorted((r['queue_id'], r['loan_id'], r['scan_version'], r['version'],
        r['principal_balance'], r['monthly_rate'], r['interest_from'], r['due_at'],
        r['receipt_lost'], r['terms_json']) for r in rows)])


def _reviewed_queue():
    rows = db.all("SELECT id queue_id,loan_id,sku,scan_version FROM cd_liquidation_queue "
                  "WHERE status='PENDING' ORDER BY id FOR UPDATE")
    if not rows:
        raise BusinessError('Không có phiếu chờ duyệt.')
    for row in rows:
        row.update(live.loan(row['loan_id'], True))
    if request.form.get('revision') != _revision(rows):
        raise BusinessError('Danh sách hoặc phiếu đã thay đổi. Tải lại toàn bộ danh sách và kiểm tra trước khi xác nhận.')
    return rows


def _validate(p):
    """Caller holds the receipt lock. Re-read the latest due cycle and sender under lock."""
    from . import sms
    if p['loan_state'] != 'ACTIVE' or p['principal_balance'] <= 0:
        raise BusinessError('Phiếu không còn đang cầm hoặc không còn dư gốc.')
    if live.lost_locked(p):
        raise BusinessError('Phiếu đang khóa báo mất. Không thể thanh lý.')
    if 'scan_version' in p and p['scan_version'] != p['version']:
        raise BusinessError('Phiếu thay đổi sau khi quét. Bỏ khỏi danh sách và đối chiếu lại.')
    if parse_date(p['due_at']) >= today() or parse_date(p['interest_from']) > today():
        raise BusinessError('Chưa quá ngày hẹn hoặc đã đóng lãi trước.')
    if db.one('SELECT id FROM cd_loan_logs WHERE loan_id=%s AND operation_id=6 LIMIT 1 FOR UPDATE',(p['id'],)):
        raise BusinessError('Đã có phiên thanh lý.')
    cycle=db.one('SELECT g.cycle_id,l.due_at,l.principal_after,l.operation_id FROM ('+sms._loan_logs_summary_sql(filter_ids=True)+
                 ') g JOIN cd_loan_logs l ON l.id=g.last_id', ((p['id'],),))
    if not cycle or parse_date(cycle['due_at']) != parse_date(p['due_at']):
        raise BusinessError('Ngày hẹn không khớp phiên giao dịch gần nhất.')
    if cycle['principal_after']!=p['principal_balance'] or cycle['operation_id']!=p['last_operation_id']:
        raise BusinessError('Dư gốc hoặc nghiệp vụ không khớp phiên gần nhất. Kiểm tra lại trước khi thanh lý.')
    messages = db.all("""SELECT * FROM cd_sms_log WHERE loan_id=%s AND cycle_log_id=%s
                        AND level='nhac4' ORDER BY id DESC FOR UPDATE""", (p['id'],cycle['cycle_id']))
    if not messages:
        raise BusinessError('Thiếu thông báo thanh lý của kỳ hiện tại.')
    log=messages[0]
    sender=sms.sender_row(log, lock=True)
    if (not sender or log['status'] not in sms.SENT or sender['status'] not in sms.SENT
        or not sender['sent_at'] or not log['sent_at']
        or (today()-max(parse_date(sender['sent_at']),parse_date(log['sent_at']))).days <= 7):
        raise BusinessError('Cần thông báo thanh lý đã gửi thành công đúng kỳ trên 7 ngày. Kiểm tra lại sổ gửi.')


def _queue_rows(d1,d2,q='',state='all'):
    sql='''SELECT q.id queue_id,q.loan_id,q.sku,q.status,q.current_item_id,q.added_at,q.scan_version,p.version,p.due_at,p.receipt_lost,
      p.phone,p.customer_snapshot,p.loan_state,p.principal_balance,p.monthly_rate,p.interest_from,p.terms_json,bi.batch_id,bi.log_id,bi.principal,bi.interest,
      bi.realized_amount,bi.realized_at,bi.approved_at,bi.status item_status,b.created_at batch_created_at
      FROM cd_liquidation_queue q JOIN cd_loans p ON p.id=q.loan_id
      LEFT JOIN cd_liquidation_items bi ON bi.id=q.current_item_id
      LEFT JOIN cd_liquidation_batches b ON b.id=bi.batch_id
      WHERE (q.status='PENDING' OR (DATE(COALESCE(bi.approved_at,q.added_at)) BETWEEN %s AND %s))'''
    params=[d1,d2]
    if state in ('PENDING','LIQUIDATED'):sql+=' AND q.status=%s';params.append(state)
    if q:sql+=' AND q.sku=%s';params.append(q)
    sql+=' ORDER BY CASE q.status WHEN \'PENDING\' THEN 0 ELSE 1 END,COALESCE(bi.approved_at,q.added_at) DESC,q.sku'
    if state=='LIQUIDATED':
        confirmed_sql="""SELECT q.id queue_id,p.id loan_id,p.sku,'LIQUIDATED' status,bi.id current_item_id,q.added_at,
          p.phone,p.customer_snapshot,p.loan_state,p.principal_balance,p.monthly_rate,p.interest_from,p.terms_json,
          bi.batch_id,g.id log_id,COALESCE(bi.principal,g.principal_before) principal,COALESCE(bi.interest,g.interest) interest,
          CASE WHEN bi.id IS NOT NULL THEN bi.realized_amount ELSE f.received END realized_amount,
          bi.realized_at,COALESCE(bi.approved_at,g.happened_at) approved_at,bi.status item_status,b.created_at batch_created_at
          FROM cd_loans p JOIN (SELECT loan_id,MAX(id) id FROM cd_loan_logs WHERE operation_id=6 GROUP BY loan_id) last ON last.loan_id=p.id
          JOIN cd_loan_logs g ON g.id=last.id
          LEFT JOIN cd_liquidation_items bi ON bi.log_id=g.id AND bi.status='CONFIRMED'
          LEFT JOIN cd_liquidation_batches b ON b.id=bi.batch_id
          LEFT JOIN cd_liquidation_queue q ON q.current_item_id=bi.id
          LEFT JOIN (SELECT log_id,SUM(amount) received FROM cd_payments WHERE direction='IN' GROUP BY log_id) f ON f.log_id=g.id
          WHERE p.loan_state='LIQUIDATED' AND COALESCE(bi.approved_at,g.happened_at)>=%s AND COALESCE(bi.approved_at,g.happened_at)<%s"""
        confirmed_params=[d1,d2+timedelta(days=1)]
        if q:confirmed_sql+=' AND p.sku=%s';confirmed_params.append(q)
        rows=db.all(confirmed_sql+' ORDER BY approved_at DESC,p.sku',confirmed_params)
    else:rows=db.all(sql,params)
    for r in rows:
        r['customer_name']=_snapshot_name(r['customer_snapshot'])
        if r['status']=='PENDING':r['principal']=str(r['principal_balance'] or 0);r['interest']=str(_interest(r)[1])
        r['undo_allowed']=bool(r['status']=='LIQUIDATED' and r['realized_amount'] is None and r['batch_created_at'] and parse_date(r['batch_created_at'])==today())
        if r['realized_amount'] is not None:r['realized_amount']=str(r['realized_amount'])
        for key in ('principal','interest'):
            if r.get(key) is not None:r[key]=str(r[key])
        if r.get('realized_at'):r['realized_at']=str(r['realized_at'])
    return rows

def reminder_lists(q=''):
    """Current-cycle final reminders, one row per active loan, including the backlog."""
    from . import sms
    if not db.one("SELECT COUNT(*) n FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='cd_sms_log'")['n']:
        return dict(waiting=[],reminding=[],counts=dict(eligible=0,reminding=0))
    rows=db.all("""SELECT l.id,l.sku,l.phone,l.customer_snapshot,l.due_at,
        MAX(CASE WHEN n.status IN ('sent','delivered','seen') THEN n.sent_at END) sent_at,
        MAX(CASE WHEN n.status IN ('queued','retry','sending') THEN n.scheduled_at END) scheduled_at,
        MAX(n.status IN ('queued','retry','sending')) pending
      FROM cd_loans l LEFT JOIN ("""+sms._loan_logs_summary_sql()+""") g ON g.loan_id=l.id
      JOIN cd_loan_logs latest ON latest.id=g.last_id AND DATE(latest.due_at)=DATE(l.due_at)
        AND latest.principal_after=l.principal_balance AND latest.operation_id=l.last_operation_id
      JOIN cd_sms_log n ON n.id=(SELECT MAX(n2.id) FROM cd_sms_log n2
         WHERE n2.loan_id=l.id AND n2.cycle_log_id=g.cycle_id AND n2.level='nhac4')
      WHERE l.loan_state='ACTIVE' AND l.principal_balance>0 AND l.due_at<%s AND DATE(l.interest_from)<=%s
        AND NOT (l.receipt_lost=1 AND COALESCE(JSON_UNQUOTE(JSON_EXTRACT(l.terms_json,'$.lost_unlocked')),'false') NOT IN ('true','1'))
        AND NOT EXISTS (SELECT 1 FROM cd_loan_logs z WHERE z.loan_id=l.id AND z.operation_id=6)
      GROUP BY l.id,l.sku,l.phone,l.customer_snapshot,l.due_at
      HAVING sent_at IS NOT NULL
      ORDER BY sent_at,l.sku""",(today(),today()))
    waiting=[];reminding=[]
    for r in rows:
        r['customer_name']=_snapshot_name(r['customer_snapshot'])
        r['overdue_days']=max(0,(today()-parse_date(r['due_at'])).days)
        eligible_at=datetime.combine(parse_date(r['sent_at'])+timedelta(days=8),datetime.min.time()) if r['sent_at'] else None
        r['liquidation_at']=str(eligible_at) if eligible_at else None
        r['days_since_sent']=(today()-parse_date(r['sent_at'])).days
        eligible=r['days_since_sent']>7
        r['reminder_status']='needed' if eligible else 'soon'
        r['reminder_label']='Cần thanh lý' if eligible else 'Sắp thanh lý'
        r['sent_at']=str(r['sent_at']) if r['sent_at'] else None
        r['scheduled_at']=str(r['scheduled_at']) if r['scheduled_at'] else None
        (waiting if eligible else reminding).append(r)
    counts=dict(eligible=len(waiting),reminding=len(reminding))
    if q:
        waiting=[r for r in waiting if r['sku']==q];reminding=[r for r in reminding if r['sku']==q]
    return dict(waiting=waiting,reminding=reminding,counts=counts)

@bp.get('/nhac')
def reminders():
    if not ready():return {'error':'Bảng thanh lý chưa sẵn sàng.'},503
    return reminder_lists(request.args.get('q','').strip()[:100])

@bp.get('/nhac/excel')
def reminders_excel():
    if not ready():
        return {'error': 'Bảng thanh lý chưa sẵn sàng.'}, 503
    data = reminder_lists()
    rows = [('Biên nhận', 'Khách hàng', 'Đã gửi', 'Ngày sau gửi', 'Quá hẹn', 'Trạng thái')]
    group=request.args.get('group')
    selected=data['waiting'] if group=='eligible' else data['reminding'] if group=='soon' else data['waiting']+data['reminding']
    for entry in selected:
        sent_at = datetime.fromisoformat(entry['sent_at']).strftime('%d/%m/%Y %H:%M')
        rows.append((entry['sku'], entry['customer_name'], sent_at,
                     entry['days_since_sent'], entry['overdue_days'], entry['reminder_label']))
    stream = workbook([('Đã gửi thông báo thanh lý', rows, (22, 31, 23, 17, 14, 20), {3, 4})])
    return send_file(stream, as_attachment=True, download_name='Da_gui_thong_bao_thanh_ly.xlsx',
                     mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')

@bp.get('')
def listing():
    if not ready():return {'error':'Bảng xác nhận thanh lý chưa được nâng cấp.'},503
    d1=parse_date(request.args.get('d1') or today(),'Từ ngày');d2=parse_date(request.args.get('d2') or today(),'Đến ngày')
    if d1>d2:d1,d2=d2,d1
    if (d2-d1).days>366:raise BusinessError('Khoảng ngày tối đa 366 ngày.')
    q=request.args.get('q','').strip()[:100]
    reminders=reminder_lists(q)
    waiting=reminders['waiting']
    state=request.args.get('state','all')
    if state not in ('all','PENDING','LIQUIDATED'):raise BusinessError('Trạng thái lọc không hợp lệ.')
    rows=_queue_rows(d1,d2,q,state)
    pending=[r for r in rows if r['status']=='PENDING']
    confirmed=[r for r in rows if r['status']=='LIQUIDATED']
    summary_rows=pending if state=='PENDING' else confirmed
    totals={k:sum((Decimal(str(r.get(k) or 0)) for r in summary_rows),Decimal(0)) for k in ('principal','interest','realized_amount')}
    scanned=None
    if q:
        loan=db.one('SELECT id,sku,loan_state FROM cd_loans WHERE sku=%s',(q,))
        if loan:
            exists=db.one('SELECT id,status FROM cd_liquidation_queue WHERE loan_id=%s',(loan['id'],))
            scanned=dict(loan,queued=bool(exists),queue_status=exists['status'] if exists else None)
    revision = _revision(pending) if pending and not q else None
    for r in pending:
        if r['scan_version'] != r['version']:
            r['blocked']='Phiếu đã thay đổi · bỏ và quét lại'
        elif live.lost_locked(r):
            r['blocked']='Đang khóa báo mất'
        elif not any(x['id']==r['loan_id'] for x in waiting):
            r['blocked']='Cần đối chiếu thông báo'
    return {'revision':revision,'d1':str(d1),'d2':str(d2),'q':q,'state':state,'waiting':waiting,'reminding':reminders['reminding'],'counts':reminders['counts'],'rows':rows,'pending_count':len(pending),
            'summary':{'count':len(summary_rows),'principal':totals['principal'],'interest':totals['interest'],
                       'total':totals['principal']+totals['interest'],'realized':totals['realized_amount']},'scanned':scanned}

@bp.post('/scan')
def scan():
    require_ready();sku=request.form.get('sku','').strip()[:255]
    if not sku:raise BusinessError('Quét hoặc nhập chính xác mã biên nhận.')
    with db.transaction():
        p=db.one('SELECT * FROM cd_loans WHERE sku=%s FOR UPDATE',(sku,))
        if not p:raise BusinessError('Không tìm thấy chính xác mã phiếu trong sổ SQL mới.')
        row=db.one('SELECT * FROM cd_liquidation_queue WHERE loan_id=%s FOR UPDATE',(p['id'],))
        if row:return {'ok':True,'sku':sku,'status':row['status'],'already':True}
        _validate(p)
        db.execute("""INSERT INTO cd_liquidation_queue(loan_id,sku,status,added_by,added_username,added_at,updated_at,scan_version)
          VALUES(%s,%s,'PENDING',%s,%s,%s,%s,%s)""",(p['id'],p['sku'],session.get('user_id'),session.get('user',''),now(),now(),p['version']))
    return {'ok':True,'sku':sku,'status':'PENDING','already':False}

@bp.post('/clear')
def clear():
    require_ready()
    with db.transaction():
        rows=_reviewed_queue()
        n=len(rows)
        db.execute("DELETE FROM cd_liquidation_queue WHERE status='PENDING' AND id IN %s",(tuple(r['queue_id'] for r in rows),))
    return {'ok':True,'cleared':n}

@bp.post('/<int:queue_id>/remove')
def remove(queue_id):
    require_ready()
    with db.transaction():
        row=db.one('SELECT status FROM cd_liquidation_queue WHERE id=%s FOR UPDATE',(queue_id,))
        if not row:raise BusinessError('Phiếu không còn trong danh sách.')
        if row['status']!='PENDING':raise BusinessError('Chỉ bỏ được phiếu chưa Duyệt.')
        db.execute('DELETE FROM cd_liquidation_queue WHERE id=%s',(queue_id,))
    return {'ok':True}

@bp.post('/approve')
def approve():
    require_ready();batch_id=None;created=[];created_ids=[];errors=[]
    with db.transaction():
        staged=_reviewed_queue()
        for p in staged:
            try:
                _validate(p)
            except BusinessError as error:
                raise BusinessError(f"{p['sku']} · {error} Chưa duyệt phiếu nào.") from error
        stamp=now()
        batch_id=db.execute('''INSERT INTO cd_liquidation_batches(confirmation_date,status,created_by,created_username,created_at,updated_by,updated_at)
          VALUES(%s,'CONFIRMED',%s,%s,%s,%s,%s)
          ON DUPLICATE KEY UPDATE id=LAST_INSERT_ID(id),status='CONFIRMED',updated_by=VALUES(updated_by),updated_at=VALUES(updated_at)''',
          (today(),session.get('user_id'),session.get('user',''),stamp,session.get('user_id'),stamp))
        principal_total=Decimal(0);interest_total=Decimal(0)
        for p in staged:
            principal=Decimal(str(p['principal_balance']))
            days,interest=_interest(p)
            before=live.snapshot(p);before['monthly_rate']=str(p['monthly_rate'])
            terms=live.unpack(p['terms_json']);terms.update(interest_carry='0',settled_on=str(today()))
            p.update(loan_state='LIQUIDATED',last_operation_id=6,principal_balance=Decimal(0),terms_json=C.packed(terms))
            live.update(p)
            req='liquidation-'+uuid.uuid4().hex
            log_id=live.post_log(p,6,before,-principal,interest,Decimal(0),principal+interest,days,req,
                'Xác nhận thanh lý · đợt #%s · chờ nhập tiền thực tế'%batch_id)
            log_terms=live.unpack(db.one('SELECT terms_json FROM cd_loan_logs WHERE id=%s',(log_id,))['terms_json'])
            log_terms['liquidation']={'batch_id':batch_id,'principal':str(principal),'interest':str(interest),'realization_pending':True}
            db.execute('UPDATE cd_loan_logs SET terms_json=%s WHERE id=%s',(C.packed(log_terms),log_id))
            item_id=db.execute('''INSERT INTO cd_liquidation_items(batch_id,loan_id,log_id,sku,principal,interest,status,approved_at,updated_by)
              VALUES(%s,%s,%s,%s,%s,%s,'CONFIRMED',%s,%s)''',(batch_id,p['id'],log_id,p['sku'],principal,interest,now(),session.get('user_id')))
            db.execute("UPDATE cd_liquidation_queue SET status='LIQUIDATED',current_item_id=%s,updated_at=%s WHERE id=%s",(item_id,now(),p['queue_id']))
            principal_total+=principal;interest_total+=interest;created.append(p['sku']);created_ids.append(p['id'])
        if not created:raise BusinessError('Không có phiếu nào đủ điều kiện thanh lý. '+ ' '.join(e['sku']+': '+e['error'] for e in errors))
        agg=db.one("SELECT COUNT(*) n,COALESCE(SUM(principal),0) principal,COALESCE(SUM(interest),0) interest,COALESCE(SUM(realized_amount),0) realized FROM cd_liquidation_items WHERE batch_id=%s AND status='CONFIRMED'",(batch_id,))
        db.execute('UPDATE cd_liquidation_batches SET loan_count=%s,principal_total=%s,interest_total=%s,realized_total=%s WHERE id=%s',(agg['n'],agg['principal'],agg['interest'],agg['realized'],batch_id))
    from . import sms
    for loan_id in created_ids:sms.sau_giao_dich(loan_id)
    return {'ok':True,'batch_id':batch_id,'approved':created,'errors':errors,'principal':str(principal_total),'interest':str(interest_total)}

@bp.post('/items/<int:item_id>/amount')
def realize(item_id):
    require_ready();amount=live.integer(request.form.get('amount'),'Tiền thanh lý thực tế',1)
    with db.transaction():
        item=db.one('SELECT * FROM cd_liquidation_items WHERE id=%s FOR UPDATE',(item_id,))
        if not item or item['status']!='CONFIRMED':raise BusinessError('Không tìm thấy phiên thanh lý đang hiệu lực.')
        if item['realized_amount'] is not None:raise BusinessError('Tiền thanh lý đã được ghi nhận; không thể ghi doanh thu lần thứ hai.')
        log=db.one('SELECT * FROM cd_loan_logs WHERE id=%s AND loan_id=%s FOR UPDATE',(item['log_id'],item['loan_id']))
        if not log or log['operation_id']!=6:raise BusinessError('Thiếu phiên thanh lý; cần đối soát trước khi ghi tiền.')
        if db.one('SELECT id FROM cd_payments WHERE log_id=%s LIMIT 1',(log['id'],)):raise BusinessError('Phiên đã có dòng tiền; không ghi trùng doanh thu.')
        total=Decimal(str(item['principal']))+Decimal(str(item['interest']))
        extra=max(Decimal(0),amount-total);discount=max(Decimal(0),total-amount);stamp=now()
        info=C.packed({'source':'cd_liquidation_items','batch_id':item['batch_id'],'method':'cash'})
        db.execute('''INSERT INTO cd_payments(log_id,channel,direction,amount,cashPay,cardPay,payment_ref,bank_snapshot,reconciliation_state)
          VALUES(%s,NULL,'IN',%s,%s,0,%s,%s,'RECORDED')''',(log['id'],amount,amount,live.reference(stamp,item['loan_id'],log['id']),info))
        log_terms=live.unpack(log['terms_json']);log_terms['liquidation'].update(realization_pending=False,realized_amount=str(amount),realized_at=str(stamp),payment_method='cash')
        db.execute('UPDATE cd_loan_logs SET happened_at=%s,extra_amount=%s,discount_amount=%s,terms_json=%s WHERE id=%s',(stamp,extra,discount,C.packed(log_terms),log['id']))
        db.execute('UPDATE cd_liquidation_items SET realized_amount=%s,realized_at=%s,updated_by=%s WHERE id=%s',(amount,stamp,session.get('user_id'),item_id))
        db.execute('''UPDATE cd_liquidation_batches SET realized_total=(SELECT COALESCE(SUM(realized_amount),0) FROM cd_liquidation_items WHERE batch_id=%s AND status='CONFIRMED'),updated_by=%s,updated_at=%s WHERE id=%s''',(item['batch_id'],session.get('user_id'),stamp,item['batch_id']))
    return {'ok':True,'item_id':item_id,'amount':str(amount),'realized_at':str(stamp),'channel':'CASH'}

@bp.post('/items/<int:item_id>/undo')
def undo(item_id):
    require_ready()
    with db.transaction():
        item=db.one('SELECT * FROM cd_liquidation_items WHERE id=%s FOR UPDATE',(item_id,))
        if not item or item['status']!='CONFIRMED':raise BusinessError('Phiên thanh lý không còn hiệu lực.')
        if item['realized_amount'] is not None:raise BusinessError('Đã ghi doanh thu tiền thanh lý; Hoàn tác bị khóa.')
        batch=db.one('SELECT * FROM cd_liquidation_batches WHERE id=%s FOR UPDATE',(item['batch_id'],))
        if not batch or parse_date(batch['confirmation_date'])!=today():raise BusinessError('Chỉ Hoàn tác trong ngày xác nhận thanh lý.')
        p=live.loan(item['loan_id'],True);log=db.one('SELECT * FROM cd_loan_logs WHERE id=%s AND loan_id=%s FOR UPDATE',(item['log_id'],item['loan_id']))
        if not log or live.latest(p['id'])['id']!=log['id']:raise BusinessError('Phiếu đã có giao dịch sau thanh lý; cần đối soát.')
        if db.one('SELECT id FROM cd_payments WHERE log_id=%s LIMIT 1',(log['id'],)):raise BusinessError('Phiên đã có dòng tiền; không được Hoàn tác.')
        terms=live.unpack(log['terms_json']);before=terms.get('before')
        if not isinstance(before,dict):raise BusinessError('Thiếu dữ liệu trước phiên; không thể khôi phục phiếu.')
        for key,value in before.items():
            if key in ('principal_balance',):p[key]=Decimal(str(value))
            elif key in ('interest_from','due_at') and value:p[key]=datetime.fromisoformat(str(value))
            elif key in ('loan_state','last_operation_id','receipt_lost','terms_json','note','employee_id','employee_name'):p[key]=value
        live.update(p)
        db.execute("UPDATE cd_liquidation_queue SET status='PENDING',current_item_id=NULL,scan_version=(SELECT version FROM cd_loans WHERE id=%s),updated_at=%s WHERE loan_id=%s",(p['id'],now(),p['id']))
        db.execute("UPDATE cd_liquidation_items SET status='REVERSED',log_id=NULL,undone_at=%s,updated_by=%s WHERE id=%s",(now(),session.get('user_id'),item_id))
        db.execute('DELETE FROM cd_loan_logs WHERE id=%s',(log['id'],))
        agg=db.one("SELECT COUNT(*) n,COALESCE(SUM(principal),0) principal,COALESCE(SUM(interest),0) interest,COALESCE(SUM(realized_amount),0) realized FROM cd_liquidation_items WHERE batch_id=%s AND status='CONFIRMED'",(item['batch_id'],))
        db.execute('UPDATE cd_liquidation_batches SET status=%s,loan_count=%s,principal_total=%s,interest_total=%s,realized_total=%s,updated_by=%s,updated_at=%s WHERE id=%s',
          ('CONFIRMED' if agg['n'] else 'REVERSED',agg['n'],agg['principal'],agg['interest'],agg['realized'],session.get('user_id'),now(),item['batch_id']))
    return {'ok':True,'sku':item['sku'],'status':'PENDING'}
