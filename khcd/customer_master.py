"""KK master customer access through the private, authenticated KHBL service."""
import hashlib
import hmac
import json
import time
import uuid
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError
from flask import current_app, g
from . import db, continuity
from .domain import BusinessError


class Unavailable(BusinessError):
    pass


class Denied(BusinessError):
    pass


def enabled():
    return current_app.config.get('CUSTOMER_MASTER')=='kk'


def call(action,**payload):
    if current_app.testing:
        raise Unavailable('Kết nối khách thật bị chặn trong kiểm thử.')
    kind = ('employees' if action=='employees' else 'customers' if action in
            ('get','list','batch','batch_sms','search_ids','directory','save') else None)
    if action=='popup' and payload.get('method')=='POST':
        kind='customers'
    if kind and continuity.unavailable(kind):
        raise Unavailable('KK tạm ngắt. Dùng biên nhận đã lưu để tra cứu, không ghi khách mới.')
    if action=='save' or (action=='popup' and str(payload.get('method','GET')).upper()!='GET'):cache_clear()   # ghi → bỏ cache hồ sơ
    actor=getattr(g,'auth_user',None)
    if not actor:raise Unavailable('Cần đăng nhập để truy cập khách KK.')
    try:
        key=Path(current_app.config['CUSTOMER_BRIDGE_KEY_FILE']).read_text().strip().encode()
        body=json.dumps(dict(payload,action=action,actor=actor['id'],actor_proof=hmac.new(key,actor['password'].encode(),hashlib.sha256).hexdigest()),ensure_ascii=False).encode()
        stamp=str(int(time.time()));nonce=uuid.uuid4().hex
        signature=hmac.new(key,stamp.encode()+b'\n'+nonce.encode()+b'\n'+body,hashlib.sha256).hexdigest()
        req=Request('http://127.0.0.1:18202/v1/customers',data=body,headers={'Content-Type':'application/json',
            'X-KHCD-Time':stamp,'X-KHCD-Nonce':nonce,'X-KHCD-Signature':signature})
        with urlopen(req,timeout=90 if action in ('popup','pawn_images','pawn_qr') else 45 if action=='save' else 4 if kind else 12) as response:
            result=json.load(response)
        if result.get('error'):raise Unavailable(result['error'])
        if kind:continuity.success(kind)
        return result
    except HTTPError as error:
        try:message=json.load(error).get('error')
        except Exception:message=None
        if error.code in (401,403):
            raise Denied(message or 'Chưa có quyền truy cập dữ liệu KK.') from None
        if error.code<500:raise BusinessError(message or 'Yêu cầu dữ liệu KK chưa hợp lệ.') from None
        if kind and error.code>=500:
            continuity.failure(kind)
        raise Unavailable(message or 'Dịch vụ khách KK từ chối yêu cầu.') from None
    except (OSError,URLError,ValueError):
        if kind:continuity.failure(kind)
        raise Unavailable('Chưa kết nối được khách KK. Nếu vừa lưu, giữ mã yêu cầu và kiểm tra kết quả trước khi gửi lại.') from None


# DS nhân viên KK (T_EMPLOYEE) đổi rất hiếm nhưng trang quầy hỏi cầu nối MỖI lượt mở — và cầu nối mở kết nối
# ODBC mới tới SQL Server 2005 trên PC KK mỗi lần, thỉnh thoảng treo vài giây (đo 18/09/2026: một lượt 5,4 s).
# Cache trong tiến trình 10 phút; bên cần chắc chắn (kiểm EmpID lúc lập phiếu) gọi employees(refresh=True) khi không thấy.
EMPLOYEES_TTL=600
_employees_cache={'at':0.0,'rows':None}

def employees(refresh=False):
    """Danh sách nhân viên KK, cache 10 phút trong tiến trình (bỏ cache khi chạy kiểm thử)."""
    if current_app.testing:return call('employees')['rows']
    if continuity.live_mode() and not continuity.may_read():
        raise Denied('Chưa có quyền xem dữ liệu khách hàng.')
    if continuity.unavailable('employees'):
        raise Unavailable('Mất kết nối nhân viên KK.')
    if not refresh and _employees_cache['rows'] is not None and time.time()-_employees_cache['at']<EMPLOYEES_TTL:
        return _employees_cache['rows']
    from .domain import now
    stamp=now()
    rows=call('employees')['rows']
    if continuity.live_mode() and not current_app.config['DB_READ_ONLY']:
        continuity.store_roster(rows,stamp)
    _employees_cache.update(at=time.time(),rows=rows)
    return rows


def desk_employees(refresh=False):
    try:
        return employees(refresh)
    except Unavailable:
        if not continuity.live_mode():
            raise
        return continuity.fallback_roster()


def photo_links(customer,cid):
    from flask import url_for
    # Legacy responses lacking the flag keep the old lookup. Never suppress a local loan photo.
    result={}
    for slot,part,key in [('anh_truoc','mat-truoc','ImagePathMatTruoc'),('anh_sau','mat-sau','ImagePathMatSau')]:
        if key in customer and not str(customer[key] or '').strip():continue
        result[slot]=url_for('customer_popup.api',path=f'banle/khach-hang/{cid}/anh/{part}/')
    return result


def adapt(row):
    if not row:return None
    return dict(row,id=str(row['CustID']),name=row.get('CustName') or '',phone=row.get('Phone') or '',
                phone2=row.get('GhiChu2') or '',phone3=row.get('GhiChu3') or '',cccd=row.get('CMND') or '',addr=row.get('Address') or '',
                gender=(None if row.get('Gender') is None else row.get('Gender') in (True,1,'1','True','true')))   # I_CUSTOMER.Gender: True=Nam, False=Nữ, None=chưa rõ


# CACHE HỒ SƠ KHÁCH KK theo CustID (18/09/2026): mỗi lượt get/batch qua cầu nối mở kết nối ODBC tới SQL Server
# 2005 trên PC KK, đo 200–380 ms — Tổng quan (2 batch), Khách hàng, popup XEM đều trả giá này. Hồ sơ khách
# đổi rất hiếm ⇒ giữ 2 phút trong tiến trình; MỌI lượt ghi (save / popup POST) xóa sạch cache để không đọc cũ.
CUSTOMER_TTL=120
BATCH_LIMIT=1000  # thấp hơn giới hạn 2.100 tham số của SQL Server; KHCD có tối đa 1.000 phiếu đang mở
_customer_cache={}   # cid -> (thời điểm, hồ sơ đã adapt)

def _cache_get(cid):
    hit=_customer_cache.get(str(cid))
    return dict(hit[1]) if hit and time.time()-hit[0]<CUSTOMER_TTL and not current_app.testing else None

def _cache_put(row):
    if row and not current_app.testing:_customer_cache[str(row['id'])]=(time.time(),dict(row))

def cache_clear():
    _customer_cache.clear();_listing_cache.clear()

def get(cid):
    if continuity.live_mode() and not current_app.testing and not continuity.may_read():
        raise Denied('Chưa có quyền xem dữ liệu khách hàng.')
    cached=None if getattr(g,'kk_force_read',False) or continuity.unavailable('customers') else _cache_get(cid)
    if cached and not {'ImagePathMatTruoc','ImagePathMatSau'}.issubset(cached):
        cached=None
    if cached is not None:return {'customer':cached,'cached':True}
    result=call('get',id=str(cid));result['customer']=adapt(result['customer'])
    _cache_put(result['customer'])
    return result


_listing_cache={}   # (q,page) -> (thời điểm, kết quả) — tìm khách trên KK 220–390 ms; giữ 60 s, xóa khi có ghi
LISTING_TTL=60

_recent_customer_cache={'at':0.0,'ids':[]}
RECENT_CUSTOMER_TTL=10

def recent_customer_ids(limit=1000):
    """CustID theo lần giao dịch KHCD mới nhất; dữ liệu chỉ dùng để sắp thứ tự danh sách KK."""
    if not current_app.config.get('CD_LIVE') or current_app.testing:return []
    if time.time()-_recent_customer_cache['at']<RECENT_CUSTOMER_TTL:
        return _recent_customer_cache['ids'][:limit]
    rows=db.all('''SELECT p.cust_id,MAX(l.happened_at) latest_at
        FROM cd_loans p JOIN cd_loan_logs l ON l.loan_id=p.id
        WHERE p.cust_id IS NOT NULL AND p.cust_id<>'' AND l.operation_id<>8
        GROUP BY p.cust_id ORDER BY latest_at DESC,p.cust_id LIMIT %s''',(limit,))
    ids=[str(row['cust_id']) for row in rows]
    _recent_customer_cache.update(at=time.time(),ids=ids)
    return ids

def listing(q='',page=1):
    key=(str(q),int(page));hit=_listing_cache.get(key)
    if continuity.live_mode() and not current_app.testing and not continuity.may_read():
        raise Denied('Chưa có quyền xem dữ liệu khách hàng.')
    if continuity.unavailable('customers'):raise Unavailable('KK tạm ngắt.')
    if hit and time.time()-hit[0]<LISTING_TTL and not current_app.testing:return hit[1]
    result=call('list',q=q,page=page)
    result['rows']=[adapt(r) for r in result['rows']]
    for r in result['rows']:_cache_put(r)
    if not current_app.testing:_listing_cache[key]=(time.time(),result)
    return result

def recent_page(page=1):
    """Fetch only the 20 KK profiles needed for this recent-activity page."""
    page=max(1,int(page));ids=recent_customer_ids();total=len(ids)
    selected=ids[(page-1)*20:page*20]
    if not selected:
        return {'rows':[],'total':total,'can_edit':bool(call('permissions').get('can_edit'))}
    result=call('batch',ids=selected)
    by_id={str(row['CustID']):adapt(row) for row in result['rows']}
    return {'rows':[by_id[cid] for cid in selected if cid in by_id],
            'total':total,'can_edit':bool(result.get('can_edit'))}


def hydrate(rows):
    """Persisted CustID only. Never resolve an old pawn by today's phone value."""
    if not rows:return rows
    ids=sorted({str(r['pmv_cust_id']) for r in rows if r.get('pmv_cust_id')})
    lookup={};error=None
    if continuity.live_mode() and not current_app.testing and not continuity.may_read():return rows
    for cid in list(ids):
        hit=_cache_get(cid)
        if hit is not None:lookup[cid]=hit;ids.remove(cid)
    # Gửi một batch lớn để tránh nhiều lượt mở kết nối ODBC tuần tự; giới hạn
    # 1.000 vẫn nằm dưới mức 2.100 tham số của SQL Server.
    for i in range(0,len(ids),BATCH_LIMIT):
        try:
            for r in call('batch',ids=ids[i:i+BATCH_LIMIT])['rows']:
                lookup[str(r['CustID'])]=adapt(r);_cache_put(lookup[str(r['CustID'])])
        except (Unavailable,Denied) as exc:error=str(exc);break
    for row in rows:
        c=lookup.get(str(row.get('pmv_cust_id') or ''))
        row.update(customer_name=c['name'] if c else row.get('customer_name'),cccd=c['cccd'] if c else row.get('cccd'),
                   addr=c['addr'] if c else None,customer_phone=c['phone'] if c else None,
                   customer_id=c['id'] if c else None,customer_gender=c.get('gender') if c else None,
                   customer_source_error=error or (None if c else 'Chưa có liên kết khách KK đã xác định.'))
    return rows


def hydrate_sms(rows):
    """Hydrate just the current name/gender required by SMS templates."""
    if not rows:return rows
    ids=sorted({str(r['pmv_cust_id']) for r in rows if r.get('pmv_cust_id')})
    lookup={};missing=[]
    if continuity.live_mode() and not current_app.testing and not continuity.may_read():return rows
    for cid in ids:
        hit=_cache_get(cid)
        if hit is None:missing.append(cid)
        else:lookup[cid]=hit
    if missing:
        try:
            for raw in call('batch_sms',ids=missing)['rows']:
                cid=str(raw['CustID'])
                row={'id':cid,'name':raw.get('CustName') or '',
                     'gender':None if raw.get('Gender') is None else raw.get('Gender') in (True,1,'1','True','true')}
                lookup[cid]=row
        except Unavailable:
            if continuity.live_mode() and continuity.may_read():
                for cached in db.all("SELECT ref_id,payload FROM cd_kk_cache WHERE category='customer' AND ref_id IN %s AND synced_at BETWEEN NOW()-INTERVAL 24 HOUR AND NOW()",(tuple(missing),)):
                    info=json.loads(cached['payload'])
                    if info.get('active') in ('True','1'):lookup[cached['ref_id']]=info
        except Denied:
            lookup={}
    for row in rows:
        c=lookup.get(str(row.get('pmv_cust_id') or ''))
        row['customer_name']=c['name'] if c else None
        row['customer_gender']=c.get('gender') if c else None
        row['customer_source_error']=None if c else 'Chưa có liên kết khách KK đã xác định.'
    return rows


def history(cid):
    if str(current_app.config.get('CD_LIVE','0'))=='1':return db.all("SELECT id,sku,principal_balance value,CASE loan_state WHEN 'ACTIVE' THEN 1 WHEN 'REDEEMED' THEN 5 WHEN 'LIQUIDATED' THEN 6 ELSE 0 END status,opened_at date1 FROM cd_loans WHERE cust_id=%s ORDER BY id DESC LIMIT 30",(cid,))
    return db.all('SELECT p.id,p.sku,p.value,p.status,p.date1 FROM pawn p JOIN khcd_pawn_customer k ON k.pawn_id=p.id WHERE k.pmv_cust_id=%s ORDER BY p.id DESC LIMIT 30',(cid,))
