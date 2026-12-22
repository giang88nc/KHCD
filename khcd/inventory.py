"""Physical bag inventory. One receipt identifies one bag."""
from contextlib import contextmanager
from datetime import date, timedelta
from threading import BoundedSemaphore, Condition
from uuid import UUID, uuid4

from flask import Blueprint, abort, request, send_file, session
from pymysql.err import IntegrityError

from . import db, live_loans, loan_conversion, loans, pawn_desk, sms
from .domain import ACTIVE, BusinessError, now, today
from .xlsx import workbook


bp = Blueprint('inventory', __name__, url_prefix='/camdo/bien-nhan/kiem-ke')
SAFES = {'1': 'Tủ 18K', '2': 'Tủ 24K', '3': 'Tủ đồ lớn'}
SCOPES = {'all': 'Tất cả tủ', **SAFES, 'unassigned': 'Chưa gán tủ'}
LOAN_ROWS = '''SELECT l.id, l.sku, l.safe, l.loan_state, l.due_at, l.receipt_lost,
    i.line_no, i.gold_code, i.description, i.gross_weight, i.net_weight, i.unit
    FROM cd_loans l LEFT JOIN cd_loan_items i ON i.loan_id=l.id'''
_changes = Condition()
_change_version = 0
# Waitress has eight workers. Leave at least five available for scans and the rest of KHCD.
_watch_slots = BoundedSemaphore(3)
_watch_seconds = 12


def _notify_watchers():
    global _change_version
    with _changes:
        _change_version += 1
        _changes.notify_all()


def _wait_for_change(version):
    if not _watch_slots.acquire(blocking=False):
        return False
    try:
        db.close()
        with _changes:
            _changes.wait_for(lambda: _change_version != version, timeout=_watch_seconds)
        return True
    finally:
        _watch_slots.release()


@bp.before_request
def guard():
    agent = request.user_agent.string.lower()
    if request.headers.get('Sec-CH-UA-Mobile') == '?1' or any(
        platform in agent for platform in ('android', 'iphone', 'ipad', 'ipod', 'windows phone', 'mobile')
    ):
        return {'error': 'Kiểm kê cầm đồ thực hiện trên máy tính tại quầy.'}, 403
    if not live_loans.enabled():
        return {'error': 'Chưa bật vận hành sổ SQL mới.'}, 503
    tables = db.one("""SELECT COUNT(*) n FROM information_schema.TABLES
        WHERE TABLE_SCHEMA=DATABASE() AND ENGINE='InnoDB'
        AND TABLE_NAME IN ('cd_inventory_sessions','cd_inventory_bags')""")
    if tables['n'] != 2:
        return {'error': 'Chưa tạo bảng kiểm kê cầm đồ.'}, 503


@bp.errorhandler(BusinessError)
def business_error(error):
    return {'error': str(error)}, 400


@bp.errorhandler(404)
def missing_session(_error):
    return {'error': 'Phiên kiểm kê đã bị xóa hoặc không còn tồn tại.', 'gone': True}, 404


def _resumable(row):
    return row['closed_at'] is None and row['started_at'].date() >= today() - timedelta(days=2)


def _session_data(row):
    return {**row, 'scope_label': SCOPES[row['scope']], 'editable': _resumable(row),
            'started_at': loans.stamp(row['started_at']), 'updated_at': loans.stamp(row['updated_at']),
            'closed_at': loans.stamp(row['closed_at']) if row['closed_at'] else None}


def _get_session(sid, lock=False):
    row = db.one('SELECT * FROM cd_inventory_sessions WHERE id=%s' + (' FOR UPDATE' if lock else ''), (sid,))
    if row is None:
        abort(404)
    return row


def _safe_key(value):
    key = str(value or '').strip()
    return key if key in SAFES else 'unassigned'


def _loan_details(rows):
    result = {}
    for row in rows:
        info = result.get(row['id'])
        if info is None:
            safe = _safe_key(row['safe'])
            state = row['loan_state']
            overdue = loans.overdue_days(row)
            status = 'Quá hạn' if overdue else loan_conversion.LABEL.get(state, 'Chưa rõ trạng thái')
            warnings = []
            if row['receipt_lost']:
                warnings.append('Báo mất biên nhận')
            if safe == 'unassigned':
                warnings.append('Chưa gán tủ')
            info = result[row['id']] = dict(id=row['id'], sku=row['sku'], safe=safe, state=state,
                                           status=status, overdue_days=overdue, items=[], warnings=warnings)
        if row['line_no'] is None:
            info['warnings'].append('Chưa có chi tiết tài sản hoặc trọng lượng')
            continue
        code = str(row['gold_code'] or '').strip().upper()
        description = row['description'] or 'Món ' + str(row['line_no'])
        weight = None
        if code in ('KHAC', 'KHÁC', '7', '#'):
            info['warnings'].append(f'{description} · Tài sản khác (không phải vàng)')
        elif row['net_weight'] is None or row['net_weight'] <= 0:
            info['warnings'].append(f'{description} · Không xác định trọng lượng vàng')
        else:
            weight = format(row['net_weight'].normalize(), 'f')
            if not row['unit']:
                info['warnings'].append(f'{description} · Chưa xác định đơn vị trọng lượng')
        info['items'].append(dict(description=description, code=code, weight=weight, unit=row['unit']))
    return result


def _lookup(raw):
    match_type, value = pawn_desk.receipt_key(raw, request.host.split(':')[0])
    field = {'sku': 'l.sku', 'id': 'l.legacy_pawn_id', 'new_id': 'l.id'}[match_type]
    rows = db.all(LOAN_ROWS + f' WHERE {field}=%s ORDER BY i.line_no', (value,))
    if rows:
        return 'SQL', next(iter(_loan_details(rows).values()))
    if match_type != 'new_id':
        field = 'sku' if match_type == 'sku' else 'id'
        legacy = db.all(f'SELECT id, sku, safe, status, date3 FROM pawn WHERE {field}=%s LIMIT 2', (value,))
        if len(legacy) > 1:
            raise BusinessError('Mã trùng nhiều phiếu cũ. Cần đối chiếu bằng số ID phiếu.')
        if legacy:
            row = legacy[0]
            state = loan_conversion.STATE.get(row['status'], '')
            warnings = ['Phiếu nguồn cũ chưa chuyển sang sổ SQL mới']
            if row['status'] == 7:
                warnings.append('Báo mất biên nhận')
            due = row['date3'] if isinstance(row['date3'], date) else None
            return 'LEGACY', dict(id=row['id'], sku=row['sku'], safe=_safe_key(row['safe']),
                                  state=state, status=loan_conversion.LABEL.get(state, 'Chưa rõ trạng thái'),
                                  overdue_days=loans.overdue_days(dict(loan_state=state, due_at=due)),
                                  items=[], warnings=warnings)
    raise BusinessError('Không tìm thấy mã trong sổ biên nhận. Kiểm tra tem hoặc nhập lại mã.')


def _bag(row):
    snapshot = loans.decoded(row['snapshot'], {})
    seen = loans.decoded(row['observation'], None)
    info = seen or snapshot
    return dict(source=row['source'], id=row['loan_id'], sku=row['sku'], expected=bool(row['expected']),
                safe=SCOPES[info['safe']], original_safe=SCOPES[snapshot['safe']], status=info['status'],
                overdue_days=info.get('overdue_days'), liquidation_days=None,
                items=info['items'], warnings=info['warnings'], method=row['method'],
                checked_at=loans.stamp(row['checked_at']) if row['checked_at'] else None,
                checked_by=row['checked_by'], check_key=seen.get('check_key') if seen else None)


def _annotate_reminders(bags):
    checked = {bag['id']: bag for bag in bags if bag['checked_at'] and bag['source'] == 'SQL'}
    flags = sms.nhac_kiem_ke(tuple(checked))
    for lid, bag in checked.items():
        current = flags.get(lid, {})
        bag.update(overdue_days=current.get('overdue_days'), liquidation_days=current.get('liquidation_days'),
                   liquidation_cutoff=current.get('liquidation_cutoff'),
                   reminder_status=loan_conversion.LABEL.get(current.get('loan_state')))


def _bags(sid):
    bags = [_bag(row) for row in db.all('''SELECT * FROM cd_inventory_bags
        WHERE session_id=%s ORDER BY checked_at DESC, sku, loan_id''', (sid,))]
    _annotate_reminders(bags)
    return bags


@contextmanager
def _inventory_read():
    """Read inventory rows and their counts at the same committed revision."""
    conn = db.db()
    with conn.cursor() as cursor:
        cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ')
        cursor.execute('START TRANSACTION READ ONLY')
    try:
        yield
    finally:
        conn.rollback()


def _snapshot(sid):
    with _inventory_read():
        return {'session': _session_data(_get_session(sid)), 'bags': _bags(sid)}


def _history_counts(ids):
    counts = {sid: dict(checked=0, missing=0, total=0, liquidation=0) for sid in ids}
    if not counts:
        return counts
    for row in db.all('''SELECT session_id, COUNT(*) total, SUM(checked_at IS NOT NULL) checked
        FROM cd_inventory_bags WHERE session_id IN %s AND expected=1 GROUP BY session_id''', (ids,)):
        total, checked = int(row['total']), int(row['checked'])
        counts[row['session_id']].update(total=total, checked=checked, missing=total - checked)
    checked = db.all("""SELECT session_id, loan_id FROM cd_inventory_bags
        WHERE session_id IN %s AND source='SQL' AND checked_at IS NOT NULL""", (ids,))
    flags = sms.nhac_kiem_ke(tuple({row['loan_id'] for row in checked}))
    for row in checked:
        if flags.get(row['loan_id'], {}).get('liquidation_days') is not None:
            counts[row['session_id']]['liquidation'] += 1
    return counts


@bp.get('')
def history():
    before = request.args.get('before', type=int)
    bound = '' if before is None else ' AND id<%s'
    params = (today(),) if before is None else (today(), before)
    with _inventory_read():
        rows = db.all('''SELECT * FROM cd_inventory_sessions
            WHERE started_at >= DATE_SUB(%s, INTERVAL 3 MONTH)''' + bound + ' ORDER BY id DESC LIMIT 26', params)
        if not rows and before is None:
            rows = db.all('SELECT * FROM cd_inventory_sessions ORDER BY started_at DESC, id DESC LIMIT 1')
        page = rows[:25]
        counts = _history_counts(tuple(row['id'] for row in page))
        return {'sessions': [dict(_session_data(row), counts=counts[row['id']]) for row in page],
                'more': len(rows) > 25}


@bp.post('')
def start():
    scope = request.form.get('scope')
    if scope not in SCOPES:
        raise BusinessError('Chọn tủ kiểm kê hợp lệ.')
    try:
        key = str(UUID(request.form.get('request_key', '')))
    except ValueError:
        raise BusinessError('Không xác định được yêu cầu mở phiên.') from None
    try:
        with db.transaction():
            stamp = now()
            sid = db.execute('''INSERT INTO cd_inventory_sessions
                (request_key,scope,started_at,updated_at,created_by,created_username)
                VALUES (%s,%s,%s,%s,%s,%s)''', (key, scope, stamp, stamp, session['user_id'], session['user']))
            items = _loan_details(db.all(LOAN_ROWS + " WHERE l.loan_state='ACTIVE' ORDER BY l.id,i.line_no"))
            values = [(sid, item['id'], item['sku'], loan_conversion.packed(item)) for item in items.values()
                      if scope in ('all', item['safe'])]
            with db.db().cursor() as cursor:
                cursor.executemany('''INSERT INTO cd_inventory_bags
                    (session_id,source,loan_id,sku,expected,snapshot) VALUES (%s,'SQL',%s,%s,1,%s)''', values)
            pending = db.one('''SELECT COUNT(*) n FROM pawn p LEFT JOIN cd_loans l ON l.legacy_pawn_id=p.id
                WHERE p.status IN %s AND l.id IS NULL''', (ACTIVE,))['n']
            db.execute('UPDATE cd_inventory_sessions SET legacy_pending=%s WHERE id=%s', (pending, sid))
    except IntegrityError as error:
        row = db.one('SELECT id FROM cd_inventory_sessions WHERE request_key=%s AND created_by=%s AND scope=%s',
                     (key, session['user_id'], scope))
        if error.args[0] != 1062 or row is None:
            raise
        sid = row['id']
    return _snapshot(sid)


@bp.get('/<int:sid>')
def detail(sid):
    revision = request.args.get('revision', type=int)
    if revision is None:
        return _snapshot(sid)
    with _changes:
        version = _change_version
    row = _get_session(sid)
    if row['revision'] != revision:
        return _snapshot(sid)
    if request.args.get('wait') == '1' and _resumable(row):
        if not _wait_for_change(version):
            return {'session': _session_data(row), 'retry_ms': 500}
        row = _get_session(sid)
        if row['revision'] != revision:
            return _snapshot(sid)
    return {'session': _session_data(row)}


def _scan(row):
    source, info = _lookup(request.form.get('code', ''))
    method = request.form.get('method')
    if method not in ('scanner', 'manual'):
        raise BusinessError('Chọn cách ghi nhận mã.')
    ident = (row['id'], source, info['id'])
    where = ' WHERE session_id=%s AND source=%s AND loan_id=%s'
    saved = db.one('SELECT * FROM cd_inventory_bags' + where, ident)
    if saved and saved['checked_at']:
        bag = _bag(saved)
        _annotate_reminders([bag])
        return bag, True
    if row['scope'] not in ('all', info['safe']):
        info['warnings'].append('Vị trí theo sổ khác tủ đang kiểm')
    if info['state'] != 'ACTIVE':
        info['warnings'].append('Phiếu hiện không còn ở trạng thái đang cầm')
    if saved is None:
        info['warnings'].append('Ngoài danh sách tại lúc mở phiên')
        db.execute('''INSERT INTO cd_inventory_bags (session_id,source,loan_id,sku,expected,snapshot)
            VALUES (%s,%s,%s,%s,0,%s)''', (*ident, info['sku'], loan_conversion.packed(info)))
    elif loans.decoded(saved['snapshot'], {})['safe'] != info['safe']:
        info['warnings'].append('Tủ theo sổ đã đổi sau khi mở phiên')
    info['check_key'] = uuid4().hex
    db.execute('''UPDATE cd_inventory_bags SET observation=%s,checked_at=%s,checked_by=%s,method=%s''' + where,
               (loan_conversion.packed(info), now(), session['user'], method, *ident))
    bag = _bag(db.one('SELECT * FROM cd_inventory_bags' + where, ident))
    _annotate_reminders([bag])
    return bag, False


def _remove(sid):
    source = request.form.get('source')
    lid = request.form.get('loan_id', type=int)
    if source not in ('SQL', 'LEGACY') or not lid:
        raise BusinessError('Không xác định được mã cần bỏ.')
    ident = (sid, source, lid)
    db.execute('DELETE FROM cd_inventory_bags WHERE session_id=%s AND source=%s AND loan_id=%s AND expected=0', ident)
    db.execute('''UPDATE cd_inventory_bags SET observation=NULL,checked_at=NULL,checked_by=NULL,method=NULL
        WHERE session_id=%s AND source=%s AND loan_id=%s AND expected=1''', ident)
    saved = db.one('SELECT * FROM cd_inventory_bags WHERE session_id=%s AND source=%s AND loan_id=%s', ident)
    return {'bag': _bag(saved) if saved else None, 'source': source, 'loan_id': lid}


@bp.post('/<int:sid>/<action>')
def change(sid, action):
    if action not in ('scan', 'remove', 'clear', 'close'):
        return {'error': 'Thao tác kiểm kê không hợp lệ.'}, 404
    with db.transaction():
        row = _get_session(sid, lock=True)
        if not _resumable(row):
            return {'error': 'Phiên đã chốt hoặc hết hạn kiểm tiếp.', 'stale': True}, 409
        revision = request.form.get('revision', type=int)
        if revision is None or not row['clear_revision'] <= revision <= row['revision']:
            return {'error': 'Phiên đã đổi. Kiểm tra lại danh sách trước khi thao tác.', 'stale': True}, 409
        # Independent scans can share one revision. Changes that remove results or
        # finalize the session still require the exact revision seen by the operator.
        if action != 'scan' and revision != row['revision']:
            return {'error': 'Máy khác vừa cập nhật phiên. Kiểm tra lại kết quả rồi thực hiện lại.', 'stale': True}, 409
        result = {}
        if action == 'scan':
            bag, duplicate = _scan(row)
            if duplicate:
                return {'bag': bag, 'duplicate': True, 'session': _session_data(row)}
            result['bag'] = bag
        elif action == 'remove':
            result = _remove(sid)
        elif action == 'clear':
            db.execute('DELETE FROM cd_inventory_bags WHERE session_id=%s AND expected=0', (sid,))
            db.execute('''UPDATE cd_inventory_bags SET observation=NULL,checked_at=NULL,checked_by=NULL,method=NULL
                WHERE session_id=%s AND expected=1''', (sid,))
            db.execute('UPDATE cd_inventory_sessions SET clear_revision=%s WHERE id=%s', (row['revision'] + 1, sid))
        else:
            db.execute('UPDATE cd_inventory_sessions SET closed_at=%s,closed_by=%s WHERE id=%s', (now(), session['user'], sid))
        db.execute('UPDATE cd_inventory_sessions SET revision=revision+1,updated_at=%s WHERE id=%s', (now(), sid))
        result['session'] = _session_data(_get_session(sid))
        if action == 'clear':
            result['bags'] = _bags(sid)
    _notify_watchers()
    return result


@bp.post('/<int:sid>/delete')
def delete_draft(sid):
    with db.transaction():
        row = _get_session(sid, lock=True)
        if row['closed_at'] is not None:
            return {'error': 'Phiên đã chốt. Chỉ xóa được phiên chưa chốt.', 'stale': True}, 409
        if row['revision'] != request.form.get('revision', type=int):
            return {'error': 'Phiên vừa có thay đổi. Kiểm tra lại kết quả trước khi xóa.', 'stale': True}, 409
        db.execute('DELETE FROM cd_inventory_bags WHERE session_id=%s', (sid,))
        db.execute('DELETE FROM cd_inventory_sessions WHERE id=%s', (sid,))
    _notify_watchers()
    return {'deleted': sid}


@bp.get('/<int:sid>/excel')
def export(sid):
    snapshot = _snapshot(sid)
    row, bags = snapshot['session'], snapshot['bags']
    headers = ('Mã biên nhận', 'Tủ lúc mở phiên', 'Tủ theo sổ', 'Tình trạng phiếu', 'Phạm vi', 'Tài sản',
               'Thông tin đặc biệt', 'Giờ ghi nhận', 'Người kiểm', 'Phương thức')
    groups = {True: [headers], False: [headers]}
    for bag in bags:
        items = ', '.join(item['description'] + (' · ' + item['weight'] + ' ' + (item['unit'] or '')
                         if item['weight'] else '') for item in bag['items'])
        groups[bool(bag['checked_at'])].append((bag['sku'], bag['original_safe'], bag['safe'], bag['status'],
            'Theo sổ lúc mở' if bag['expected'] else 'Ngoài danh sách', items, ' · '.join(bag['warnings']),
            bag['checked_at'], bag['checked_by'], {'manual': 'Nhập tay', 'scanner': 'Máy quét'}.get(bag['method'])))
    widths = (23, 20, 20, 20, 24, 37, 52, 24, 20, 18)
    summary = [('Phiên kiểm kê', 'Phạm vi', 'Mở phiên', 'Người mở', 'Giờ chốt', 'Người chốt', 'Phiếu cũ cần xác minh'),
               (sid, row['scope_label'], row['started_at'], row['created_username'], row['closed_at'], row['closed_by'], row['legacy_pending'])]
    stream = workbook([('Phiên kiểm kê', summary, (18, 22, 23, 19, 23, 19, 27), {0, 6}),
                       ('Đã kiểm', groups[True], widths, set()), ('Chưa kiểm', groups[False], widths, set())])
    return send_file(stream, as_attachment=True, download_name=f'Kiem_ke_cam_do_{sid}.xlsx',
                     mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
