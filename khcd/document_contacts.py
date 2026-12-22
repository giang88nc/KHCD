"""Shared document contact; writes share the cd_loans MySQL transaction."""
import re
from flask import current_app, session
from . import db
from .domain import BusinessError


def table():
    name=current_app.config.get('DOCUMENT_CONTACT_DB','khj_bl')
    if not re.fullmatch(r'[A-Za-z0-9_]+',name): raise BusinessError('CSDL liên hệ không hợp lệ.')
    return '`'+name+'`.document_contacts'


def normalize_phone(value):
    raw=str(value or '').strip()
    if not re.fullmatch(r'[+0-9 .()-]+',raw): raise BusinessError('SĐT trên phiếu không hợp lệ.')
    phone=re.sub(r'[^0-9]','',raw)
    if phone.startswith('84'): phone='0'+phone[2:]
    if not re.fullmatch(r'0[0-9]{9,10}',phone): raise BusinessError('SĐT trên phiếu cần 10–11 số, bắt đầu bằng 0.')
    return phone


def save(p, customer):
    db.execute('INSERT INTO '+table()+" (source_type,source_id,document_code,cust_id,customer_name,phone,created_at,updated_at,updated_by) VALUES ('KHCD_LOAN',%s,%s,%s,%s,%s,NOW(),NOW(),%s)",
        (str(p['id']),p['sku'],p['cust_id'] or '',customer.get('name') or '',p['phone'],session.get('user','')))


def apply(p, customer):
    customer=customer if isinstance(customer,dict) else {}
    contact=db.one('SELECT * FROM '+table()+" WHERE source_type='KHCD_LOAN' AND source_id=%s",(str(p['id']),))
    if contact and contact['cust_id'] != (p['cust_id'] or ''): raise BusinessError('CustID không khớp liên hệ đã lưu trên phiếu.')
    if contact and contact['phone'] != p['phone']: raise BusinessError('SĐT phiếu khác bản liên hệ; cần đối soát trước khi in/gửi SMS.')
    return dict(customer,name=contact['customer_name'] if contact else customer.get('name',''),phone=contact['phone'] if contact else p['phone'])


def delete(lid):
    db.execute('DELETE FROM '+table()+" WHERE source_type='KHCD_LOAN' AND source_id=%s",(str(lid),))


def hydrate(rows):
    if not rows: return
    contacts=db.all('SELECT * FROM '+table()+" WHERE source_type='KHCD_LOAN' AND source_id IN ("+','.join(['%s']*len(rows))+')',tuple(str(r['id']) for r in rows))
    mapped={r['source_id']:r for r in contacts}
    for row in rows:
        contact=mapped.get(str(row['id']))
        if contact:
            if contact['cust_id'] != (row.get('cust_id') or '') or contact['phone'] != row['phone']:
                raise BusinessError('Liên hệ không khớp phiếu '+str(row.get('sku') or row['id']))
            row['customer_name']=contact['customer_name']
        row['customer_phone']=contact['phone'] if contact else row['phone']
