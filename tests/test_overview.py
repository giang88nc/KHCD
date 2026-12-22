from liquidation_fixture import eligible, confirm
"""Overview metrics only use test databases; no customer or SMS writes to production."""
from datetime import timedelta
from decimal import Decimal
import pytest
from test_native_loans import native, create
from khcd import db,overview,live_loans as L
from khcd.domain import today,now


def test_dashboard_uses_appointment_and_rounding_and_all_store_link(native,client):
    lid,_=create(client)
    with native.app_context():
        db.execute('UPDATE cd_loans SET interest_from=%s WHERE id=%s',(today()-timedelta(days=5),lid))
        db.execute('UPDATE cd_loan_logs SET due_at=%s WHERE loan_id=%s',(today()-timedelta(days=20),lid))
        data=overview.dashboard_stats(today(),today())
        assert data['active']==1 and data['principal']==10000000
        assert data['interest']==50000
        assert data['actions']['overdue']==1 and data['bands'][2]['n']==1
        assert sum(b['n'] for b in data['bands'])==data['active']
        assert sum(b['principal'] for b in data['bands'])==data['principal']
        assert sum(t['interest'] for t in data['safes'])==data['interest']
        assert data['market']==12000000 and data['original']==12000000
        assert data['flow']['paid']==10000000 and data['flow']['net']==-10000000
        assert data['actions']['eligible']==0
        db.execute('UPDATE cd_loan_logs SET happened_at=%s WHERE loan_id=%s',(now()-timedelta(days=400),lid))
    response=client.get('/camdo/bien-nhan?scope=all&state=ACTIVE')
    assert response.status_code==200 and 'Toàn bộ sổ' in response.text
    assert client.get('/camdo').status_code==200
    html=client.get('/camdo?period=month').text
    assert 'VỐN ĐANG CẦM' in html and 'Lãi nghiệp vụ' in html and 'Dòng tiền & giao dịch' in html
    assert 'dashboard.css' in html


def test_dashboard_liquidation_book_interest_not_income(native,client):
    lid,_=create(client)
    with native.app_context():sku=L.loan(lid)['sku']
    eligible(native,lid)
    base='/camdo/bien-nhan/thanh-ly'
    assert client.post(base+'/scan',data=dict(csrf_token='token',sku=sku)).status_code==200
    assert client.post(base+'/approve',data=confirm(client)).status_code==200
    item=client.get(base).json['rows'][0]['current_item_id']
    with native.app_context():
        data=overview.dashboard_stats(today(),today())
        assert data['active']==0 and data['flow']['interest']==0 and data['monthly']['interest']==0
        assert data['flow']['received']==0 and data['pending']['n']==1
        assert data['flow']['liquidation']==0
    assert client.post(base+'/items/%s/amount'%item,data=dict(csrf_token='token',amount='11000000')).status_code==200
    with native.app_context():
        data=overview.dashboard_stats(today(),today())
        assert data['pending']['n']==0 and data['flow']['liquidation']==11000000
        assert data['flow']['interest']==0 and data['flow']['received']==11000000


def test_dashboard_missing_market_and_future_settled_date(native,client,monkeypatch):
    from khcd import gold_prices
    from khcd.domain import BusinessError
    lid,_=create(client)
    def failed_prices():raise BusinessError('Prix unavailable')
    monkeypatch.setattr(gold_prices,'options',failed_prices)
    with native.app_context():
        db.execute('UPDATE cd_loans SET interest_from=%s WHERE id=%s',(today()+timedelta(days=2),lid))
        data=overview.dashboard_stats(today(),today())
        assert data['interest']==0 and data['unpriced']==1 and data['priced']==0
        assert data['original']==12000000 and data['ltv'] is None and data['price_error']
    response=client.get('/camdo')
    assert response.status_code==200 and 'Chưa đọc được giá vàng hiện tại' in response.text


def test_day_seven_uses_last_log_and_estimates_match_redemption(native,client):
    lid,_=create(client)
    with native.app_context():
        db.execute("UPDATE cd_loans SET interest_from=%s,monthly_rate=2.5 WHERE id=%s",(today()-timedelta(days=5),lid))
        db.execute("UPDATE cd_loan_logs SET due_at=%s WHERE loan_id=%s",(today()+timedelta(days=7),lid))
        d=overview.dashboard_stats(today(),today())
        report=overview.stats(today(),today())
        redeem=L.estimate(L.loan(lid),5,{})
        assert d['interest']==report['lai_hien_tai']==redeem['interest']==42000
        assert d['actions']['due']==report['a']['sap_han']==1
        assert d['actions']['overdue']==report['a']['qua_han']==0
        sku=L.loan(lid)['sku']
    assert sku in client.get('/camdo/bien-nhan?scope=all&state=DUE7').text
    assert sku not in client.get('/camdo/bien-nhan?scope=all&state=LOCKED').text
