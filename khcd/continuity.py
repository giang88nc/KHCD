"""Read-through fallback for existing loans. The payment ledger is always local."""
import hmac
import json
import re
import threading
import time
from datetime import timedelta
from urllib.request import urlopen

import pymysql
from flask import current_app, g

from . import db
from .domain import BusinessError, now


def live_mode():
    return current_app.config['CUSTOMER_MASTER']=='kk' and str(current_app.config['CD_LIVE'])=='1'


def may_read():
    """Keep the same KHBL permission check, even during a KK outage."""
    from .auth import source_table
    user=getattr(g,'auth_user',None)
    if not user or not user['is_active']:
        return False
    if user['is_superuser']:
        return True
    source=source_table().split('.')[0]
    return bool(db.one(f"SELECT 1 FROM {source}.user_module_access WHERE user_id=%s AND module='KHACH_HANG' AND can_view=1",(user['id'],)))


def _state():
    return current_app.extensions.setdefault('khcd-continuity', {
        'lock':threading.Lock(), 'probe_lock':threading.Lock(), 'last':0, 'status':{},
        'sync_at':0,'customers_at':0,'failures':{}})


def unavailable(kind):
    state=_state()
    return (state['failures'].get(kind,0)>time.monotonic()
            or (state['status'].get(kind) is False and time.monotonic()-state['last']<35))


def failure(kind):
    _state()['failures'][kind]=time.monotonic()+15


def success(kind):
    _state()['failures'].pop(kind,None)


def probe(force=False):
    if not live_mode():
        return dict(bridge=True,customers=True,employees=True)
    state=_state()
    if not force and time.monotonic()-state['last']<12 and state['status']:
        return dict(state['status'])
    with state['probe_lock']:
        if not force and time.monotonic()-state['last']<12 and state['status']:
            return dict(state['status'])
        result=dict(bridge=False,customers=False,employees=False)
        try:
            if not current_app.testing:
                with urlopen('http://127.0.0.1:18202/health/kk',timeout=3) as response:
                    info=json.load(response)
                if info.get('app')=='KHBL Customer Bridge' and info.get('target')=='kk':
                    result.update(bridge=True,customers=info.get('customers') is True,
                                  employees=info.get('employees') is True)
        except (OSError,ValueError):
            # The process can be alive while the remote database is down.
            try:
                with urlopen('http://127.0.0.1:18202/health',timeout=1) as response:
                    info=json.load(response)
                result['bridge']=info.get('app')=='KHBL Customer Bridge' and info.get('target')=='kk'
            except (OSError,ValueError):
                pass
        previous=state['status']
        for kind in ('customers','employees'):
            if not result[kind]:
                failure(kind)
            elif previous.get(kind) is False or unavailable(kind):
                success(kind)
                state['sync_at']=state['customers_at']=0
                from . import customer_master as master
                master.cache_clear()
                master._employees_cache.update(at=0,rows=None)
        state.update(last=time.monotonic(),status=result)
        return dict(result)


def _save(category,key,values,stamp):
    db.execute("""INSERT INTO cd_kk_cache(category,ref_id,payload,synced_at) VALUES(%s,%s,%s,%s)
               ON DUPLICATE KEY UPDATE payload=IF(synced_at<=%s,%s,payload),synced_at=GREATEST(synced_at,%s)""",
               (category,key,values,stamp,stamp,values,stamp))


def store_roster(rows,stamp=None):
    # Replace the whole list atomically, including removals. An empty valid list revokes all.
    clean=[dict(EmpID=str(r['EmpID']),EmpName=str(r['EmpName'])) for r in rows
           if r.get('EmpID') and r.get('EmpName')]
    if len(clean)!=len(rows) or len({x['EmpID'] for x in clean})!=len(clean):
        raise BusinessError('Danh sách nhân viên KK không hợp lệ.')
    _save('employees','active',json.dumps(clean,ensure_ascii=False),stamp or now())


def roster():
    row=db.one("SELECT payload,synced_at FROM cd_kk_cache WHERE category='employees' AND ref_id='active'")
    if not row:
        return None
    age=now()-row['synced_at']
    if not timedelta(0)<=age<timedelta(hours=int(current_app.config['KK_OFFLINE_HOURS'])):
        return None
    return row


def fallback_roster():
    if not live_mode() or not may_read():
        raise BusinessError('Không có quyền sử dụng danh sách nhân viên dự phòng.')
    row=roster()
    if not row:
        raise BusinessError('Chưa có danh sách nhân viên còn hiệu lực. Chỉ có thể tra cứu, cần kết nối lại KK.')
    g.kk_fallback={'source':'mysql','synced_at':str(row['synced_at'])}
    return json.loads(row['payload'])


def _clean(value):
    return str(value or '').strip()


def _document(value):
    number=_clean(value)
    if re.fullmatch(r'[0-9]{9}|[0-9]{12}',number) and len(set(number))>1:
        return number
    return ''


def linked(loan,customer):
    cid=loan.get('cust_id')
    return bool(cid and isinstance(customer,dict) and
                (customer.get('id') or customer.get('CustID'))==cid and
                all(not customer.get(k) or customer[k]==cid for k in ('id','CustID')))


def _missing(loan,customer):
    from .live_loans import lost_locked
    return (loan['loan_state']=='ACTIVE' and linked(loan,customer)
            and not lost_locked(loan) and _clean(customer.get('name')) and loan['phone']
            and not any(_clean(customer.get(k)) for k in ('cccd','CMND')))


def _phones(row):
    from .document_contacts import normalize_phone
    for key in ('Phone','GhiChu2','GhiChu3'):
        try:
            yield normalize_phone(row.get(key))
        except BusinessError:
            continue


def _supplements(people):
    """CustID is the only lookup key. A phone can veto a link, never create one."""
    from . import document_contacts as contacts
    from .live_loans import unpack
    candidates={cid:r for cid,r in people.items() if str(r.get('Active')) in ('1','True')
                and _clean(r.get('CustName')) and _document(r.get('CMND'))}
    if not candidates:
        return {}
    rows=db.all("""SELECT p.id,p.cust_id,p.customer_snapshot,p.phone,p.loan_state,p.receipt_lost,p.terms_json,
                d.source_id,d.cust_id contact_id,d.phone contact_phone
                FROM cd_loans p LEFT JOIN """+contacts.table()+""" d
                ON d.source_type='KHCD_LOAN' AND d.source_id=CAST(p.id AS CHAR)
                WHERE p.loan_state='ACTIVE' AND p.cust_id IN %s ORDER BY p.id""",(tuple(candidates),))
    by_id={}
    conflicts=set()
    for p in rows:
        cid=p['cust_id']
        if cid not in candidates:
            continue
        c=unpack(p['customer_snapshot'])
        if not linked(p,c):
            continue
        number=_document(candidates[cid]['CMND'])
        if any(_document(c.get(k)) not in ('',number) for k in ('cccd','CMND')):
            conflicts.add(cid)
        if not _missing(p,c):
            continue
        if p['source_id'] is not None and (p['contact_id']!=cid or p['contact_phone']!=p['phone']):
            continue
        if p['phone'] not in _phones(candidates[cid]):
            continue
        info=by_id.setdefault(cid,dict(cust_id=cid,cccd=number,loans={}))
        info['loans'][str(p['id'])]=identity_ref(p,c['name'],number)
    return {cid:info for cid,info in by_id.items() if cid not in conflicts}


def store_customers(rows,stamp=None,*,requested=None):
    # Only a complete, committed KK lookup may authorize an identity supplement.
    # A missing, duplicate, inactive or cleared record revokes the previous supplement.
    stamp=stamp or now()
    people={}
    expected=set(requested) if requested is not None else None
    for row in rows:
        cid=str(row['CustID'])
        if expected is not None and cid not in expected:
            continue
        people[cid]=row if cid not in people else {}
    docs=_supplements(people) if expected is not None else {}
    values=[]
    for cid in sorted(expected if expected is not None else people):
        row=people.get(cid,{})
        info=dict(name=row.get('CustName') or '',active=str(row.get('Active') or '0'),
                  gender=row.get('Gender'))
        if cid in docs:
            info['identity']=docs[cid]
        values.append(('customer',cid,json.dumps(info,ensure_ascii=False),stamp))
    if values:
        with db.db().cursor() as cur:
            cur.executemany("""INSERT INTO cd_kk_cache(category,ref_id,payload,synced_at)
                VALUES(%s,%s,%s,%s) ON DUPLICATE KEY UPDATE
                payload=IF(synced_at<=VALUES(synced_at),VALUES(payload),payload),
                synced_at=GREATEST(synced_at,VALUES(synced_at))""",values)


def identity_ref(loan,name,number):
    # Opaque quote revision. Never copy the document number into the financial log.
    values=[loan['id'],loan['cust_id'],loan['phone'],_clean(name),_clean(number)]
    body=json.dumps(values,ensure_ascii=False).encode('utf8')
    return hmac.new(current_app.secret_key.encode('utf8'),b'khcd-kk-identity\0'+body,'sha256').hexdigest()


def supplement(loan,customer,*,lock=False):
    """Overlay only an absent document in memory. Never mutate a conversion snapshot."""
    if not live_mode() or not _missing(loan,customer) or not may_read():
        return customer
    cid=loan['cust_id']
    row=db.one("""SELECT ref_id,payload,synced_at FROM cd_kk_cache WHERE category='customer'
                AND ref_id=%s"""+(' FOR SHARE' if lock else ''),(cid,))
    return _from_cache(loan,customer,row)


def _from_cache(loan,customer,row):
    cid=loan['cust_id']
    hours=min(24,int(current_app.config['KK_OFFLINE_HOURS']))
    if not row or row['ref_id']!=cid or not timedelta(0)<=now()-row['synced_at']<timedelta(hours=hours):
        return customer
    info=json.loads(row['payload'])
    doc=info.get('identity') if isinstance(info,dict) else None
    if (not isinstance(doc,dict) or info.get('active') not in ('1','True') or not _clean(info.get('name'))
            or doc.get('cust_id')!=cid or not _document(doc.get('cccd'))
            or not isinstance(doc.get('loans'),dict)
            or doc['loans'].get(str(loan['id']))!=identity_ref(loan,customer['name'],doc['cccd'])):
        return customer
    return dict(customer,cccd=doc['cccd'],CMND=doc['cccd'],kk_identity=dict(
        name=_clean(info['name']),synced_at=str(row['synced_at'])))


def directory(q,page):
    if not live_mode() or not may_read():
        return dict(rows=[],total=None,can_edit=False)
    # Use the same receipt binding as the desk, including while searching by ID.
    # Only read full snapshots for the small subset with a possible supplement.
    source=""" FROM (SELECT cust_id,MAX(id) id FROM cd_loans WHERE loan_state='ACTIVE'
              AND cust_id<>'' GROUP BY cust_id) t JOIN cd_loans p ON p.id=t.id
              LEFT JOIN cd_kk_cache k ON k.category='customer' AND k.ref_id=p.cust_id
              AND k.synced_at BETWEEN NOW()-INTERVAL 24 HOUR AND NOW() """
    name="COALESCE(NULLIF(JSON_UNQUOTE(JSON_EXTRACT(k.payload,'$.name')),''),JSON_UNQUOTE(JSON_EXTRACT(p.customer_snapshot,'$.name')),'')"
    docs={}
    candidates=db.all("""SELECT p.id,p.cust_id,p.phone,p.customer_snapshot,p.loan_state,
                      p.receipt_lost,p.terms_json,k.ref_id,k.payload,k.synced_at"""+source+
                      " WHERE JSON_EXTRACT(k.payload,'$.identity') IS NOT NULL")
    for loan in candidates:
        customer=json.loads(loan['customer_snapshot'])
        if _missing(loan,customer):
            resolved=_from_cache(loan,customer,loan)
            if resolved is not customer:
                docs[loan['cust_id']]=resolved['cccd']
    params=[]
    if q:
        source+=f" WHERE p.cust_id LIKE %s OR p.phone LIKE %s OR {name} LIKE %s OR JSON_UNQUOTE(JSON_EXTRACT(p.customer_snapshot,'$.cccd')) LIKE %s"
        params=['%'+q+'%']*4
        hits=tuple(cid for cid,number in docs.items() if q in number)
        if hits:
            source+=" OR p.cust_id IN %s"
            params.append(hits)
    total=db.one("SELECT COUNT(*) n"+source,params)['n']
    rows=db.all(f"SELECT p.cust_id id,p.phone,{name} name,JSON_UNQUOTE(JSON_EXTRACT(p.customer_snapshot,'$.cccd')) cccd "
                +source+" ORDER BY p.id DESC LIMIT 20 OFFSET %s",params+[(page-1)*20])
    for row in rows:
        if row['id'] in docs:
            row['cccd']=docs[row['id']]
    return dict(rows=rows,total=total,can_edit=False,offline=True)


def queue_review(log_id):
    """Called in the same MySQL transaction as a fallback log."""
    _save('review',str(log_id),'{"state":"pending"}',now())


def reviews(pending=False):
    clause=" AND JSON_UNQUOTE(JSON_EXTRACT(k.payload,'$.state'))='pending'" if pending else ''
    rows=db.all("""SELECT x.id,x.loan_id,l.sku,l.cust_id,l.phone,x.happened_at,x.operation_id,x.employee_id,
                 x.employee_name,x.actor_legacy,k.payload,k.synced_at,
                 JSON_UNQUOTE(JSON_EXTRACT(x.terms_json,'$.kk_fallback.synced_at')) roster_at,
                 JSON_UNQUOTE(JSON_EXTRACT(x.terms_json,'$.kk_fallback.identity_ref')) identity_ref
                 FROM cd_kk_cache k JOIN cd_loan_logs x ON x.id=CAST(IF(k.category='review',k.ref_id,NULL) AS UNSIGNED)
                 JOIN cd_loans l ON l.id=x.loan_id WHERE k.category='review'
                 AND JSON_EXTRACT(x.terms_json,'$.kk_fallback') IS NOT NULL"""+clause+
                " ORDER BY x.id DESC")
    for r in rows:
        r.update(json.loads(r.pop('payload')))
    return rows


def _committed_customers(ids):
    from . import customer_master as master
    result=master.call('batch',ids=ids,for_offline=True)
    if result.get('committed') is not True or not isinstance(result.get('rows'),list):
        raise BusinessError('Chưa xác nhận nguồn đọc KK cho hồ sơ dự phòng.')
    return result['rows']


def review_pending(employees):
    """Never replay a transaction or change a customer. Compare immutable identifiers."""
    from . import sms
    rows=reviews(pending=True)
    if not rows:
        return
    staff={str(r['EmpID']) for r in employees}
    ids=sorted({r['cust_id'] for r in rows if r['cust_id']})
    customers={}
    for i in range(0,len(ids),250):
        people=_committed_customers(ids[i:i+250])
        for p in people:
            cid=str(p['CustID'])
            customers[cid]=p if cid not in customers else {}
    # No outbound sends, edits or cancellations on recovery.
    sms.reconcile_statuses()
    for row in rows:
        problems=[]
        if row['employee_id'] not in staff:problems.append('Nhân viên không có trong danh sách đang hoạt động')
        person=customers.get(row['cust_id'],{})
        if str(person.get('Active')) not in ('True','1'):
            problems.append('Cần kiểm tra CustID hoặc trạng thái khách')
        elif row['identity_ref'] and row['identity_ref']!=identity_ref(
                dict(row,id=row['loan_id']),person.get('CustName'),person.get('CMND')):
            problems.append('Họ tên hoặc CCCD/CMND trên KK đã thay đổi sau khi đối chiếu')
        if db.one("""SELECT g.id FROM cd_sms_log g LEFT JOIN """+sms.so_bang()+sms.SENDER_JOIN+
                  """ WHERE g.loan_id=%s AND (z.id IS NULL OR g.status<>z.status OR
                    (g.created_at<=%s AND g.status IN ('sending','retry','queued'))) LIMIT 1""",
                  (sms.NGUON,row['loan_id'],row['happened_at'])):
            problems.append('Kiểm tra sổ nhắc hẹn')
        result=dict(state='check' if problems else 'ok',issues=problems)
        db.execute("""UPDATE cd_kk_cache SET payload=%s,synced_at=%s WHERE category='review'
                   AND ref_id=%s AND JSON_UNQUOTE(JSON_EXTRACT(payload,'$.state'))='pending'""",
                   (json.dumps(result,ensure_ascii=False),now(),str(row['id'])))


def review_count():
    if not live_mode() or not may_read():
        return 0
    return db.one("""SELECT COUNT(*) n FROM cd_kk_cache WHERE category='review'
                  AND JSON_UNQUOTE(JSON_EXTRACT(payload,'$.state')) IN ('check','pending')""")['n']


def schedule_sync(status):
    """Bounded refresh during active use. Recheck actor in the authenticated bridge."""
    from . import customer_master as master
    app=current_app._get_current_object()
    if app.testing or app.config['DB_READ_ONLY'] or not live_mode():
        return
    state=_state()
    if (state['sync_at'] and time.monotonic()-state['sync_at']<240) or not status['employees'] or not may_read():
        return
    if not state['lock'].acquire(False):
        return
    user=dict(g.auth_user)
    def work():
        try:
            with app.app_context():
                g.auth_user=user
                employees=master.employees(refresh=True)
                state['sync_at']=time.monotonic()
                if status['customers']:
                    review_pending(employees)
                if status['customers'] and (not state['customers_at'] or time.monotonic()-state['customers_at']>=1800):
                    ids=[row['cust_id'] for row in db.all("SELECT DISTINCT cust_id FROM cd_loans WHERE loan_state='ACTIVE' AND cust_id<>'' ORDER BY cust_id")]
                    for i in range(0,len(ids),250):
                        stamp=now()
                        batch=ids[i:i+250]
                        store_customers(_committed_customers(batch),stamp,requested=batch)
                    db.execute("DELETE FROM cd_kk_cache WHERE category='customer' AND synced_at<NOW()-INTERVAL 24 HOUR")
                    state['customers_at']=time.monotonic()
        except (BusinessError,pymysql.MySQLError,ValueError,KeyError):
            app.logger.warning('Chưa làm mới được dữ liệu KK dự phòng.')
        finally:
            state['lock'].release()
    threading.Thread(target=work,name='khcd-kk-refresh',daemon=True).start()
