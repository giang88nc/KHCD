import uuid
import pytest
from khcd import db, live_loans as L, customer_master as M, document_contacts as DC
from khcd.domain import BusinessError
from tests.test_native_loans import native, create, cancel


def test_phone_snapshot_print_and_delete(native,client,monkeypatch):
    first,data=create(client)
    data.update(request_key=uuid.uuid4().hex,document_phone='+84 900.000.002')
    response=client.post('/camdo/lap-phieu',data=data,headers={'Accept':'application/json'})
    assert response.status_code==201,response.json
    second=int(response.json['url'].rsplit('/',1)[-1])
    monkeypatch.setattr(M,'get',lambda cid:{'customer':dict(id=cid,name='Tên đã đổi',phone='0900000099',Active=1)})
    with native.app_context():
        assert L.loan(second)['phone']=='0900000002'
        assert L.receipt_context(first)['customer']['phone']=='0900000001'
        ctx=L.receipt_context(second)
        assert ctx['customer']['phone']=='0900000002'
        assert ctx['customer']['name']=='Khách QA'
        rows=[dict(L.loan(first),customer_phone='0900000099'),dict(L.loan(second),customer_phone='0900000099')]
        DC.hydrate(rows)
        assert [r['customer_phone'] for r in rows]==['0900000001','0900000002']
    assert cancel(client,second).status_code==200
    with native.app_context():
        assert db.one('SELECT COUNT(*) n FROM document_contacts')['n']==1
        assert db.one('SELECT source_id FROM document_contacts')['source_id']==str(first)


def test_contact_failure_rolls_back_entire_loan(native,client,monkeypatch):
    _,data=create(client)
    def fail(*args): raise BusinessError('QA contact unavailable')
    monkeypatch.setattr(DC,'save',fail)
    data['request_key']=uuid.uuid4().hex
    response=client.post('/camdo/lap-phieu',data=data,headers={'Accept':'application/json'})
    assert response.status_code!=201
    with native.app_context():
        for table in ['cd_loans','cd_loan_logs','cd_payments','document_contacts']:
            assert db.one('SELECT COUNT(*) n FROM '+table)['n']==1


def test_old_loan_phone_wins_over_current_customer(native,client):
    lid,_=create(client)
    with native.app_context():
        DC.delete(lid)
        customer=DC.apply(L.loan(lid),{'name':'QA','phone':'0900000099'})
        assert customer['phone']=='0900000001'


def test_bad_phone_blocks_save(native,client):
    _,data=create(client)
    data.update(request_key=uuid.uuid4().hex,document_phone='0900000001/0900000002')
    response=client.post('/camdo/lap-phieu',data=data,headers={'Accept':'application/json'})
    assert response.status_code!=201
    with native.app_context(): assert db.one('SELECT COUNT(*) n FROM cd_loans')['n']==1
