"""Extract only the printed CCCD identifier; do not decode or update QR profiles."""
import re
from .domain import BusinessError


def lookup_key(raw):
    value=str(raw or '').strip()
    if len(value)>8192:raise BusinessError('Chuỗi tìm khách quá dài.')
    if '|' in value:
        fields=value.split('|')
        if len(fields)<7 or not re.fullmatch(r'[0-9]{12}',fields[0].strip()) or not re.fullmatch(r'[0-9]{8}',fields[-1].strip()):
            raise BusinessError('QR CCCD chưa đủ hoặc sai định dạng. Quét lại hoặc nhập số CCCD.')
        return fields[0].strip()
    if len(value)>100:raise BusinessError('Từ khóa tìm khách tối đa 100 ký tự.')
    return value


def suggestion_rows(rows, query='', columns=('phone', 'phone2', 'phone3')):
    """One choice per phone, matched phone first; never mutate customer records."""
    key=lambda value: str(value or '').translate(str.maketrans('', '', ' .()-\t\r\n\u00a0'))
    term=key(query)
    numeric=bool(term) and term.isascii() and term.isdigit()
    choices=[]
    for row in rows:
        seen=set()
        for column in columns:
            phone=key(row.get(column))
            if not phone or phone in seen: continue
            seen.add(phone)
            rank=0 if numeric and phone==term else 1 if numeric and term in phone else 2
            choices.append((rank, dict(row, selected_phone=phone)))
        if not seen: choices.append((2, dict(row, selected_phone='')))
    return [row for _,row in sorted(choices,key=lambda pair:pair[0])]
