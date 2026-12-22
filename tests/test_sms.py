"""GỬI SMS: mức nhắc theo chu kỳ, ẩn sau khi đã nhắc, tắt/hoãn, tự hủy khi có giao dịch mới, đối soát 2 sổ.
Chạy trên CSDL nháp (chép DDL 2 bảng zalo từ khj_bl); không đụng sổ thật."""
import json, re
from datetime import timedelta
import pytest
from test_native_loans import native, create, opdata
from khcd import db, sms as S
from khcd.domain import today, now

BASE = '/camdo/gui-sms'


@pytest.fixture
def so_zns(native, monkeypatch):
    from khcd import customer_master as M
    monkeypatch.setattr(M, "hydrate_sms", lambda rows: M.hydrate(rows))
    monkeypatch.setattr('khcd.document_contacts.hydrate', lambda rows: None)
    def maintain(app):
        try:
            with app.app_context(): S._maintenance_status.update(S.dong_bo())
        except Exception: pass
    monkeypatch.setattr(S, '_schedule_maintenance', maintain)
    with native.app_context():
        native.config['ZNS_DB'] = native.config['DB_NAME']
        for t in ('zalo_templates', 'zalo_messages'):
            ddl = db.one('SHOW CREATE TABLE `khj_bl`.`' + t + '`')['Create Table']
            db.execute('DROP TABLE IF EXISTS `' + t + '`'); db.execute(re.sub(r' AUTO_INCREMENT=\d+', '', ddl))
        for t in ('cd_sms_log', 'cd_sms_control', 'cd_sms_rules', 'cd_sms_settings', 'cd_sms_rules_history'): db.execute('DROP TABLE IF EXISTS ' + t)
        S._schema_ok.clear()
        db.execute("INSERT INTO zalo_templates (oa_account_id,template_id,template_name,template_tag,status,quality,price_sdt,price_uid,params_json,raw_json,active,last_synced_at,created_at,updated_at) VALUES "
                   "(1,'635511','Thông báo cầm đồ','TRANSACTION','ENABLE','null',300,210,%s,'{}',1,NOW(),NOW(),NOW())",
                   (json.dumps([{'name': k, 'require': True, 'type': 'STRING', 'maxLength': 30} for k in ('pawn_code', 'customer_name', 'anh_chi', 'promise_date', 'days', 'notes')]),))
        # Dòng của CARE360 — không bao giờ được đụng
        db.execute("INSERT INTO zalo_messages (oa_account_id,external_template_id,channel,source_type,trn_id,recipient_ciphertext,recipient_masked,recipient_hash,template_data_json,tracking_id,dedupe_key,status,attempt_count,created_at,updated_at) "
                   "VALUES (1,'606575','phone','auto_rule','TRB1','x','090***001','h','{}','trk_care360','dk_care360','queued',0,NOW(),NOW())")
    return native


def lui_ngay(app, lid, ngay):
    with app.app_context():
        # Deliberately keep the last real transaction recent: reminder age must
        # follow the pawn's due date, not its most recent transaction timestamp.
        activity = now() - timedelta(days=2)
        due = today() - timedelta(days=ngay)
        db.execute('UPDATE cd_loan_logs SET happened_at=%s,due_at=%s WHERE loan_id=%s', (activity, due, lid))
        db.execute('UPDATE cd_loans SET opened_at=%s,interest_from=%s,due_at=%s WHERE id=%s', (activity, activity, due, lid))

def gio(h=9):
    return (now() + timedelta(days=1)).replace(hour=h, minute=0).strftime('%Y-%m-%dT%H:%M')

def len_lich(client, lid, **kw):
    return client.post(BASE + '/len-lich', data=dict(csrf_token='token', loan=[str(lid)], gio=gio(), **kw), follow_redirects=True)

def q(app, sql, params=()):
    with app.app_context(): return db.all(sql, params)

def da_gui(app):
    with app.app_context(): db.execute("UPDATE zalo_messages SET status='sent',sent_at=NOW() WHERE source_type='khcd_pawn' AND status='queued'")


def test_phan_loai_sdt_xung_ho_ten(so_zns):
    with so_zns.test_request_context('/'):
        assert [S.phan_loai(d) for d in (14, 15, 29, 30, 44, 45, 59, 60, 67, 400)] == ['', 'nhac1', 'nhac1', 'nhac2', 'nhac2', 'nhac3', 'nhac3', 'nhac4', 'nhac4', 'nhac4']
        qt = S.quy_tac(); notes = {m['key']: m['notes'] for m in qt['muc']}
        assert 'thanh lý trong 15 ngày' in notes['nhac3'] and 'THANH LÝ trong 7 ngày' in notes['nhac4'] and qt['han_chot'] == 67
        # Xưng hô suy từ customer_name: tiền tố → chữ lót (≥3 từ, chỉ từ ở giữa, đúng dấu) → Gender KK → mặc định
        ac = S.anh_chi_cua
        assert [ac(None, t) for t in ('Chị Quỳnh', 'Cô Lan', 'BÀ Tám', 'Dì Út')] == ['Chị'] * 4
        assert [ac(None, t) for t in ('Anh Tuấn', 'chú Tư', 'Cậu Ba', 'Bác Năm', 'ÔNG Bảy')] == ['Anh'] * 5
        assert ac(False, 'Anh Thành') == 'Anh' and ac(True, 'chị Hoa') == 'Chị'                      # tiền tố thắng Gender
        assert ac(None, 'Nguyễn Thị Hoa') == 'Chị' and ac(None, 'DƯƠNG THỊ HẢI VÂN') == 'Chị' and ac(None, 'Trần Mỹ Linh') == 'Chị'
        assert ac(None, 'Lê Văn Tám') == 'Anh' and ac(None, 'PHẠM TẤN PHÁT') == 'Anh' and ac(False, 'Lê Văn Tám') == 'Anh'
        assert ac(None, 'Trần Mỹ') == 'Anh/Chị' and ac(None, 'Văn Thị') == 'Anh/Chị'                   # 2 từ: không xét chữ lót
        assert ac(None, 'Nguyễn Hồng Vân') == 'Anh/Chị' and ac(None, 'Nguyen Van An') == 'Anh/Chị'     # "Vân" ≠ "Văn"; không dấu thì không đoán
        assert ac(None, 'Thị Văn Nở') == 'Anh' and ac(None, 'Lê Thị Văn Anh') == 'Chị'                 # chỉ từ Ở GIỮA; từ khớp đầu tiên quyết định
        # Gender: chỉ tin True → Anh; False mà tên chưa xác nhận nữ thì coi như chưa rõ → 'Anh/Chị' (tên xác nhận nữ thì vẫn 'Chị')
        assert ac(True, 'Trần Minh Hoàng') == 'Anh' and ac(False, 'Trần Minh Hoàng') == 'Anh/Chị' and ac(False, 'Nguyễn Thái Tài') == 'Anh/Chị'
        assert ac(False, 'Trần Thị Thủy') == 'Chị' and ac(None, 'Anh') == 'Anh/Chị'
        tk = S.ten_khong_tien_to
        assert [tk(t) for t in ('Chị Quỳnh', 'Anh Tuấn', 'ANH  TUẤN', 'Chú Tư Hùng', 'Cô Lan', 'Nguyễn Thị Anh', 'Anh', '')] == ['Quỳnh', 'Tuấn', 'TUẤN', 'Tư Hùng', 'Lan', 'Nguyễn Thị Anh', 'Anh', '']
    d, local, masked, h = S.chuan_hoa_sdt('0912 345 678')
    assert (d, local, masked) == ('84912345678', '0912345678', '091***678') and len(h) == 64
    assert S.chuan_hoa_sdt('+84912345678')[1] == '0912345678' and S.chuan_hoa_sdt('02838123456') is None and S.chuan_hoa_sdt('') is None
    assert S.dedupe(1, 10, 'nhac1') != S.dedupe(1, 11, 'nhac1'), 'khóa chống trùng phải theo CHU KỲ'
    assert S.che_ma('KH22604018242') == 'KH******18242' and S.che_ma('KH******18242') == 'KH******18242' and S.che_ma('CU2606000000625') == 'CU********00625' and S.che_ma('AB123') == '**123' and S.che_ma('') == ''


def test_quy_tac_luu_rang_buoc_va_bien_notes(so_zns, client, monkeypatch):
    app = so_zns; lid, _ = create(client); lui_ngay(app, lid, 12)
    from khcd import customer_master as M
    def hydrate(rows):
        for r in rows: r.update(customer_name='Chị Quỳnh', customer_phone='0912345678', customer_gender=False)
        return rows
    monkeypatch.setattr(M, 'hydrate', hydrate)
    assert 'name="loan"' not in client.get(BASE).get_data(as_text=True)               # 12 ngày < 15
    form = dict(csrf_token='token', han_chot='40', gio_tu='8', gio_den='20', gio_mac_dinh='9', xung_ho_mac_dinh='Quý khách')
    for n, days, notes in ((1, 10, 'Lần {lan}: quá {days} ngày, thanh lý sau ngày {ngay_thanh_ly} (còn {so_ngay_con_lai} ngày).'), (2, 20, 'Lần 2'), (3, 30, 'Lần 3'), (4, 35, 'Lần 4')):
        form.update({'days_%d' % n: str(days), 'notes_%d' % n: notes, 'label_%d' % n: 'Nhắc lần %d' % n, 'active_%d' % n: '1'})
    url = BASE + '/quy-tac'
    assert client.post(url, data=dict(form, days_2='5')).status_code == 400                       # ngày phải tăng dần
    assert client.post(url, data=dict(form, han_chot='35')).status_code == 400                    # hạn chót > lần cuối
    assert client.post(url, data=dict(form, notes_2='xem http://x.vn')).status_code == 400        # không link
    assert client.post(url, data=dict(form, notes_2='{ten_la}')).status_code == 400                # biến lạ
    assert client.post(url, data=form).status_code == 302
    assert len(q(app, 'SELECT id FROM cd_sms_rules_history')) >= 5
    html = client.get(BASE).get_data(as_text=True)
    assert 'name="loan"' in html and 'Quỳnh' in html                                          # 12 ngày ≥ 10 → tới hạn lần 1; cột khách: "Chị" + "Quỳnh"
    len_lich(client, lid)
    z = q(app, "SELECT template_data_json t,customer_name FROM zalo_messages WHERE source_type='khcd_pawn'")[0]; bien = json.loads(z['t'])
    han = (today() - timedelta(days=12) + timedelta(days=40)).strftime('%d/%m/%Y')
    assert bien['anh_chi'] == 'Chị' and bien['customer_name'] == 'Quỳnh' and z['customer_name'] == 'Quỳnh'
    assert bien['promise_date'] == (today() - timedelta(days=12)).strftime('%d/%m/%Y') and bien['days'] == '12'          # quá hạn kể từ ngày hẹn hiện hành
    assert bien['notes'] == 'Lần 1: quá 12 ngày, thanh lý sau ngày %s (còn 28 ngày).' % han
    # Tài khoản thường: xem được, không lưu được
    with app.app_context():
        from khcd import auth
        db.execute('UPDATE ' + auth.source_table() + ' SET is_superuser=0 WHERE id=1'); user = auth.sync_user(username='khj_admin'); sig = auth.session_signature(user)
    with client.session_transaction() as s_: s_['auth_signature'] = sig
    assert client.post(url, data=form).status_code == 400 and 'Chỉ tài khoản quản trị' in client.get(BASE).get_data(as_text=True)


def test_sms_only_hydrates_rows_that_will_be_shown(so_zns, client, monkeypatch):
    app=so_zns
    older,_=create(client); newer,_=create(client)
    lui_ngay(app,older,20)
    from khcd import customer_master as M
    hydrated=[]
    def hydrate(rows):
        hydrated.append([r['id'] for r in rows])
        for r in rows:r.update(customer_name='Khách KK QA',customer_phone='0900000001',customer_gender=False)
        return rows
    monkeypatch.setattr(M,'hydrate_sms',hydrate)
    with app.test_request_context(BASE):
        rows,dem=S.ung_vien({'loai':'can_nhac'})
    assert [r['id'] for r in rows]==[older]
    assert dem['tat_ca']==2 and dem['can_nhac']==1
    assert hydrated==[[older]]

    # Tìm đúng mã vẫn hiện được phiếu ngoài nhóm nhắc và chỉ nạp đúng khách đó.
    hydrated.clear()
    sku=q(app,'SELECT sku FROM cd_loans WHERE id=%s',(newer,))[0]['sku']
    with app.test_request_context(BASE):
        rows,_=S.ung_vien({'loai':'can_nhac','q':sku})
    assert [r['id'] for r in rows]==[newer]
    assert hydrated==[[newer]]


def test_overdue_days_follow_current_due_date_not_recent_transaction(so_zns, client, monkeypatch):
    app=so_zns;lid,_=create(client);lui_ngay(app,lid,20)
    with app.app_context():db.execute('UPDATE cd_loans SET due_at=%s WHERE id=%s',(today()-timedelta(days=50),lid))
    from khcd import customer_master as M
    monkeypatch.setattr(M,'hydrate_sms',lambda rows:[r.update(customer_name='Khách QA',customer_gender=False) or r for r in rows])
    monkeypatch.setattr('khcd.document_contacts.hydrate',lambda rows:None)
    with app.test_request_context(BASE):
        rows,_=S.ung_vien({'loai':'tat_ca'})
    row=next(r for r in rows if r['id']==lid)
    assert row['d']==20 and row['qua_han']==20
    assert (today()-row['due_at'].date()).days==20
    assert row['due_date_mismatch']
    assert (today()-row['last_at'].date()).days==2
    with app.app_context(): msg=S.dung_bien(row,'nhac1')
    assert msg['promise_date']==row['due_at'].strftime('%d/%m/%Y') and msg['days']=='20'


def test_reminder_cycle_changes_only_when_due_date_changes(so_zns,client):
    app=so_zns;lid,_=create(client)
    with app.app_context():initial=S.ung_vien({'loai':'tat_ca'})[0][0]['cycle']
    # A non-renewal session that retains the current appointment must not restart reminder progression.
    more=opdata(client,lid,2)
    assert client.post(f'/camdo/bien-nhan/{lid}/chot-phien',data=more).status_code==200
    with app.app_context():assert S.ung_vien({'loai':'tat_ca'})[0][0]['cycle']==initial
    renew=opdata(client,lid,4);renew['due']=str(today()+timedelta(days=45))
    assert client.post(f'/camdo/bien-nhan/{lid}/chot-phien',data=renew).status_code==200
    with app.app_context():
        row=S.ung_vien({'loai':'tat_ca'})[0][0]
        assert row['cycle']!=initial and row['d']==0


def test_cutover_cancels_old_queued_sms_once(so_zns,client):
    app=so_zns;lid,_=create(client);lui_ngay(app,lid,20)
    len_lich(client,lid)
    with app.app_context():
        result=S.ra_tin_cho()
        assert result['logic_cu_da_huy']==1
        assert q(app,"SELECT status FROM cd_sms_log")[0]['status']=='cancelled'
        assert q(app,"SELECT status FROM zalo_messages WHERE source_type='khcd_pawn'")[0]['status']=='cancelled'
        assert S.ra_tin_cho()['logic_cu_da_huy']==0


def test_export_excel_uses_selected_eligible_rows(so_zns, client, monkeypatch):
    from datetime import date
    rows=[{'id':11,'sku':'KH22610000011','customer_name':'Nguyễn An','sdt_hien':'0900000001',
           'principal_balance':1250000,'last_at':date(2026,10,1),'d':7,'due_at':date(2026,10,31),
           'muc_nhan':'Nhắc lần 1','cho':0,'tong_gui':1,'co_the_gui':True},
          {'id':12,'sku':'KH22610000012','customer_name':'Đang chờ','co_the_gui':True,'cho':1}]
    monkeypatch.setattr(S,'ung_vien',lambda args:(rows,{}))
    response=client.post(BASE+'/export-excel',data={'csrf_token':'token','loan':['11','12']})
    assert response.status_code==200
    assert response.mimetype=='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    import io, zipfile, xml.etree.ElementTree as E
    with zipfile.ZipFile(io.BytesIO(response.data)) as book:
        assert 'xl/worksheets/sheet1.xml' in book.namelist()
        sheet=book.read('xl/worksheets/sheet1.xml').decode()
        assert 'KH22610000011' in sheet and 'Nguyễn An' in sheet
        assert 'KH22610000012' not in sheet
        xml=E.fromstring(sheet)
        ns={'m':'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
        assert xml.find(".//m:c[@r='E2']/m:v",ns).text=='1250000'


def test_da_nhac_thi_an_toi_muc_ke_va_4_muc(so_zns, client):
    app = so_zns; lid, _ = create(client); lui_ngay(app, lid, 20)
    html = client.get(BASE).get_data(as_text=True)
    assert 'Nhắc lần 1' in html and 'name="loan"' in html and 'sendsms.png' in html
    assert 'Đã lên lịch 1 tin mới' in len_lich(client, lid).get_data(as_text=True)
    z = q(app, "SELECT * FROM zalo_messages WHERE source_type='khcd_pawn'"); g = q(app, 'SELECT * FROM cd_sms_log')
    assert len(z) == 1 and len(g) == 1 and g[0]['zalo_message_id'] == z[0]['id'] and g[0]['level'] == 'nhac1' and g[0]['tracking_id'] == z[0]['tracking_id']
    m = z[0]; bien = json.loads(m['template_data_json'])
    assert m['status'] == 'queued' and m['channel'] == 'phone' and m['external_template_id'] == '635511' and m['recipient_ciphertext'] == 'khcd_no_cipher' and m['send_rule_id'] is None
    assert m['customer_phone'] == '0900000001' and m['recipient_masked'] == '090***001' and m['dedupe_key'] == S.dedupe(lid, g[0]['cycle_log_id'], 'nhac1')
    assert set(bien) == {'pawn_code', 'customer_name', 'anh_chi', 'promise_date', 'days', 'notes'} and bien['days'] == '20' and bien['notes'].startswith('Nhắc lần 1')
    # Đang chờ: không tick được; đã gửi: vẫn ẩn khỏi "Cần nhắc" cho tới mức kế
    assert 'name="loan"' not in client.get(BASE).get_data(as_text=True)
    da_gui(app); html = client.get(BASE).get_data(as_text=True)
    assert 'name="loan"' not in html and q(app, 'SELECT status FROM cd_sms_log')[0]['status'] == 'sent'
    assert 'Đã nhắc' in client.get(BASE + '?loai=tat_ca').get_data(as_text=True)
    # Lên lịch lại mức 1 trong cùng chu kỳ → bị từ chối
    assert 'Chờ đủ 7 ngày' in len_lich(client, lid, muc_chon='nhac1').get_data(as_text=True)
    # d=31 → hiện lại ở mức 2; d=46 → mức 3 báo thanh lý 15 ngày; d=61 → mức 4 cuối báo 7 ngày
    for ngay, muc, cau in ((31, 'nhac2', 'Nhắc lần 2'), (46, 'nhac3', 'thanh lý trong 15 ngày'), (61, 'nhac4', 'THANH LÝ trong 7 ngày')):
        with app.app_context():
            db.execute("UPDATE zalo_messages SET sent_at=%s WHERE source_type='khcd_pawn' AND status='sent'", (now()-timedelta(days=8),))
            db.execute("UPDATE cd_sms_log SET sent_at=%s WHERE status='sent'", (now()-timedelta(days=8),))
        client.get(BASE)
        lui_ngay(app, lid, ngay)
        assert 'name="loan"' in client.get(BASE + '?loai=' + muc).get_data(as_text=True), muc
        len_lich(client, lid)
        dong = q(app, 'SELECT level,vars_json FROM cd_sms_log ORDER BY id DESC LIMIT 1')[0]
        assert dong['level'] == muc and cau in json.loads(dong['vars_json'])['notes']
        da_gui(app); client.get(BASE)
    # Eligibility starts on day eight after a successful final notice.
    with app.app_context():
        db.execute("UPDATE zalo_messages SET sent_at=%s WHERE source_type='khcd_pawn' AND status='sent'",(now()-timedelta(days=8),))
        db.execute("UPDATE cd_sms_log SET sent_at=%s WHERE status='sent'",(now()-timedelta(days=8),))
    lui_ngay(app, lid, 70); html = client.get(BASE + '?loai=cho_thanh_ly').get_data(as_text=True)
    assert 'Chờ thanh lý' in html and 'name="loan"' not in html and len(q(app, "SELECT id FROM zalo_messages WHERE source_type='khcd_pawn'")) == 4
    # Popup XEM biên nhận có lịch sử nhắc
    assert 'Nhắc khách (ZNS)' in client.get('/camdo/bien-nhan/%d/xem' % lid).get_data(as_text=True)


def test_nhay_coc_chi_mot_tin_va_sua_huy_doi_gio(so_zns, client):
    app = so_zns; lid, _ = create(client); lui_ngay(app, lid, 50)
    len_lich(client, lid)                                   # chưa nhắn lần nào, d=50 → chỉ MỘT tin mức 3
    g = q(app, 'SELECT * FROM cd_sms_log'); assert len(g) == 1 and g[0]['level'] == 'nhac3'; mid = g[0]['id']
    len_lich(client, lid, ghi_chu='Gọi lại chiều')          # upsert vào tin đang chờ
    assert len(q(app, 'SELECT id FROM cd_sms_log')) == 1 and json.loads(q(app, "SELECT template_data_json t FROM zalo_messages WHERE source_type='khcd_pawn'")[0]['t'])['notes'] == 'Gọi lại chiều'
    assert client.post(BASE + '/%d/sua' % mid, data=dict(csrf_token='token', gio=gio(22), notes='x', anh_chi='Chị')).status_code == 400
    assert client.post(BASE + '/%d/sua' % mid, data=dict(csrf_token='token', gio=gio(15), notes='Hẹn 25/09', anh_chi='Chị')).status_code == 302
    z = q(app, "SELECT scheduled_at,template_data_json FROM zalo_messages WHERE source_type='khcd_pawn'")[0]
    assert z['scheduled_at'].hour == 15 and json.loads(z['template_data_json'])['anh_chi'] == 'Chị'
    assert client.post(BASE + '/doi-gio', data=dict(csrf_token='token', msg=[str(mid)], gio=gio(11))).status_code == 302
    assert q(app, "SELECT scheduled_at s FROM zalo_messages WHERE source_type='khcd_pawn'")[0]['s'].hour == 11 and q(app, 'SELECT scheduled_at s FROM cd_sms_log')[0]['s'].hour == 11
    assert client.post(BASE + '/%d/huy' % mid, data=dict(csrf_token='token', ly_do='thử')).status_code == 302
    assert q(app, "SELECT status FROM zalo_messages WHERE source_type='khcd_pawn'")[0]['status'] == 'cancelled' and q(app, 'SELECT status FROM cd_sms_log')[0]['status'] == 'cancelled'
    assert q(app, "SELECT status FROM zalo_messages WHERE source_type='auto_rule'")[0]['status'] == 'queued'      # dòng CARE360 nguyên vẹn
    len_lich(client, lid)                                   # hủy rồi lên lịch lại → mở lại chính dòng cũ
    assert [r['status'] for r in q(app, 'SELECT status FROM cd_sms_log')] == ['queued'] and len(q(app, "SELECT id FROM zalo_messages WHERE source_type='khcd_pawn'")) == 1


def test_giao_dich_moi_tu_huy_tin_cho_va_mo_chu_ky_moi(so_zns, client):
    app = so_zns; lid, _ = create(client); lui_ngay(app, lid, 20); len_lich(client, lid)
    r = client.post(f'/camdo/bien-nhan/{lid}/chot-phien', data=opdata(client, lid, 4)); assert r.status_code == 200, r.get_data(as_text=True)
    z = q(app, "SELECT status,cancel_reason FROM zalo_messages WHERE source_type='khcd_pawn'")[0]
    assert z['status'] == 'cancelled' and 'giao dịch mới' in z['cancel_reason'] and q(app, 'SELECT status FROM cd_sms_log')[0]['status'] == 'cancelled'
    assert 'name="loan"' not in client.get(BASE).get_data(as_text=True)              # vừa gia hạn: d=0, chưa tới hạn
    lui_ngay(app, lid, 16); len_lich(client, lid)                                     # chu kỳ mới → lại được nhắc lần 1 (khóa khác)
    g = q(app, 'SELECT level,status,cycle_log_id FROM cd_sms_log ORDER BY id')
    assert [(x['level'], x['status']) for x in g] == [('nhac1', 'cancelled'), ('nhac1', 'queued')] and g[0]['cycle_log_id'] != g[1]['cycle_log_id']


def test_tat_hoan_nhac_va_doi_soat(so_zns, client):
    app = so_zns; lid, _ = create(client); lui_ngay(app, lid, 20); len_lich(client, lid)
    url = BASE + '/phieu/%d/nhac' % lid
    assert client.post(url, data=dict(csrf_token='token', che_do='tat', ly_do='')).status_code == 400            # bắt buộc lý do
    assert client.post(url, data=dict(csrf_token='token', che_do='tat', ly_do='Khách quen, tự ra')).status_code == 302
    assert q(app, "SELECT status FROM zalo_messages WHERE source_type='khcd_pawn'")[0]['status'] == 'cancelled'     # tắt nhắc → hủy tin chờ
    assert 'name="loan"' not in client.get(BASE).get_data(as_text=True) and 'Khách quen' in client.get(BASE + '?loai=khong_nhac').get_data(as_text=True)
    assert 'đang tắt nhắc' in len_lich(client, lid).get_data(as_text=True).lower()
    assert client.post(url, data=dict(csrf_token='token', che_do='bat')).status_code == 302
    assert 'name="loan"' in client.get(BASE).get_data(as_text=True)
    assert client.post(url, data=dict(csrf_token='token', che_do='hoan', ly_do='Hẹn ra tiệm', den_ngay=str(today() - timedelta(days=1)))).status_code == 400
    assert client.post(url, data=dict(csrf_token='token', che_do='hoan', ly_do='Hẹn ra tiệm', den_ngay=str(today() + timedelta(days=5)))).status_code == 302
    assert 'name="loan"' not in client.get(BASE).get_data(as_text=True)
    client.post(url, data=dict(csrf_token='token', che_do='bat')); len_lich(client, lid)
    # Đối soát: dòng bên sổ KHBL biến mất → log 'missing' + băng cảnh báo; dòng khcd_pawn không có log cũng báo
    with app.app_context():
        db.execute("DELETE FROM zalo_messages WHERE source_type='khcd_pawn' AND status='queued'")
        db.execute("INSERT INTO zalo_messages (oa_account_id,external_template_id,channel,source_type,trn_id,recipient_ciphertext,recipient_masked,recipient_hash,template_data_json,tracking_id,dedupe_key,status,attempt_count,created_at,updated_at) "
                   "VALUES (1,'635511','phone','khcd_pawn','X','x','090***001','h','{}','trk_mo_coi','dk_mo_coi','queued',0,NOW(),NOW())")
    html = client.get(BASE + '?tab=loi').get_data(as_text=True)
    assert 'ĐỐI SOÁT' in html and 'Mất bên sổ KHBL' in html and q(app, "SELECT COUNT(*) n FROM cd_sms_log WHERE status='missing'")[0]['n'] == 1


def test_khong_sdt_va_so_zns_hong(so_zns, client, monkeypatch):
    app = so_zns; lid, _ = create(client); lui_ngay(app, lid, 5)
    assert 'name="loan"' not in client.get(BASE).get_data(as_text=True)               # 5 ngày: chưa tới hạn nhắc
    lui_ngay(app, lid, 70)
    with app.app_context(): db.execute("UPDATE cd_loans SET phone='02838' WHERE id=%s", (lid,))
    from khcd import customer_master as M
    monkeypatch.setattr(M, 'hydrate', lambda rows: rows)
    html = client.get(BASE + '?loai=nhac4').get_data(as_text=True)
    assert 'Nhắc lần 4 (cuối)' in html and 'aria-label="Không thể chọn gửi"' in html and 'name="loan"' not in html
    assert 'không có SĐT' in len_lich(client, lid).get_data(as_text=True)
    app.config['ZNS_DB'] = 'khj_khong_co_db_nay'
    r = client.get(BASE); assert r.status_code == 200 and 'Chưa đọc được sổ tin ZNS' in r.get_data(as_text=True)


def test_ds_cho_gui_loc_rule_trang_thai_huy_nhom_va_xoa(so_zns, client):
    app = so_zns; a, _ = create(client); lui_ngay(app, a, 20); b, _ = create(client); lui_ngay(app, b, 50)
    client.post(BASE + '/len-lich', data=dict(csrf_token='token', loan=[str(a), str(b)], gio=gio()))
    g = {r['level']: r['id'] for r in q(app, 'SELECT id,level FROM cd_sms_log')}; assert set(g) == {'nhac1', 'nhac3'}
    html = client.get(BASE).get_data(as_text=True)
    assert 'DS chờ gửi' in html and 'name="muc"' in html and 'name="tab"' in html and '🗑 XÓA' in html and html.count('data-pick-msg') == 2
    assert client.get(BASE + '?muc=nhac3').get_data(as_text=True).count('data-pick-msg') == 1          # lọc theo Rule
    assert client.get(BASE + '?tab=gui').get_data(as_text=True).count('data-pick-msg') == 0            # lọc theo trạng thái
    assert client.post(BASE + '/huy-nhom', data=dict(csrf_token='token')).status_code == 400            # chưa tick
    assert client.post(BASE + '/huy-nhom', data=dict(csrf_token='token', msg=[str(g['nhac1'])])).status_code == 302
    assert q(app, 'SELECT status FROM cd_sms_log WHERE id=%s', (g['nhac1'],))[0]['status'] == 'cancelled'
    assert client.get(BASE + '?tab=tat_ca').get_data(as_text=True).count('data-pick-msg') == 2
    # Tin đã gửi KHÔNG xóa được; tin hủy / chờ thì xóa hẳn ở cả hai sổ và phiếu hiện lại bên trái
    da_gui(app); client.get(BASE)
    r = client.post(BASE + '/xoa', data=dict(csrf_token='token', msg=[str(g['nhac1']), str(g['nhac3'])], tab='tat_ca'), follow_redirects=True).get_data(as_text=True)
    assert 'Đã XÓA 1 tin' in r and 'giữ lại' in r
    assert [x['level'] for x in q(app, 'SELECT level FROM cd_sms_log')] == ['nhac3'] and len(q(app, "SELECT id FROM zalo_messages WHERE source_type='khcd_pawn'")) == 1
    assert q(app, "SELECT status FROM zalo_messages WHERE source_type='auto_rule'")[0]['status'] == 'queued'
    assert 'value="%d"' % a in client.get(BASE).get_data(as_text=True)                                   # phiếu a lại tick được


def test_doi_rule_khi_luu_va_che_ma_phieu(so_zns, client):
    app = so_zns; lid, _ = create(client); lui_ngay(app, lid, 50); len_lich(client, lid)
    g = q(app, 'SELECT * FROM cd_sms_log')[0]; z = q(app, "SELECT * FROM zalo_messages WHERE source_type='khcd_pawn'")[0]
    sku = q(app, 'SELECT sku FROM cd_loans WHERE id=%s', (lid,))[0]['sku']; bien = json.loads(z['template_data_json'])
    assert g['level'] == 'nhac3' and bien['pawn_code'] == S.che_ma(sku) and '*' in bien['pawn_code'] and sku not in z['template_data_json']
    assert z['trn_id'] == sku                                                   # cột nội bộ giữ trọn mã để tra cứu / đối soát
    html = client.get(BASE).get_data(as_text=True)
    assert 'name="level"' in html and ('data-ma="%s"' % S.che_ma(sku)) in html and ('data-ma="%s"' % sku) not in html
    # Đổi rule sang lần 2 rồi LƯU → cả hai sổ đổi mức + khóa + câu nhắc theo rule mới
    assert client.post(BASE + '/%d/sua' % g['id'], data=dict(csrf_token='token', gio=gio(10), level='nhac2')).status_code == 302
    g2 = q(app, 'SELECT * FROM cd_sms_log')[0]; z2 = q(app, "SELECT * FROM zalo_messages WHERE source_type='khcd_pawn'")[0]
    assert g2['level'] == 'nhac2' and g2['dedupe_key'] == S.dedupe(lid, g['cycle_log_id'], 'nhac2') == z2['dedupe_key'] and z2['source_status'] == 'nhac2'
    assert json.loads(z2['template_data_json'])['notes'].startswith('Nhắc lần 2') and z2['scheduled_at'].hour == 10
    assert client.post(BASE + '/%d/sua' % g['id'], data=dict(csrf_token='token', gio=gio(10), level='nhac9')).status_code == 302   # mức lạ → bỏ qua, giữ mức cũ
    assert q(app, 'SELECT level FROM cd_sms_log')[0]['level'] == 'nhac2'


def test_repeat_after_seven_days_preserves_sent_message(so_zns, client):
    app=so_zns;lid,_=create(client);lui_ngay(app,lid,20);len_lich(client,lid);da_gui(app);client.get(BASE)
    first=q(app,'SELECT id,dedupe_key FROM cd_sms_log')[0]
    with app.test_request_context(BASE):
        row=S.ung_vien({'loai':'nhac1'})[0][0]
        assert row['doi_7_ngay'] and not row['co_the_gui']
    with app.app_context():
        db.execute("UPDATE zalo_messages SET sent_at=%s WHERE source_type='khcd_pawn'",(now()-timedelta(days=7),))
        db.execute("UPDATE cd_sms_log SET sent_at=%s WHERE status='sent'",(now()-timedelta(days=7),))
    client.get(BASE)
    with app.test_request_context(BASE):
        assert S.ung_vien({'loai':'nhac1'})[0][0]['co_the_gui']
    len_lich(client,lid)
    rows=q(app,'SELECT id,status,dedupe_key FROM cd_sms_log ORDER BY id')
    assert len(rows)==2 and rows[0]['status']=='sent' and rows[1]['status']=='queued'
    assert rows[0]['dedupe_key']==first['dedupe_key'] and rows[1]['dedupe_key']!=first['dedupe_key']
    len_lich(client,lid)
    assert len(q(app,'SELECT id FROM cd_sms_log'))==2


def test_muted_and_snoozed_visible_and_final_sms_locked(so_zns,client):
    app=so_zns;lid,_=create(client);lui_ngay(app,lid,70)
    url=BASE+'/phieu/%d/nhac'%lid
    client.post(url,data=dict(csrf_token='token',che_do='hoan',ly_do='QA',den_ngay=str(today()+timedelta(days=1))))
    with app.test_request_context(BASE):
        row=S.ung_vien({'loai':'nhac4'})[0][0]
        assert row['hoan'] and not row['co_the_gui']
    with app.app_context():db.execute('UPDATE cd_sms_control SET snooze_until=%s WHERE loan_id=%s',(today(),lid))
    with app.test_request_context(BASE):assert S.ung_vien({'loai':'nhac4'})[0][0]['co_the_gui']
    len_lich(client,lid)
    with app.app_context():db.execute("UPDATE zalo_messages SET status='failed_permanent' WHERE source_type='khcd_pawn'")
    client.get(BASE)
    with app.test_request_context(BASE):
        row=S.ung_vien({'loai':'nhac4'})[0][0]
        assert row['thanh_ly_loi'] and not row['co_the_gui'] and 'gọi điện' in row['ly_do']
    len_lich(client,lid)
    assert q(app,'SELECT status FROM cd_sms_log')[0]['status']=='failed_permanent'
    with app.app_context():
        db.execute("UPDATE zalo_messages SET status='sent',sent_at=%s WHERE source_type='khcd_pawn'",(now()-timedelta(days=8),))
        db.execute("UPDATE cd_sms_log SET status='sent',sent_at=%s",(now()-timedelta(days=8),))
    client.get(BASE)
    with app.test_request_context(BASE):
        row=S.ung_vien({'loai':'nhac4'})[0][0]
        assert row['thanh_ly_da_gui'] and not row['co_the_gui']
    len_lich(client,lid,muc_chon='nhac1')
    assert len(q(app,'SELECT id FROM cd_sms_log'))==1


def test_receipt_lookup_shows_successful_current_cycle_reminders(so_zns,client):
    app=so_zns;lid,_=create(client);lui_ngay(app,lid,20);len_lich(client,lid);da_gui(app);client.get(BASE)
    with app.app_context():
        loan=db.one('SELECT * FROM cd_loans WHERE id=%s',(lid,))
        info=S.receipt_reminder(loan)
        assert info['count']==1 and info['overdue_days']==20 and info['last_sent']==today().strftime('%d/%m/%Y')
        cycle=db.one('SELECT cycle_log_id FROM cd_sms_log WHERE loan_id=%s',(lid,))['cycle_log_id']
        db.execute("UPDATE cd_sms_log SET status='failed' WHERE loan_id=%s",(lid,))
        assert S.receipt_reminder(loan) is None
        db.execute("UPDATE cd_sms_log SET status='sent',cycle_log_id=%s WHERE loan_id=%s",(cycle+999,lid))
        assert S.receipt_reminder(loan) is None
        db.execute('UPDATE cd_sms_log SET cycle_log_id=%s WHERE loan_id=%s',(cycle,lid))
    response=client.get('/camdo/lap-phieu/tra-phieu',query_string=dict(q=loan['sku']))
    assert response.status_code==200,response.text
    assert response.json['sms_nhac_hen']['count']==1 and response.json['sms_nhac_hen']['overdue_days']==20
    html=client.get('/camdo/lap-phieu').text
    assert 'id="sms-nhac-hen"' in html and 'receipt-status-row' in html
