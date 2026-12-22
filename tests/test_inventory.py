from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from io import BytesIO
from threading import Barrier, Event
from uuid import uuid4
from xml.etree import ElementTree
from zipfile import ZipFile

from khcd import auth, db, inventory, sms
from khcd.domain import now, today


BASE = '/camdo/bien-nhan/kiem-ke'


def seed(app, sku, *, safe='1', state='ACTIVE', gold='99', weight=2, lost=0):
    with app.app_context():
        lid = db.execute('''INSERT INTO cd_loans (sku,phone,cust_id,loan_state,last_operation_id,receipt_lost,
            opened_at,interest_from,due_at,original_principal,principal_balance,monthly_rate,safe,customer_snapshot,
            terms_json,documents_json,legacy_json,source_hash,target_hash,migration_state,converted_at,converted_by,converted_username)
            VALUES (%s,'','QA',%s,1,%s,%s,%s,%s,100,100,3,%s,'{}','{}','{}','{}','','','LIVE',%s,1,'qa')''',
            (sku, state, lost, now(), now(), today() - timedelta(days=1), safe, now()))
        db.execute('''INSERT INTO cd_loan_items (loan_id,line_no,gold_code,description,unit,gross_weight,stone_weight,net_weight)
            VALUES (%s,1,%s,'Tài sản QA','chỉ',%s,0,%s)''', (lid, gold, weight, weight))
        return lid


def start(client, scope='1', key=None):
    res = client.post(BASE, data=dict(scope=scope, request_key=key or str(uuid4()), csrf_token='token'))
    assert res.status_code == 200, res.get_data(as_text=True)
    return res.json


def change(client, data, action, **fields):
    info = data['session']
    return client.post(f'{BASE}/{info["id"]}/{action}', data=dict(csrf_token='token', revision=info['revision'], **fields))


def test_inventory_reports_and_resumes(app, client):
    app.config['CD_LIVE'] = '1'
    ring = seed(app, 'QA-NHAN', lost=1)
    seed(app, 'QA-XE', gold='KHAC', weight=0)
    seed(app, 'QA-THIEU-TL', weight=0)
    seed(app, 'QA-TU-KHAC', safe='2')
    seed(app, 'QA-CHUOC', state='REDEEMED')
    key = str(uuid4())
    data = start(client, key=key)
    assert len(data['bags']) == 3
    assert start(client, key=key)['session']['id'] == data['session']['id']
    sid = data['session']['id']
    assert 'KIỂM KÊ CẦM ĐỒ' in client.get('/camdo/bien-nhan').text
    assert client.get(BASE, headers={'Sec-CH-UA-Mobile': '?1'}).status_code == 403

    assert change(client, data, 'scan', method='scanner', code='QA-LA').status_code == 400
    scan = change(client, data, 'scan', method='scanner', code='QA-NHAN').json
    assert scan['bag']['status'] == 'Quá hạn'
    assert 'Báo mất biên nhận' in scan['bag']['warnings']
    duplicate = change(client, scan, 'scan', method='scanner', code=f'/camdo/bien-nhan/{ring}').json
    assert duplicate['duplicate'] and duplicate['session']['revision'] == scan['session']['revision']
    assert change(client, data, 'clear').status_code == 409
    for code, flag in [('QA-XE', 'không phải vàng'), ('QA-THIEU-TL', 'Không xác định trọng lượng'),
                       ('QA-TU-KHAC', 'khác tủ'), ('QA-CHUOC', 'không còn ở trạng thái đang cầm')]:
        scan = change(client, scan, 'scan', method='manual', code=code).json
        assert flag in ' '.join(scan['bag']['warnings'])
    assert scan['bag']['status'] == 'Đã chuộc'
    removed = change(client, scan, 'remove', source='SQL', loan_id=ring).json
    assert removed['bag']['checked_at'] is None
    assert change(client, removed, 'remove', source='SQL', loan_id=scan['bag']['id']).json['bag'] is None

    resumed = client.get(f'{BASE}/{sid}').json
    assert resumed['session']['editable'] and len(resumed['bags']) == 4
    with ZipFile(BytesIO(client.get(f'{BASE}/{sid}/excel').data)) as book:
        sheets = ElementTree.fromstring(book.read('xl/workbook.xml'))
        assert [node.attrib['name'] for node in sheets.findall('.//{*}sheet')] == ['Phiên kiểm kê', 'Đã kiểm', 'Chưa kiểm']
        assert b'QA-XE' in book.read('xl/worksheets/sheet2.xml')
        assert b'QA-NHAN' in book.read('xl/worksheets/sheet3.xml')

    cleared = change(client, resumed, 'clear').json
    assert len(cleared['bags']) == 3 and all(not b['checked_at'] for b in cleared['bags'])
    assert not change(client, cleared, 'close').json['session']['editable']
    latest = client.get(f'{BASE}/{sid}').json
    assert change(client, latest, 'scan', method='manual', code='QA-NHAN').status_code == 409


def test_inventory_draft_resume_window(app, client):
    app.config['CD_LIVE'] = '1'
    data = start(client)
    sid = data['session']['id']
    with app.app_context():
        db.execute('UPDATE cd_inventory_sessions SET started_at=%s WHERE id=%s', (now() - timedelta(days=2), sid))
    assert client.get(f'{BASE}/{sid}').json['session']['editable']
    with app.app_context():
        db.execute('UPDATE cd_inventory_sessions SET started_at=%s WHERE id=%s', (now() - timedelta(days=3), sid))
    assert not client.get(f'{BASE}/{sid}').json['session']['editable']
    assert change(client, data, 'clear').status_code == 409


def another_operator(app):
    with app.app_context():
        table = auth.source_table()
        db.execute(f'''INSERT INTO {table}
            (id,username,password,first_name,last_name,email,is_active,is_staff,is_superuser,date_joined)
            SELECT 2,'qa_quay_2',password,'QA','Quầy 2','',1,1,0,UTC_TIMESTAMP() FROM {table} WHERE id=1''')
        actor = auth.sync_user(username='qa_quay_2')
        signature = auth.session_signature(actor)
    client = app.test_client()
    with client.session_transaction() as login:
        login.update(user='qa_quay_2', user_id=2, auth_version=1,
                     auth_signature=signature, csrf='token')
    return client


def together(first, second):
    barrier = Barrier(2)

    def submit(action):
        barrier.wait(timeout=5)
        return action()

    with ThreadPoolExecutor(2) as pool:
        return list(pool.map(submit, (first, second)))


def test_two_operators_share_scans_and_deduplicate(app, client):
    app.config['CD_LIVE'] = '1'
    peer = another_operator(app)
    for code in ('QA-A', 'QA-B', 'QA-C'):
        seed(app, code)
    earliest = start(client)
    path = f'{BASE}/{earliest["session"]["id"]}'
    peer_view = peer.get(path).json

    both = together(lambda: change(client, earliest, 'scan', method='scanner', code='QA-A'),
                    lambda: change(peer, peer_view, 'scan', method='manual', code='QA-B'))
    assert [response.status_code for response in both] == [200, 200]
    synced = peer.get(path, query_string={'revision': 0}).json
    assert synced['session']['revision'] == 2
    assert {bag['sku']: bag['checked_by'] for bag in synced['bags'] if bag['checked_at']} == {
        'QA-A': 'khj_admin', 'QA-B': 'qa_quay_2'
    }
    assert 'bags' not in peer.get(path, query_string={'revision': 2}).json

    duplicates = together(lambda: change(client, synced, 'scan', method='scanner', code='QA-C'),
                          lambda: change(peer, synced, 'scan', method='scanner', code='QA-C'))
    assert [response.status_code for response in duplicates] == [200, 200]
    assert sum(bool(response.json.get('duplicate')) for response in duplicates) == 1
    assert {response.json['session']['revision'] for response in duplicates} == {3}
    latest = client.get(path).json
    assert len(latest['bags']) == 3 and all(bag['checked_at'] for bag in latest['bags'])
    assert change(client, synced, 'remove', source='SQL', loan_id=latest['bags'][0]['id']).status_code == 409


def test_shared_clear_and_close_protect_other_operators(app, client):
    app.config['CD_LIVE'] = '1'
    peer = another_operator(app)
    seed(app, 'QA-A')
    initial = start(client)
    path = f'{BASE}/{initial["session"]["id"]}'
    seen = change(peer, initial, 'scan', method='scanner', code='QA-A').json
    assert change(client, initial, 'clear').status_code == 409
    reset = change(client, seen, 'clear').json
    assert reset['session']['clear_revision'] == reset['session']['revision'] == 2
    assert change(peer, seen, 'scan', method='scanner', code='QA-A').status_code == 409
    assert not peer.get(path).json['bags'][0]['checked_at']

    close, scan = together(lambda: change(client, reset, 'close'),
                           lambda: change(peer, reset, 'scan', method='scanner', code='QA-A'))
    assert sorted([close.status_code, scan.status_code]) == [200, 409]
    after_race = client.get(path).json
    if scan.status_code == 200:
        assert after_race['bags'][0]['checked_by'] == 'qa_quay_2'
        assert change(client, after_race, 'close').status_code == 200
    else:
        assert not after_race['bags'][0]['checked_at']
    finished = peer.get(path, query_string={'revision': 2}).json
    assert finished['session']['closed_by'] == 'khj_admin'
    assert change(peer, finished, 'scan', method='scanner', code='QA-A').status_code == 409


def test_open_list_receives_committed_scan(app, client, monkeypatch):
    app.config['CD_LIVE'] = '1'
    peer = another_operator(app)
    seed(app, 'QA-A')
    initial = start(client)
    path = f'{BASE}/{initial["session"]["id"]}'
    entered = Event()
    wait = inventory._wait_for_change

    def observe_wait(version):
        entered.set()
        return wait(version)

    monkeypatch.setattr(inventory, '_wait_for_change', observe_wait)
    with ThreadPoolExecutor(1) as pool:
        pending = pool.submit(peer.get, path, query_string={'revision': 0, 'wait': 1})
        assert entered.wait(timeout=5)
        assert not pending.done()
        assert change(client, initial, 'scan', method='scanner', code='QA-A').status_code == 200
        payload = pending.result(timeout=4).json
    assert payload['session']['revision'] == 1
    assert payload['bags'][0]['checked_by'] == 'khj_admin'


def test_open_list_falls_back_when_watch_slots_are_full(app, client, monkeypatch):
    app.config['CD_LIVE'] = '1'
    initial = start(client)
    path = f'{BASE}/{initial["session"]["id"]}'
    slots = inventory._watch_slots
    monkeypatch.setattr(inventory, '_watch_seconds', 0.05)
    for _ in range(3):
        assert slots.acquire(blocking=False)
    try:
        response = client.get(path, query_string={'revision': 0, 'wait': 1})
        assert response.status_code == 200
        assert response.json['retry_ms'] == 500
        assert 'bags' not in response.json
    finally:
        for _ in range(3):
            slots.release()


def test_inventory_uses_current_reminder_rules_and_effective_due_date(app, client):
    app.config['CD_LIVE'] = '1'
    eligible = seed(app, 'QA-DA-DU-HAN')
    waiting = seed(app, 'QA-CHUA-TOI-HAN-CHOT')
    previous = seed(app, 'QA-TIN-CU')
    pending = seed(app, 'QA-CON-TIN-CHO')
    stamp = now()
    with app.app_context():
        sms.ensure_schema()
        db.execute("UPDATE cd_sms_settings SET v='80' WHERE k='han_chot'")
        db.execute('UPDATE cd_sms_rules SET active=0 WHERE level_no=4')
        cycle_id = db.execute('''INSERT INTO cd_loan_logs (loan_id,operation_id,happened_at,interest_from,due_at,
            principal_before,principal_change,principal_after,interest,extra_amount,discount_amount,terms_json,legacy_json)
            VALUES (%s,1,%s,%s,%s,0,100,100,0,0,0,'{}','{}')''',
            (eligible, stamp, stamp, today() - timedelta(days=85)))
        for lid, sku, age, cycle, status in [(eligible, 'QA-DA-DU-HAN', 2, cycle_id, 'delivered'),
                (waiting, 'QA-CHUA-TOI-HAN-CHOT', 12, 0, 'delivered'),
                (previous, 'QA-TIN-CU', 19, 999, 'delivered'), (pending, 'QA-CON-TIN-CHO', 0, 0, 'queued')]:
            due_days = 10 if lid == eligible else (79 if lid == waiting else 85)
            db.execute('UPDATE cd_loans SET due_at=%s WHERE id=%s', (today() - timedelta(days=due_days), lid))
            db.execute("""INSERT INTO cd_sms_log (loan_id,sku,cycle_log_id,level,vars_json,tracking_id,dedupe_key,
                scheduled_at,status,sent_at,created_at,updated_at)
                VALUES (%s,%s,%s,'nhac3','{}',%s,%s,%s,%s,%s,%s,%s)""",
                (lid, sku, cycle, sku, str(uuid4()), stamp, status,
                 stamp - timedelta(days=age) if status == 'delivered' else None, stamp, stamp))
    data = start(client)
    sid = data['session']['id']
    for sku, overdue, days in [('QA-DA-DU-HAN', 85, 5), ('QA-CHUA-TOI-HAN-CHOT', 79, None),
                               ('QA-TIN-CU', 85, None), ('QA-CON-TIN-CHO', 85, None)]:
        response = change(client, data, 'scan', method='scanner', code=sku)
        assert response.status_code == 200, response.text
        data = response.json
        assert data['bag']['check_key']
        assert data['bag']['overdue_days'] == overdue
        assert data['bag']['liquidation_days'] == days

    with app.app_context():
        db.execute("""UPDATE cd_inventory_bags SET observation=JSON_SET(observation, '$.overdue_days', 10, '$.liquidation_days', 99)
            WHERE session_id=%s AND loan_id=%s""", (sid, eligible))
    active = client.get(f'{BASE}/{sid}').json
    old = next(bag for bag in active['bags'] if bag['id'] == eligible)
    assert (old['overdue_days'], old['liquidation_days'], old['liquidation_cutoff']) == (85, 5, 80)
    summary = next(row for row in client.get(BASE).json['sessions'] if row['id'] == sid)
    assert summary['counts'] == dict(checked=4, missing=0, total=4, liquidation=1)
    duplicate = change(client, active, 'scan', method='scanner', code='QA-DA-DU-HAN').json
    assert duplicate['duplicate'] and duplicate['bag']['check_key'] == old['check_key']
    with app.app_context():
        db.execute("UPDATE cd_sms_settings SET v='90' WHERE k='han_chot'")
    reopened = client.get(f'{BASE}/{sid}').json
    assert next(bag for bag in reopened['bags'] if bag['id'] == eligible)['liquidation_days'] is None
    changed = change(client, reopened, 'remove', source='SQL', loan_id=eligible).json
    repeated = change(client, changed, 'scan', method='scanner', code='QA-DA-DU-HAN').json
    assert repeated['bag']['check_key'] != old['check_key']


def test_history_calendar_window_and_latest_fallback(app, client, monkeypatch):
    app.config['CD_LIVE'] = '1'
    dates = (date(2035, 2, 27), date(2035, 2, 28), date(2035, 5, 31))
    ids = [start(client)['session']['id'] for _ in dates]
    with app.app_context():
        for sid, opened in zip(ids, dates):
            db.execute('UPDATE cd_inventory_sessions SET started_at=%s WHERE id=%s', (opened, sid))
    monkeypatch.setattr(inventory, 'today', lambda: date(2035, 5, 31))
    result = client.get(BASE).json
    assert [row['id'] for row in result['sessions']] == [ids[2], ids[1]]
    assert not result['more']
    assert not client.get(BASE, query_string={'before': ids[1]}).json['sessions']
    monkeypatch.setattr(inventory, 'today', lambda: date(2036, 1, 1))
    fallback = client.get(BASE).json
    assert [row['id'] for row in fallback['sessions']] == [ids[2]]
    assert not fallback['more']


def test_delete_draft_updates_other_pc_and_keeps_loans(app, client, monkeypatch):
    app.config['CD_LIVE'] = '1'
    peer = another_operator(app)
    seed(app, 'QA-TRONG-TU')
    seed(app, 'QA-CHUA-KIEM')
    seed(app, 'QA-KHAC-TU', safe='2')
    data = start(client)
    sid = data['session']['id']
    scanned = change(peer, data, 'scan', code='QA-TRONG-TU', method='scanner').json
    scanned = change(peer, scanned, 'scan', code='QA-KHAC-TU', method='scanner').json
    summary = next(row for row in client.get(BASE).json['sessions'] if row['id'] == sid)
    assert summary['counts'] == dict(checked=1, missing=1, total=2, liquidation=0)
    assert change(client, data, 'delete').status_code == 409
    assert client.post(f'{BASE}/{sid}/delete', data={'revision': scanned['session']['revision']}).status_code == 400

    waiting = Event()
    wait = inventory._wait_for_change

    def observe_wait(version):
        waiting.set()
        return wait(version)

    monkeypatch.setattr(inventory, '_wait_for_change', observe_wait)
    with ThreadPoolExecutor(1) as pool:
        watcher = pool.submit(peer.get, f'{BASE}/{sid}',
                              query_string={'wait': 1, 'revision': scanned['session']['revision']})
        assert waiting.wait(timeout=5)
        assert change(client, scanned, 'delete').json == {'deleted': sid}
        result = watcher.result(timeout=4)
        assert result.status_code == 404 and result.json['gone']
    assert sid not in {row['id'] for row in client.get(BASE).json['sessions']}
    with app.app_context():
        assert db.one('SELECT COUNT(*) n FROM cd_inventory_bags WHERE session_id=%s', (sid,))['n'] == 0
        assert db.one('SELECT COUNT(*) n FROM cd_loans')['n'] == 3

    locked = change(client, start(client), 'close').json
    assert change(client, locked, 'delete').status_code == 409
    expired = start(client)
    with app.app_context():
        db.execute('UPDATE cd_inventory_sessions SET started_at=%s WHERE id=%s',
                   (now() - timedelta(days=3), expired['session']['id']))
    assert change(client, expired, 'delete').status_code == 200
