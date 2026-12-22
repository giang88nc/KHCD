"""TỔNG QUAN cầm đồ — số liệu, nhận định và cảnh báo tính trên sổ SQL mới (cd_loans + bảng liên quan).

Nguồn cũ (pawn/pawn_log) chỉ còn là dữ liệu chuyển đổi: trang này KHÔNG đọc nó, trừ một dòng đếm
"phiếu nguồn cũ chưa chuyển" để nhắc việc. Mọi con số là CHỈ ĐỌC; không có truy vấn nào ghi.

Bố cục số liệu (GĐ chốt 18/09/2026 — trang Tổng quan phải đúng chức năng cầm đồ):
    · DƯ NỢ: số phiếu đang cầm, dư gốc, giá trị tài sản theo giá vàng KHBL, tỷ lệ cho vay/giá trị (LTV)
    · TUỔI NỢ: chưa đến hạn · sắp hạn 7 ngày · quá hạn 1–30 · 31–90 · >90 ngày (số phiếu + dư gốc)
    · DÒNG TIỀN kỳ đang xem (sessions() dùng chung Thống kê/Giao dịch): thu · chi · lãi ròng · số phiên
    · TÀI SẢN theo loại vàng · DƯ GỐC theo tủ
    · CẢNH BÁO & ĐỀ XUẤT sinh tự động từ chính các số trên (ngưỡng ở NGUONG bên dưới)."""
from datetime import timedelta
from decimal import Decimal
from flask import current_app
from . import db, live_loans as live
from .domain import BusinessError, today, parse_date

# Ngưỡng cảnh báo — chỉnh ở đây, không rải trong template.
NGUONG = dict(sap_han_ngay=7, qua_han_thanh_ly=90, ltv_cao=0.9, lai_chua_thu_ngay=60, gia_vang_cu_ngay=7)
NHAN_VANG = {'61': 'Vàng 610', '99': 'Vàng 9999', '98': 'Vàng 980', 'bk': 'Bạch kim', 'vt': 'Vàng trắng',
             'sjc': 'SJC', '18k': 'Vàng 18K', '24k': 'Vàng 24K', '#': 'Khác'}

def _d(v):return Decimal(str(v or 0))

def gia_vang():
    """{'61': (giá/chỉ, effective_at)} từ khj_bl.gold_prices; lỗi → {} (trang vẫn lên, LTV bỏ trống)."""
    try:
        from .gold_prices import options
        return {g['id']: (_d(g.get('price')), g.get('effective_at')) for g in options() if _d(g.get('price')) > 0}
    except BusinessError:return {}

def _portfolio():
    from .sms import _loan_logs_summary_sql
    return db.all("""SELECT l.id,l.sku,l.safe,l.phone,l.cust_id,l.receipt_lost,l.principal_balance,l.monthly_rate,
        l.interest_from,COALESCE(gd.due_at,l.due_at) due_at,l.customer_snapshot,l.terms_json
        FROM cd_loans l LEFT JOIN ("""+_loan_logs_summary_sql()+""") g ON g.loan_id=l.id
        LEFT JOIN cd_loan_logs gd ON gd.id=g.last_id WHERE l.loan_state='ACTIVE'""")


def _portfolio_summary(rows,day):
    groups={'chua_han':lambda d:d < -7,'sap_han':lambda d:-7<=d<=0,
            'qua_han':lambda d:d>0,'qh1':lambda d:1<=d<=30,'qh2':lambda d:30<d<=90,
            'qh3':lambda d:d>90}
    data=dict(n=len(rows),goc=sum((r['principal_balance'] for r in rows),Decimal(0)),
              chua_kk=sum(not r['cust_id'] for r in rows),mat_bn=sum(live.lost_locked(r) for r in rows),
              lai_thap=sum(r['monthly_rate']<3 for r in rows))
    for row in rows:
        row['overdue']=(day-parse_date(row['due_at'])).days
    for key,match in groups.items():
        selected=[r for r in rows if match(r['overdue'])]
        data[key]=len(selected)
        data[key+'_goc']=sum((r['principal_balance'] for r in selected),Decimal(0))
    late=[r for r in rows if (day-parse_date(r['interest_from'])).days>NGUONG['lai_chua_thu_ngay']]
    data.update(lai_lau=len(late),lai_lau_goc=sum((r['principal_balance'] for r in late),Decimal(0)))
    return data


def stats(d1, d2, sessions=None):
    hom_nay = today(); ky = dict(d1=str(d1), d2=str(d2))
    # ── 1. Dư nợ đang cầm + tuổi nợ ────────────────────────────────────────────────────────────
    from . import liquidation
    active_rows=_portfolio()
    a=_portfolio_summary(active_rows,hom_nay)
    tuoi_no = [dict(nhan='Chưa đến hạn', n=a['chua_han'], goc=a['chua_han_goc'], mau='ok'),
               dict(nhan='Đến hạn ≤ %d ngày' % NGUONG['sap_han_ngay'], n=a['sap_han'], goc=a['sap_han_goc'], mau='warn'),
               dict(nhan='Quá hạn 1–30 ngày', n=a['qh1'], goc=a['qh1_goc'], mau='warn'),
               dict(nhan='Quá hạn 31–90 ngày', n=a['qh2'], goc=a['qh2_goc'], mau='bad'),
               dict(nhan='Quá hạn > 90 ngày', n=a['qh3'], goc=a['qh3_goc'], mau='bad')]
    for t in tuoi_no:t['pct'] = float(t['goc'] / a['goc'] * 100) if a['goc'] else 0.0
    # Lãi đang tích lũy là ước tính tại hôm nay, theo đúng quy tắc ngày/30 và mức tối thiểu 5.000đ/phiên.
    lai_hien_tai=Decimal(0);tu_map={}
    for r in active_rows:
        r['lai_uoc_tinh']=liquidation.estimated_interest(r,hom_nay)
        lai_hien_tai+=r['lai_uoc_tinh']
        key=str(r.get('safe') or '—');bucket=tu_map.setdefault(key,dict(tu=key,n=0,goc=Decimal(0),lai=Decimal(0)))
        bucket['n']+=1;bucket['goc']+=_d(r['principal_balance']);bucket['lai']+=r['lai_uoc_tinh']
    # ── 2. Tài sản đang giữ theo loại vàng + định giá theo giá KHBL ────────────────────────────
    gia = gia_vang()
    vang = db.all("""SELECT i.gold_code ma,COUNT(*) mon,COUNT(DISTINCT i.loan_id) phieu,COALESCE(SUM(i.net_weight),0) tl,
        COALESCE(SUM(i.valuation),0) dinh_gia FROM cd_loan_items i JOIN cd_loans l ON l.id=i.loan_id
        WHERE l.loan_state='ACTIVE' GROUP BY i.gold_code ORDER BY mon DESC""")
    tong_gt = Decimal(0); co_gia = False
    for v in vang:
        v['nhan'] = NHAN_VANG.get(str(v['ma']), str(v['ma'])); v['tl'] = _d(v['tl']); v['mon'] = int(v['mon']); v['phieu'] = int(v['phieu'])
        p = gia.get(str(v['ma']))
        v['gia'] = p[0] if p else None; v['gia_tri'] = (v['tl'] * p[0]).quantize(Decimal(1)) if p else None
        if v['gia_tri'] is not None:tong_gt += v['gia_tri']; co_gia = True
    # Gốc của riêng các phiếu CÓ định giá được (để LTV không so gốc toàn sổ với giá trị một phần).
    ma_co_gia = [m for m in gia if any(str(v['ma']) == m for v in vang)]
    goc_co_gia = _d(db.one("SELECT COALESCE(SUM(l.principal_balance),0) s FROM cd_loans l WHERE l.loan_state='ACTIVE' AND NOT EXISTS "
                           "(SELECT 1 FROM cd_loan_items i WHERE i.loan_id=l.id AND i.gold_code NOT IN (" + ','.join(['%s'] * len(ma_co_gia)) + "))",
                           ma_co_gia)['s']) if ma_co_gia else Decimal(0)
    # Giá trị thị trường của riêng các phiếu đó
    gt_co_gia = Decimal(0)
    if ma_co_gia:
        for r in db.all("SELECT i.gold_code ma,COALESCE(SUM(i.net_weight),0) tl FROM cd_loan_items i JOIN cd_loans l ON l.id=i.loan_id WHERE l.loan_state='ACTIVE' AND NOT EXISTS "
                        "(SELECT 1 FROM cd_loan_items j WHERE j.loan_id=l.id AND j.gold_code NOT IN (" + ','.join(['%s'] * len(ma_co_gia)) + ")) GROUP BY i.gold_code", ma_co_gia):
            if str(r['ma']) in gia:gt_co_gia += _d(r['tl']) * gia[str(r['ma'])][0]
    ltv = float(goc_co_gia / gt_co_gia) if gt_co_gia else None
    gia_ngay = max((p[1] for p in gia.values() if p[1]), default=None)
    gia_cu = bool(gia_ngay) and (hom_nay - parse_date(str(gia_ngay)[:10])).days > NGUONG['gia_vang_cu_ngay']
    # Phiếu LTV cao (gốc > 90% giá trị vàng) — chỉ xét phiếu định giá được trọn
    ltv_cao = []
    if ma_co_gia:
        rows = db.all("SELECT l.id,l.sku,l.principal_balance goc,l.due_at,i.gold_code ma,i.net_weight tl FROM cd_loans l JOIN cd_loan_items i ON i.loan_id=l.id "
                      "WHERE l.loan_state='ACTIVE' AND NOT EXISTS (SELECT 1 FROM cd_loan_items j WHERE j.loan_id=l.id AND j.gold_code NOT IN (" + ','.join(['%s'] * len(ma_co_gia)) + "))", ma_co_gia)
        gom = {}
        for r in rows:
            g = gom.setdefault(r['id'], dict(id=r['id'], sku=r['sku'], goc=_d(r['goc']), gt=Decimal(0), due_at=r['due_at']))
            g['gt'] += _d(r['tl']) * gia[str(r['ma'])][0]
        for g in gom.values():
            if g['gt'] > 0 and g['goc'] / g['gt'] > Decimal(str(NGUONG['ltv_cao'])):
                g['ltv'] = float(g['goc'] / g['gt']); ltv_cao.append(g)
        ltv_cao.sort(key=lambda g: -g['ltv'])
    # ── 3. Theo tủ ────────────────────────────────────────────────────────────────────────────
    tu=list(tu_map.values())
    for t in tu:t['pct'] = float(t['goc'] / a['goc'] * 100) if a['goc'] else 0.0
    tu.sort(key=lambda x:x['tu'])
    # ── 4. Dòng tiền kỳ đang xem — cùng nguồn với Thống kê / Giao dịch ─────────────────────────
    ky_data = sessions or live.sessions(dict(d1=str(d1), d2=str(d2)))
    ops = {g['status_id']: g for g in ky_data['groups']}
    ky_data['totals']['interest']=sum((_d(g['interest']) for k,g in ops.items() if k!=6),Decimal(0))
    ky_data['totals']['liquidation']=_d(ops.get(6,{}).get('received'))
    hoat_dong = [dict(nhan=live.OPS[k], n=int(ops[k]['count']) if k in ops else 0, tien=_d(ops[k]['amount']) if k in ops else Decimal(0),
                      lai=_d(ops[k]['interest']) if k in ops and k!=6 else Decimal(0), kind=k) for k in (1, 2, 3, 4, 5, 6, 7)]
    # Lãi thu ròng tháng này + 30 ngày trước (so sánh xu hướng)
    dau_thang = hom_nay.replace(day=1)
    thang = db.one("SELECT COALESCE(SUM(IF(operation_id=6,0,interest)),0) lai,COUNT(*) n FROM cd_loan_logs WHERE happened_at>=%s AND happened_at<%s AND operation_id<>8", (dau_thang, hom_nay + timedelta(days=1)))
    thang_truoc_dau = (dau_thang - timedelta(days=1)).replace(day=1)
    thang_truoc = db.one("SELECT COALESCE(SUM(IF(operation_id=6,0,interest)),0) lai,COUNT(*) n FROM cd_loan_logs WHERE happened_at>=%s AND happened_at<%s AND operation_id<>8", (thang_truoc_dau, dau_thang))
    # Cầm mới 30 ngày qua vs chuộc 30 ngày qua (sổ đang phình hay co)
    dong = db.one("SELECT COALESCE(SUM(IF(operation_id=1,1,0)),0) moi,COALESCE(SUM(IF(operation_id=1,principal_change,0)),0) moi_tien,"
                  "COALESCE(SUM(IF(operation_id IN (5,6),1,0)),0) dong,COALESCE(SUM(IF(operation_id IN (5,6),-principal_change,0)),0) dong_tien "
                  "FROM cd_loan_logs WHERE happened_at>=%s AND happened_at<%s AND operation_id<>8", (hom_nay - timedelta(days=29), hom_nay + timedelta(days=1)))
    # ── 5. Danh sách cần xử lý ────────────────────────────────────────────────────────────────
    def small_list(matches):
        rows=sorted(matches,key=lambda r:(r['due_at'],r['id']))[:8]
        return [dict(r,customer_name=liquidation._snapshot_name(r['customer_snapshot']),
                     qua=r['overdue'],goc=r['principal_balance']) for r in rows]
    sap_han=small_list(r for r in active_rows if -7<=r['overdue']<=0)
    qua_han=small_list(r for r in active_rows if r['overdue']>90)
    # Các mức nhắc/quá hạn đang cấu hình ở hệ SMS; báo cáo đọc cùng quy tắc để không sinh hai chuẩn khác nhau.
    rules=[];han_chot=67
    try:
        if db.one("SELECT COUNT(*) n FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='cd_sms_rules'")['n']:
            from . import sms
            qt=sms._doc_quy_tac();rules=sorted([r for r in qt['muc'] if r['active']],key=lambda r:r['days']);han_chot=qt['han_chot']
    except Exception:rules=[]
    if not rules:rules=[dict(label='Quá hạn mức 1',days=10),dict(label='Quá hạn mức 2',days=30),dict(label='Quá hạn mức 3',days=45),dict(label='Quá hạn mức 4',days=60)]
    muc_qua_han=[]
    for index,rule in enumerate(rules):
        start=int(rule['days']);stop=int(rules[index+1]['days']) if index+1<len(rules) else han_chot
        members=[r for r in active_rows if start<=r['overdue']<stop]
        muc_qua_han.append(dict(nhan=rule['label'],tu=start,den=stop-1,n=len(members),goc=sum((x['principal_balance'] for x in members),Decimal(0)),lai=sum((x['lai_uoc_tinh'] for x in members),Decimal(0))))
    older=[r for r in active_rows if r['overdue']>=han_chot]
    muc_qua_han.append(dict(nhan='Quá hạn dài ngày',tu=han_chot,den=None,n=len(older),
        goc=sum((r['principal_balance'] for r in older),Decimal(0)),lai=sum((r['lai_uoc_tinh'] for r in older),Decimal(0))))
    waiting={r['id'] for r in liquidation.reminder_lists()['waiting']}
    liquidation_rows=sorted((r for r in active_rows if r['id'] in waiting),key=lambda r:(-r['overdue'],r['id']))
    can_thanh_ly=[dict(id=r['id'],sku=r['sku'],customer_name=liquidation._snapshot_name(r['customer_snapshot']),
        phone=r['phone'],goc=r['principal_balance'],lai=r['lai_uoc_tinh'],days=r['overdue'],due_at=r['due_at']) for r in liquidation_rows]
    thanh_ly=dict(n=len(liquidation_rows),goc=sum((r['principal_balance'] for r in liquidation_rows),Decimal(0)),
                  lai=sum((r['lai_uoc_tinh'] for r in liquidation_rows),Decimal(0)),han_chot=han_chot)
    # ── 6. Nhận định & cảnh báo tự sinh ─────────────────────────────────────────────────────────
    canh_bao = []
    if a['qh3']:canh_bao.append(dict(muc='bad', tieu_de='%d phiếu quá hạn trên %d ngày · dư gốc %s' % (a['qh3'], NGUONG['qua_han_thanh_ly'], _vnd(a['qh3_goc'])),
                                     de_xuat='Rà từng phiếu: gọi khách lần cuối, chốt gia hạn hoặc lập thủ tục thanh lý — để lâu lãi dồn vượt giá trị vàng.', link=('OVERDUE', None)))
    if a['sap_han']:canh_bao.append(dict(muc='warn', tieu_de='%d phiếu đến hạn trong %d ngày tới · %s' % (a['sap_han'], NGUONG['sap_han_ngay'], _vnd(a['sap_han_goc'])),
                                         de_xuat='Nhắn/gọi khách trước ngày hẹn (danh sách bên dưới) — chủ động gia hạn giữ được lãi đều và tránh phát sinh quá hạn.'))
    if ltv is not None and ltv > NGUONG['ltv_cao']:canh_bao.append(dict(muc='bad', tieu_de='Tỷ lệ cho vay / giá trị vàng toàn sổ %.0f%%' % (ltv * 100),
                                                                          de_xuat='Đang cho vay sát giá vàng thu vào — giá giảm là lỗ khi thanh lý. Siết mức cầm với phiếu mới.'))
    if ltv_cao:canh_bao.append(dict(muc='warn', tieu_de='%d phiếu có dư gốc > %.0f%% giá trị vàng theo giá hôm nay' % (len(ltv_cao), NGUONG['ltv_cao'] * 100),
                                    de_xuat='Ưu tiên thu lãi/gia hạn các phiếu này; không cho cầm thêm trên cùng tài sản.'))
    if a['lai_lau']:canh_bao.append(dict(muc='warn', tieu_de='%d phiếu chưa thu lãi quá %d ngày · dư gốc %s' % (a['lai_lau'], NGUONG['lai_chua_thu_ngay'], _vnd(a['lai_lau_goc'])),
                                         de_xuat='Lãi dồn nhiều kỳ làm khách khó chuộc — đề xuất thu lãi từng kỳ, gia hạn ngắn.'))
    if gia_cu or not gia:canh_bao.append(dict(muc='warn', tieu_de='Giá vàng KHBL %s' % ('chưa đọc được' if not gia else 'cập nhật lần cuối %s' % str(gia_ngay)[:10]),
                                              de_xuat='Cập nhật giá thu vào ở Bán lẻ để định giá tài sản và LTV trên trang này đúng thực tế.'))
    if a['chua_kk']:canh_bao.append(dict(muc='info', tieu_de='%d phiếu đang cầm chưa nối khách KK' % a['chua_kk'],
                                         de_xuat='Vào Phiếu cũ → "Chưa nối khách KK" để gán đúng CustID; hồ sơ khách trên giấy in đang lấy từ bản lưu.'))
    if a['mat_bn']:canh_bao.append(dict(muc='info', tieu_de='%d phiếu đang báo mất biên nhận' % a['mat_bn'],
                                        de_xuat='Chỉ giao hàng khi có cam kết báo mất + CCCD khớp; mở khóa tại quầy bằng PassCode.'))
    pending = db.one("SELECT COUNT(*) n,COALESCE(SUM(p.value),0) goc FROM pawn p LEFT JOIN cd_loans l ON l.legacy_pawn_id=p.id WHERE p.status IN (1,2,3,4,7) AND l.id IS NULL")
    if pending and int(pending['n']):canh_bao.append(dict(muc='info', tieu_de='%d phiếu nguồn cũ chưa chuyển sang sổ mới · %s' % (int(pending['n']), _vnd(pending['goc'])),
                                                          de_xuat='Chưa tính vào số liệu trang này. Chuyển đổi có đối soát tại Phiếu cũ.'))
    nhan_dinh = []
    if a['goc']:
        nhan_dinh.append('Quá hạn chiếm <b>%.0f%%</b> dư gốc (%d/%d phiếu)%s.' % (float(a['qua_han_goc'] / a['goc'] * 100), a['qua_han'], a['n'],
                         ' — cao, cần lịch nhắc khách theo tuần' if a['qua_han'] > a['n'] * 0.25 else ''))
    if thang and thang_truoc and _d(thang_truoc['lai']):
        ch = float((_d(thang['lai']) - _d(thang_truoc['lai'])) / _d(thang_truoc['lai']) * 100)
        nhan_dinh.append('Lãi thu tháng này <b>%s</b> (%+.0f%% so với cả tháng trước %s).' % (_vnd(thang['lai']), ch, _vnd(thang_truoc['lai'])))
    if dong:
        nhan_dinh.append('30 ngày qua: cầm mới <b>%d</b> phiếu (%s) · chuộc/thanh lý <b>%d</b> (%s) → sổ %s.' % (
            int(dong['moi']), _vnd(dong['moi_tien']), int(dong['dong']), _vnd(dong['dong_tien']),
            'đang phình' if _d(dong['moi_tien']) > _d(dong['dong_tien']) else 'đang co lại'))
    if ltv is not None:nhan_dinh.append('Cho vay bằng <b>%.0f%%</b> giá trị vàng thu vào (giá KHBL), tính trên %s dư gốc định giá được.' % (ltv * 100, _vnd(goc_co_gia)))
    if a['lai_thap']:nhan_dinh.append('%d phiếu áp lãi dưới 3%%/tháng.' % a['lai_thap'])
    return dict(ky=ky, d366=str(hom_nay - timedelta(days=366)), a=a, tuoi_no=tuoi_no, vang=vang, tong_gt=tong_gt, co_gia=co_gia, ltv=ltv, gia_ngay=str(gia_ngay)[:10] if gia_ngay else None,
                ltv_cao=ltv_cao[:6], tu=tu, lai_hien_tai=lai_hien_tai, ky_data=ky_data, hoat_dong=hoat_dong, thang=thang, thang_truoc=thang_truoc, dong=dong,
                sap_han=sap_han, qua_han=qua_han, muc_qua_han=muc_qua_han, thanh_ly=thanh_ly, can_thanh_ly=can_thanh_ly,
                canh_bao=canh_bao, nhan_dinh=nhan_dinh, nguong=NGUONG)

def _vnd(v):return f'{_d(v):,.0f}'.replace(',', '.') + ' đ'


def _dashboard_flow(start,end):
    """Recorded cash flows; a liquidation book-interest figure is not earned interest."""
    rows=db.all('SELECT operation_id,COUNT(*) n,SUM(ABS(principal_change)) principal,SUM(interest) interest,SUM(received) received,SUM(paid) paid,SUM(cash_in) cash_in,SUM(bank_in) bank_in,SUM(cash_out) cash_out,SUM(bank_out) bank_out FROM ('+live.LOG_SQL+') t WHERE happened_at>=%s AND happened_at<%s AND operation_id<>8 GROUP BY operation_id',(start,end+timedelta(days=1)))
    flow={k:sum((_d(r[k]) for r in rows),Decimal(0)) for k in ('principal','received','paid','cash_in','bank_in','cash_out','bank_out')}
    flow['interest']=sum((_d(r['interest']) for r in rows if r['operation_id']!=6),Decimal(0))
    flow['liquidation']=sum((_d(r['received']) for r in rows if r['operation_id']==6),Decimal(0))
    flow['net']=flow['received']-flow['paid'];flow['count']=sum(int(r['n']) for r in rows)
    by_op={r['operation_id']:r for r in rows}
    flow['operations']=[dict(id=k,label=live.OPS[k],n=int(by_op.get(k,{}).get('n',0)),principal=_d(by_op.get(k,{}).get('principal')),interest=_d(by_op.get(k,{}).get('interest')) if k!=6 else Decimal(0)) for k in (1,2,3,4,5,6,7)]
    return flow


def dashboard_stats(d1,d2):
    """Compact current portfolio and selected-period cash ledger, without customer bridge calls."""
    from .domain import now
    from . import gold_prices, liquidation, loan_values
    stamp=now();day=stamp.date()
    rows=_portfolio()
    price_error=''
    try:prices={str(g['id']):g for g in gold_prices.options()}
    except BusinessError as exc:prices={};price_error=str(exc)
    loan_values.hydrate(rows,prices=prices)
    bands=[dict(label='Hẹn sau 7 ngày',key='ok',n=0,principal=Decimal(0)),dict(label='Hẹn trong 7 ngày',key='soon',n=0,principal=Decimal(0)),dict(label='Quá hẹn 1–30 ngày',key='warn',n=0,principal=Decimal(0)),dict(label='Quá hẹn 31–90 ngày',key='danger',n=0,principal=Decimal(0)),dict(label='Quá hẹn trên 90 ngày',key='late',n=0,principal=Decimal(0))]
    safes={str(i):dict(id=str(i),label=label,n=0,principal=Decimal(0),interest=Decimal(0),market=Decimal(0),unpriced=0) for i,label in ((1,'Tủ 18K'),(2,'Tủ 24K'),(3,'Tủ đồ lớn'))}
    principal=Decimal(0);interest=Decimal(0);market=Decimal(0);original=Decimal(0);covered_principal=Decimal(0)
    unpriced=0;missing_saved=0;risky=0;locked=0;unlinked=0
    for r in rows:
        balance=_d(r['principal_balance']);principal+=balance
        r['estimate']=liquidation.estimated_interest(r,day)
        interest+=r['estimate'];r['overdue']=(day-parse_date(r['due_at'])).days
        index=0 if r['overdue'] < -7 else 1 if r['overdue']<=0 else 2 if r['overdue']<=30 else 3 if r['overdue']<=90 else 4
        bands[index]['n']+=1;bands[index]['principal']+=balance
        r['customer_name']=liquidation._snapshot_name(r['customer_snapshot'])
        if r['asset_value_current'] is None:unpriced+=1
        else:
            market+=r['asset_value_current'];covered_principal+=balance
            risky+=int(balance>r['asset_value_current']*Decimal('.7'))
        if r['asset_value_old'] is None:missing_saved+=1
        else:original+=r['asset_value_old']
        locked+=int(live.lost_locked(r))
        unlinked+=int(not r['cust_id'])
        key=str(r['safe'] or 'other');bucket=safes.setdefault(key,dict(id=key,label='Chưa gán tủ',n=0,principal=Decimal(0),interest=Decimal(0),market=Decimal(0),unpriced=0))
        bucket['n']+=1;bucket['principal']+=balance;bucket['interest']+=r['estimate']
        if r['asset_value_current'] is None:bucket['unpriced']+=1
        else:bucket['market']+=r['asset_value_current']
    for band in bands:band['pct']=float(band['principal']/principal*100) if principal else 0
    reminders=liquidation.reminder_lists()
    eligible_ids={r['id'] for r in reminders['waiting']}
    candidates=[r for r in rows if r['id'] in eligible_ids]
    tables=db.one("SELECT COUNT(*) n FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME IN ('cd_liquidation_items','cd_liquidation_queue')")['n']
    pending=dict(n=0,principal=Decimal(0),interest=Decimal(0),queue=0)
    if tables==2:
        pending.update(db.one("SELECT COUNT(*) n,COALESCE(SUM(principal),0) principal,COALESCE(SUM(interest),0) interest FROM cd_liquidation_items WHERE status='CONFIRMED' AND realized_amount IS NULL"))
        pending['queue']=db.one("SELECT COUNT(*) n FROM cd_liquidation_queue WHERE status='PENDING'")['n']
    flow=_dashboard_flow(d1,d2)
    month_start=day.replace(day=1)
    monthly=flow if (d1==month_start and d2==day) else _dashboard_flow(month_start,day)
    recent=db.all('SELECT id,loan_id,sku,customer_name,phone,employee_name,operation_id,happened_at,cash,bank FROM ('+live.LOG_SQL+') t WHERE happened_at>=%s AND happened_at<%s AND operation_id<>8 ORDER BY happened_at DESC,id DESC LIMIT 6',(d1,d2+timedelta(days=1)))
    for r in recent:
        r['operation']=live.OPS.get(r['operation_id'],'Khác');r['net']=_d(r['cash'])+_d(r['bank']);r['when']=r['happened_at'].strftime('%d/%m %H:%M')
    actions=dict(overdue=sum(b['n'] for b in bands[2:]),due=bands[1]['n'],eligible=len(candidates),reminding=reminders['counts']['reminding'],locked=locked,risky=risky,unlinked=unlinked)
    focus=sorted(candidates,key=lambda r:(-r['overdue'],r['sku']))[:6]
    if not focus:focus=sorted((r for r in rows if r['overdue']>0),key=lambda r:(-r['overdue'],r['sku']))[:6]
    price_dates=[dict(name=g['name'],day=str(g['effective_at'])[:10]) for g in prices.values() if g.get('price') and g.get('effective_at')]
    return dict(price_dates=price_dates,stamp=stamp,active=len(rows),principal=principal,interest=interest,market=market,original=original,unpriced=unpriced,missing_saved=missing_saved,priced=len(rows)-unpriced,ltv=float(covered_principal/market*100) if market else None,
        bands=bands,safes=list(safes.values()),actions=actions,flow=flow,monthly=monthly,recent=recent,focus=focus,focus_eligible=bool(candidates),pending=pending,price_error=price_error,
        price_date=max((str(g.get('effective_at')) for g in prices.values() if g.get('price') and g.get('effective_at')),default=''),d1=str(d1),d2=str(d2))
