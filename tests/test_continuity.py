"""Local service monitoring, real Flask endpoints, authenticated test DB, no KK traffic."""
from datetime import timedelta
import uuid
import pytest
from khcd import customer_master as master, db, live_loans as loans, continuity as cache
from khcd.domain import today,now
from test_native_loans import native,create,opdata

@pytest.fixture
def outage(native,client,monkeypatch):
    lid,form=create(client)
    with native.app_context():
        db.execute("DELETE FROM cd_kk_cache")
        cache.store_roster([dict(EmpID='E1',EmpName='Nhân viên QA')])
        cache.store_customers([dict(CustID='CU_QA',CustName='Khách QA',Phone='0900000001',Active=1)])
    def failed(*args,**kwargs):
        raise master.Unavailable('KK unavailable')
    monkeypatch.setattr(master,'call',failed)
    monkeypatch.setattr(master,'get',failed)
    return lid,form

@pytest.mark.parametrize('op',[2,3,4,5,6,7])
def test_offline_transactions_reuse_loan_not_remote_client(outage,client,native,op):
    lid,_=outage
    assert client.get('/camdo/lap-phieu').status_code==200
    data=opdata(client,lid,op)
    url=f'/camdo/bien-nhan/{lid}/chot-phien'
    if op in (2,5,6):
        assert client.post(url,data=data).status_code==409
        data['offline_verified']='yes'
    assert client.post(url,data=data).status_code==200
    data.pop('lost_photo',None)
    assert client.post(url,data=data).status_code==200
    with native.app_context():
        latest=loans.latest(lid)
        assert loans.unpack(latest['terms_json'])['kk_fallback']['source']=='mysql'
        assert latest['employee_id']=='E1'
        assert loans.check(lid)['errors']==0
        assert db.one('SELECT COUNT(*) n FROM cd_loan_logs')['n']==2


def test_no_kk_lookups_cannot_create_or_change_customer(outage,client,native):
    lid,form=outage
    assert client.post('/camdo/lap-phieu',data=dict(form,request_key=uuid.uuid4().hex),headers={'Accept':'application/json'}).status_code==400
    html=client.get('/camdo/khach-hang').text
    assert 'Khách QA' in html and 'data-customer-popup' not in html
    assert client.get('/camdo/lap-phieu/khach-hang?q=QA').status_code==503
    with native.app_context():
        assert db.one('SELECT COUNT(*) n FROM cd_loans')['n']==1
        db.execute("UPDATE cd_kk_cache SET synced_at=NOW()-INTERVAL 25 HOUR")
    response=client.post(f'/camdo/bien-nhan/{lid}/tinh-phien',data=dict(operation=4,employee_id='E1',csrf_token='token'))
    assert response.status_code==409
    assert client.get('/camdo/lap-phieu').status_code==200


def test_roster_replacement_and_permission_fail_closed(outage,client,native,monkeypatch):
    lid,_=outage
    data=dict(operation=4,employee_id='E1',csrf_token='token')
    with native.app_context():
        cache.store_roster([dict(EmpID='E2',EmpName='Nhân viên 2')])
    assert client.post(f'/camdo/bien-nhan/{lid}/tinh-phien',data=data).status_code==409
    data['employee_id']='E2'
    assert client.post(f'/camdo/bien-nhan/{lid}/tinh-phien',data=data).status_code==200
    def forbidden(*a,**kw):raise master.Denied('Không được phép')
    monkeypatch.setattr(master,'call',forbidden)
    assert client.post(f'/camdo/bien-nhan/{lid}/tinh-phien',data=data).status_code==409


def test_no_identity_no_release(outage,client,native):
    lid,_=outage
    with native.app_context():
        db.execute("UPDATE cd_loans SET cust_id='',customer_snapshot='{}' WHERE id=%s",(lid,))
    data=dict(operation=5,employee_id='E1',csrf_token='token',offline_verified='yes')
    assert client.post(f'/camdo/bien-nhan/{lid}/tinh-phien',data=data).status_code==409


def test_health_reads_kk_and_local_sources(native,client,monkeypatch):
    monkeypatch.setattr(cache,'probe',lambda **k:dict(bridge=True,employees=False,customers=False))
    result=client.get('/health').json
    assert result['status']=='degraded' and result['customer_service']=='ok'
    assert result['mysql']=='ok' and result['auth_source']=='ok'
    assert not result['kk']['employees']
    assert native.test_client().get('/camdo/ket-noi').status_code==302


def test_prepaid_interest_not_collected_twice(native,client):
    lid,_=create(client)
    day=today()+timedelta(days=4)
    url=f'/camdo/bien-nhan/{lid}/chot-phien'
    renewal=opdata(client,lid,4,transaction_date=str(day))
    assert client.post(url,data=renewal).status_code==200
    lost=opdata(client,lid,7)
    assert int(lost['confirmed_total'])==0
    assert client.post(url,data=lost).status_code==200
    with native.app_context():
        p=loans.loan(lid)
        assert loans.lost_locked(p) and p['interest_from'].date()==day
        assert loans.latest(lid)['interest']==0
        assert loans.check(lid)['errors']==0
    from test_native_loans import cancel
    assert cancel(client,lid).status_code==200
    redeem=opdata(client,lid,5)
    assert int(redeem['confirmed_total'])==10000000
    assert client.post(url,data=redeem).status_code==200


@pytest.mark.parametrize('staff,expected',[(['E1'],'ok'),(['E2'],'check')])
def test_reconnect_matches_log_only_and_keeps_one_payment(outage,client,native,monkeypatch,staff,expected):
    lid,_=outage
    data=opdata(client,lid,4)
    assert client.post(f'/camdo/bien-nhan/{lid}/chot-phien',data=data).status_code==200
    assert 'Chờ đối soát' in client.get('/camdo/doi-soat-kk').text
    with native.app_context():
        from khcd import sms
        sms.ensure_schema()
        assert native.config['ZNS_DB'].startswith('khj_cd_test_')
        db.execute('CREATE TABLE IF NOT EXISTS zalo_messages LIKE khj_bl.zalo_messages')
        before=db.all("SELECT * FROM cd_payments")
        log=loans.latest(lid)
        monkeypatch.setattr(master,'call',lambda action,ids,for_offline:{'committed':for_offline,'rows':[dict(CustID=cid,Active=1) for cid in ids]})
        for _ in range(2):
            cache.review_pending([dict(EmpID=e) for e in staff])
        row=cache.reviews()[0]
        assert row['id']==log['id'] and row['state']==expected
        assert loans.latest(lid)==log and db.all("SELECT * FROM cd_payments")==before
        assert not cache.reviews(pending=True)


def test_photo_links_skip_unset_paths(native):
    with native.test_request_context('/camdo'):
        assert list(master.photo_links({'ImagePathMatTruoc':'abc.jpg','ImagePathMatSau':None},'QA'))==['anh_truoc']
        assert len(master.photo_links({},'QA'))==2


def test_lost_kk_between_quote_and_commit(native,client,monkeypatch):
    lid,_=create(client)
    data=opdata(client,lid,5)
    url=f'/camdo/bien-nhan/{lid}/chot-phien'
    with native.app_context():
        cache.store_roster([dict(EmpID='E1',EmpName='Nhân viên QA')])
    def unavailable(action,**params):raise master.Unavailable('KK offline')
    monkeypatch.setattr(master,'call',unavailable)
    denied=client.post(url,data=data)
    assert denied.status_code==409 and denied.json['requote']
    with native.app_context():
        assert loans.loan(lid)['loan_state']=='ACTIVE' and not cache.reviews()
    data['offline_verified']='yes'
    assert client.post(url,data=data).status_code==200
    from test_native_loans import cancel
    assert cancel(client,lid).status_code==200
    with native.app_context():
        assert loans.loan(lid)['loan_state']=='ACTIVE' and not cache.reviews()


def kk_person(**overrides):
    data=dict(CustID='CU_QA',CustName='Họ tên KK',Phone='0900000002',
              GhiChu2='0900000001',Active=1,CMND='001234567890')
    return {**data,**overrides}


@pytest.fixture
def missing_document(outage,native):
    lid,_=outage
    with native.app_context():
        db.execute("""UPDATE cd_loans SET customer_snapshot=JSON_SET(customer_snapshot,
                   '$.cccd','', '$.CMND','') WHERE id=%s""",(lid,))
        before=loans.loan(lid)
        cache.store_customers([kk_person()],requested=['CU_QA'])
        assert before==loans.loan(lid)
        return before


def verified_form(client,lid,op):
    data=opdata(client,lid,op)
    result=client.post(f'/camdo/bien-nhan/{lid}/tinh-phien',data=data).json
    assert result['verify_identity']
    check=result['identity_check']
    assert check['number']=='001234567890' and check['name']=='Họ tên KK'
    assert check['original_name']=='Khách QA' and '001234567890' not in check['revision']
    data.update(identity_ref=check['revision'],offline_verified='yes')
    return data


@pytest.mark.parametrize('op',[2,5,6])
def test_supplement_allows_checked_release_no_snapshot_edit(missing_document,client,native,op):
    p=missing_document
    lid=p['id']
    lookup=client.get('/camdo/lap-phieu/tra-phieu',query_string={'q':p['sku']})
    assert lookup.json['customer']['cccd']=='001234567890'
    assert lookup.json['customer']['phone']==p['phone']
    assert 'Họ tên KK' in lookup.json['customer_error']
    directory=client.get('/camdo/khach-hang',query_string={'q':'1234567890'})
    assert '001234567890' in directory.text and 'data-customer-popup' not in directory.text
    assert '001234567890' in client.get(f'/camdo/bien-nhan/{lid}/xem').text
    data=verified_form(client,lid,op)
    url=f'/camdo/bien-nhan/{lid}/chot-phien'
    assert client.post(url,data=dict(data,offline_verified='')).status_code==409
    assert client.post(url,data=dict(data,identity_ref='wrong')).status_code==409
    for _ in range(2):
        assert client.post(url,data=data).status_code==200
    with native.app_context():
        assert loans.loan(lid)['customer_snapshot']==p['customer_snapshot']
        assert db.one('SELECT COUNT(*) n FROM cd_loan_logs')['n']==2
        last=loans.latest(lid)
        assert '001234567890' not in last['terms_json']
        assert loans.unpack(last['terms_json'])['kk_fallback']['identity_ref']==data['identity_ref']
        assert loans.check(lid)['errors']==0


@pytest.mark.parametrize('replacement',[
    [],[kk_person(Active=0)],[kk_person(CMND='')],[kk_person(CMND='01234*******')],
    [kk_person(CMND='000000000000')],[kk_person(CMND='1234')],[kk_person(CustID='CU_OTHER')],
    [kk_person(),kk_person()],[kk_person(GhiChu2='')],[kk_person(CustName='')],
])
def test_verified_supplement_revoked_on_invalid_refresh(missing_document,native,client,replacement):
    lid=missing_document['id']
    with native.app_context():
        cache.store_customers(replacement,requested=['CU_QA'])
        info=loans.unpack(db.one("SELECT payload FROM cd_kk_cache WHERE category='customer'")['payload'])
        assert 'identity' not in info
    data=dict(operation=5,employee_id='E1',csrf_token='token',offline_verified='yes')
    assert client.post(f'/camdo/bien-nhan/{lid}/tinh-phien',data=data).status_code==409
    assert not client.post(f'/camdo/bien-nhan/{lid}/tinh-phien',data=dict(data,operation=4)).json['verify_identity']


def test_supplement_never_overrides_or_reassigns(missing_document,client,native):
    from flask import g
    p=missing_document
    with native.test_request_context('/camdo'):
        g.auth_user=dict(is_superuser=True,is_active=True)
        customer=loans.unpack(p['customer_snapshot'])
        assert cache.supplement(p,customer)['cccd']=='001234567890'
        for changed in [dict(p,id=p['id']+1),dict(p,cust_id='OTHER'),dict(p,phone='0900000009'),
                        dict(p,loan_state='REDEEMED'),dict(p,receipt_lost=1)]:
            assert cache.supplement(changed,customer) is customer
        for c in [dict(customer,cccd='0123****'),dict(customer,CMND='123456789'),
                  dict(customer,CustID='OTHER'),dict(customer,name='Khác')]:
            assert cache.supplement(p,c) is c
        g.auth_user['is_active']=False
        assert cache.supplement(p,customer) is customer
        g.auth_user['is_active']=True
        db.execute("UPDATE cd_kk_cache SET synced_at=NOW()-INTERVAL 24 HOUR WHERE category='customer'")
        assert cache.supplement(p,customer) is customer
        cache.store_customers([kk_person(CMND=' 012345678 ')],requested=['CU_QA'])
        assert cache.supplement(p,customer)['cccd']=='012345678'
        cache.store_customers([kk_person()],now()-timedelta(minutes=1),requested=['CU_QA'])
        assert cache.supplement(p,customer)['cccd']=='012345678'


def test_supplement_changes_before_commit(missing_document,client,native):
    lid=missing_document['id']
    data=verified_form(client,lid,5)
    with native.app_context():
        cache.store_customers([kk_person(CMND='009999988888')],requested=['CU_QA'])
    response=client.post(f'/camdo/bien-nhan/{lid}/chot-phien',data=data)
    assert response.status_code==409 and response.json['requote']
    with native.app_context():
        assert db.one('SELECT COUNT(*) n FROM cd_loan_logs')['n']==1
        assert loans.loan(lid)==missing_document


def test_review_supplement_on_reconnect(missing_document,client,native,monkeypatch):
    lid=missing_document['id']
    data=verified_form(client,lid,2)
    assert client.post(f'/camdo/bien-nhan/{lid}/chot-phien',data=data).status_code==200
    with native.app_context():
        from khcd import sms
        sms.ensure_schema()
        assert native.config['ZNS_DB'].startswith('khj_cd_test_')
        db.execute('CREATE TABLE IF NOT EXISTS zalo_messages LIKE khj_bl.zalo_messages')
        monkeypatch.setattr(master,'call',lambda *a,**kw:dict(committed=True,rows=[kk_person(CMND='009999988888')]))
        before=db.all('SELECT * FROM cd_payments')
        cache.review_pending([dict(EmpID='E1')])
        assert cache.reviews()[0]['state']=='check'
        assert db.all('SELECT * FROM cd_payments')==before


def test_uncommitted_response_cannot_supply_offline_profile(missing_document,native,monkeypatch):
    from khcd.domain import BusinessError
    with native.app_context():
        monkeypatch.setattr(master,'call',lambda *a,**kw:dict(rows=[kk_person()]))
        with pytest.raises(BusinessError):
            cache._committed_customers(['CU_QA'])


def test_legacy_release_and_undo_preserve_conversion(native,client,monkeypatch):
    from test_loan_conversion import receipt
    from test_native_loans import cancel
    from flask import session
    from khcd import loan_conversion as conversion
    pid=receipt.__wrapped__(native,monkeypatch)
    with native.test_request_context():
        session.update(user='khj_admin',user_id=1)
        review=conversion.inspect(pid)
        lid=conversion.convert(pid,review['review_hash'])
        baseline=conversion.target(pid)
        cache.store_roster([dict(EmpID='E1',EmpName='Nhân viên QA')])
        cache.store_customers([kk_person(CustID='CU_TEST')],requested=['CU_TEST'])
        assert conversion.target(pid)==baseline

    def fail(*a,**kw):
        raise master.Unavailable('KK offline')
    monkeypatch.setattr(master,'get',fail)
    monkeypatch.setattr(master,'call',fail)
    data=opdata(client,lid,5)
    check=client.post(f'/camdo/bien-nhan/{lid}/tinh-phien',data=data).json['identity_check']
    assert check['number']=='001234567890'
    data.update(offline_verified='yes',identity_ref=check['revision'])
    assert client.post(f'/camdo/bien-nhan/{lid}/chot-phien',data=data).status_code==200
    assert cancel(client,lid).status_code==200
    with native.app_context():
        current=conversion.target(pid)
        assert conversion.plan_hash(current[1])==baseline[0]['target_hash']
        assert current[0]['customer_snapshot']==baseline[0]['customer_snapshot']
        assert loans.check(lid)['errors']==0


def test_missing_document_refuses_mismatched_contact(missing_document,client,native):
    with native.app_context():
        db.execute("UPDATE document_contacts SET cust_id='OTHER' WHERE source_type='KHCD_LOAN'")
        cache.store_customers([kk_person()],requested=['CU_QA'])
        info=loans.unpack(db.one("SELECT payload FROM cd_kk_cache WHERE category='customer'")['payload'])
        assert 'identity' not in info
    data=dict(operation=5,employee_id='E1',csrf_token='token',offline_verified='yes')
    assert client.post(f"/camdo/bien-nhan/{missing_document['id']}/tinh-phien",data=data).status_code==409


def test_supplement_reconnect_before_commit(missing_document,client,native,monkeypatch):
    lid=missing_document['id']
    data=verified_form(client,lid,5)
    monkeypatch.setattr(master,'call',lambda *a,**kw:dict(rows=[dict(EmpID='E1',EmpName='Nhân viên QA')]))
    r=client.post(f'/camdo/bien-nhan/{lid}/chot-phien',data=data)
    assert r.status_code==409 and r.json['requote']
    with native.app_context():
        assert loans.loan(lid)==missing_document
