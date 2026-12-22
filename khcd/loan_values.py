"""Read-only asset values for loan and transaction lists; batch reads only."""
from decimal import Decimal
from . import db, gold_prices
from .domain import BusinessError, money


def _number(value):
    return format(Decimal(str(value)), 'f').rstrip('0').rstrip('.') if Decimal(str(value)) % 1 else str(int(Decimal(str(value))))


def _cash(value):
    return f'{value:,.0f}'.replace(',', '.') + ' đ'


def hydrate(rows, key='id', prices=None):
    if not rows:return
    ids=list(dict.fromkeys(r[key] for r in rows))
    items=db.all('SELECT loan_id,line_no,gold_code,description,unit,net_weight,unit_price,valuation FROM cd_loan_items WHERE loan_id IN ('+','.join(['%s']*len(ids))+') ORDER BY loan_id,line_no',ids)
    price_error=''
    if prices is None:
        try:prices={str(g['id']):g for g in gold_prices.options()}
        except BusinessError as exc:prices={};price_error=str(exc)
    grouped={lid:[] for lid in ids}
    for item in items:grouped[item['loan_id']].append(item)
    values={}
    for lid,assets in grouped.items():
        old=Decimal(0);current=Decimal(0);old_lines=[];current_lines=[];old_ok=bool(assets);current_ok=bool(assets)
        if not assets:old_lines.append('Chưa có dữ liệu món hàng');current_lines.append('Chưa có dữ liệu món hàng')
        for item in assets:
            code=str(item['gold_code']);weight=Decimal(str(item['net_weight'] or 0));label='['+code+'] '+item['description']
            if code=='KHAC':
                if item['valuation'] is None:old_ok=False;old_lines.append(label+': thiếu định giá lúc cầm')
                else:old+=Decimal(str(item['valuation']));old_lines.append(label+': định giá tay '+_cash(item['valuation']))
                current_ok=False;current_lines.append(label+': chưa có giá hiện tại cho món KHÁC');continue
            if item['unit_price'] is None or item['unit_price']<=0 or weight<=0:
                old_ok=False;old_lines.append(label+': thiếu trọng lượng hoặc đơn giá lúc cầm')
            else:
                value=money(weight*item['unit_price']);old+=value
                old_lines.append(label+': '+_number(weight)+' '+(item['unit'] or '')+' × '+_cash(item['unit_price'])+' = '+_cash(value))
            gold=prices.get(code)
            if not gold or not gold.get('price') or weight<=0 or (item['unit'] and item['unit']!=gold['unit']):
                current_ok=False;current_lines.append(label+': '+(price_error or 'thiếu giá hiện tại / trọng lượng hoặc đơn vị không khớp'))
            else:
                value=money(weight*Decimal(str(gold['price'])));current+=value
                current_lines.append(label+': '+_number(weight)+' '+gold['unit']+' × '+_cash(gold['price'])+' = '+_cash(value))
        values[lid]=dict(asset_value_old=money(old) if old_ok else None,asset_value_current=money(current) if current_ok else None,
            asset_value_old_title='Giá trị lúc cầm; TL vàng × giá lúc cầm\n'+'\n'.join(old_lines),
            asset_value_current_title='Giá trị hiện tại; TL vàng × giá hiện tại\n'+'\n'.join(current_lines))
    for row in rows:row.update(values[row[key]])
