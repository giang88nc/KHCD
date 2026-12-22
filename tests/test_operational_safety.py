"""Shared counter workflows. All fixtures use the private test schema."""
from datetime import timedelta
import pytest
from khcd import db, live_loans as loans, sms, overview
from khcd.domain import today, now
from test_native_loans import native, create, opdata, cancel
from test_sms import so_zns, lui_ngay, len_lich, da_gui
from liquidation_fixture import eligible, confirm

BASE = '/camdo/bien-nhan/thanh-ly'
CSRF = dict(csrf_token='token')


def scan(client, lid):
    with client.application.app_context():
        sku = loans.loan(lid)['sku']
    return client.post(BASE+'/scan', data=dict(CSRF, sku=sku))


def test_scan_refuses_without_final_notice_and_when_locked(native, client):
    lid, _ = create(client)
    assert scan(client, lid).status_code == 400
    eligible(native, lid, days=7)
    assert scan(client, lid).status_code == 400
    eligible(native, lid)
    with native.app_context():
        db.execute('UPDATE cd_loans SET receipt_lost=1 WHERE id=%s', (lid,))
    assert scan(client, lid).status_code == 400
    assert client.get(BASE+'/nhac').json['counts']['eligible'] == 0


def test_counter_cannot_approve_or_clear_other_counter_addition(native, client):
    a, b = (create(client)[0] for _ in range(2))
    eligible(native, a, b)
    assert scan(client, a).status_code == 200
    seen = confirm(client)
    assert scan(client, b).status_code == 200
    for action in ('approve','clear'):
        assert client.post(BASE+'/'+action, data=seen).status_code == 400
        assert client.post(BASE+'/'+action, data=CSRF).status_code == 400
    assert client.get(BASE).json['pending_count'] == 2
    assert client.post(BASE+'/approve',data=confirm(client)).status_code == 200
    with native.app_context():
        assert not loans.cancellation(loans.loan(a))['allowed']
    assert cancel(client,a).status_code == 409


@pytest.mark.parametrize('change', ['renew', 'lost', 'sender', 'version','balance'])
def test_changed_after_scan_keeps_whole_batch_open(native, client, change):
    a, b = (create(client)[0] for _ in range(2))
    eligible(native,a,b)
    for lid in (a,b):
        assert scan(client,lid).status_code == 200
    seen = confirm(client)
    if change in ('renew','lost'):
        op = 4 if change=='renew' else 7
        assert client.post(f'/camdo/bien-nhan/{b}/chot-phien',data=opdata(client,b,op)).status_code == 200
    else:
        with native.app_context():
            if change == 'balance':
                db.execute("UPDATE cd_loan_logs SET principal_after=0 WHERE loan_id=%s",(b,))
            elif change == 'sender':
                db.execute("UPDATE zalo_messages SET status='failed_permanent' WHERE source_ref=%s", (str(b),))
            else:
                db.execute('UPDATE cd_loans SET version=version+1 WHERE id=%s',(b,))
    for data in (seen,confirm(client)):
        assert client.post(BASE+'/approve',data=data).status_code == 400
    with native.app_context():
        assert db.one("SELECT COUNT(*) n FROM cd_loans WHERE loan_state='ACTIVE'")['n'] == 2
        assert db.one('SELECT COUNT(*) n FROM cd_liquidation_batches')['n'] == 0
        assert db.one('SELECT COUNT(*) n FROM cd_loan_logs WHERE operation_id=6')['n'] == 0


@pytest.mark.parametrize('sent_state',['sent','delivered','seen','failed_permanent','sending'])
def test_renew_preserves_actual_sender_outcome(so_zns,client,sent_state):
    lid,_=create(client)
    lui_ngay(so_zns,lid,20)
    len_lich(client,lid)
    with so_zns.app_context():
        db.execute("UPDATE zalo_messages SET status=%s,sent_at=NOW() WHERE source_type='khcd_pawn'",(sent_state,))
    assert client.post(f'/camdo/bien-nhan/{lid}/chot-phien',data=opdata(client,lid,4)).status_code==200
    with so_zns.app_context():
        assert db.one("SELECT status FROM cd_sms_log")['status']==sent_state
        db.execute("UPDATE cd_sms_log SET status='cancelled'")
        sms.dong_bo()
        assert db.one("SELECT status FROM cd_sms_log")['status']==sent_state
        assert db.one("SELECT status FROM zalo_messages WHERE source_type='auto_rule'")['status']=='queued'


def test_repair_only_touches_confirmed_cancel_mismatches(so_zns,client):
    lid,_=create(client)
    lui_ngay(so_zns,lid,20)
    len_lich(client,lid)
    with so_zns.app_context():
        db.execute("UPDATE cd_sms_log SET status='cancelled'")
        assert sms.reconcile_statuses(cancelled_only=True)==0
        db.execute("UPDATE zalo_messages SET status='sent',sent_at=NOW() WHERE source_type='khcd_pawn'")
        before=db.all("SELECT * FROM zalo_messages ORDER BY id")
        assert sms.reconcile_statuses(cancelled_only=True)==1
        assert sms.reconcile_statuses(cancelled_only=True)==0
        assert db.all("SELECT * FROM zalo_messages ORDER BY id")==before
        assert db.one("SELECT status FROM cd_sms_log")['status']=='sent'


def test_roll_back_sender_if_loan_log_fails(so_zns,client,monkeypatch):
    lid,_=create(client)
    lui_ngay(so_zns,lid,20)
    original=db.execute
    from khcd.domain import BusinessError
    def write(sql,*args):
        if sql.startswith('INSERT INTO cd_sms_log '):raise BusinessError('Simulated failure')
        return original(sql,*args)
    monkeypatch.setattr(db,'execute',write)
    len_lich(client,lid)
    with so_zns.app_context():
        assert not db.one("SELECT id FROM zalo_messages WHERE source_type='khcd_pawn'")
        assert not db.one("SELECT id FROM cd_sms_log")
