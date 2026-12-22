"""Back up khj_cd and add the batch liquidation confirmation tables only."""
import os
import sys
import subprocess
from datetime import datetime
from pathlib import Path
import pymysql
from dotenv import dotenv_values

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))

def main():
    if hasattr(sys.stdout,'reconfigure'):sys.stdout.reconfigure(encoding='utf-8',errors='replace')
    cfg=dotenv_values(ROOT/'.env')
    if not cfg.get('DB_PASSWORD'):raise SystemExit('Thiếu DB_PASSWORD; chưa thay đổi CSDL.')
    dbname=cfg.get('DB_NAME','')
    if dbname!='khj_cd':raise SystemExit('Migration này chỉ áp dụng cho CSDL khj_cd; chưa thay đổi CSDL.')
    dump=Path(r'D:\PYTHON\mysql8\bin\mysqldump.exe')
    if not dump.is_file():raise SystemExit('Không tìm thấy mysqldump; chưa thay đổi CSDL.')
    backups=ROOT/'backups';backups.mkdir(exist_ok=True)
    backup=backups/f"khj_cd_liquidation_{datetime.now():%Y%m%d_%H%M%S}.sql"
    conn=pymysql.connect(host=cfg['DB_HOST'],port=int(cfg['DB_PORT']),user=cfg['DB_USER'],password=cfg['DB_PASSWORD'],database=dbname,autocommit=True,charset='utf8mb4')
    with conn.cursor() as c:
        c.execute("SELECT TABLE_NAME FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE() AND TABLE_TYPE='BASE TABLE'")
        tables=[r[0] for r in c.fetchall()]
        if not tables:raise SystemExit('CSDL không có bảng; chưa thay đổi CSDL.')
        c.execute('LOCK TABLES '+','.join('`'+name.replace('`','``')+'` READ' for name in tables))
    env=os.environ.copy();env['MYSQL_PWD']=cfg['DB_PASSWORD']
    command=[str(dump),'--host='+cfg['DB_HOST'],'--port='+str(cfg['DB_PORT']),'--user='+cfg['DB_USER'],
      '--skip-lock-tables','--routines','--triggers','--hex-blob','--no-tablespaces','--set-gtid-purged=OFF',dbname]
    try:
        with backup.open('wb') as out:proc=subprocess.run(command,stdout=out,stderr=subprocess.PIPE,env=env,timeout=180)
    finally:
        with conn.cursor() as c:c.execute('UNLOCK TABLES')
    if proc.returncode or not backup.is_file() or backup.stat().st_size<1024:
        conn.close();raise SystemExit('Sao lưu thất bại; chưa thay đổi cấu trúc CSDL. '+proc.stderr.decode('utf-8','replace')[-500:])
    with conn.cursor() as c:
        c.execute("SELECT TABLE_NAME,ENGINE FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME IN ('cd_loans','cd_loan_logs','cd_payments')")
        engines={r[0]:r[1] for r in c.fetchall()}
    if len(engines)!=3 or any(engines.get(t)!='InnoDB' for t in ('cd_loans','cd_loan_logs','cd_payments')):
        conn.close();raise SystemExit('Thiếu bảng ledger InnoDB cần thiết; đã sao lưu, chưa tạo bảng thanh lý.')
    from khcd.live_schema import upgrade_liquidation, upgrade_continuity
    upgrade_liquidation(conn)
    upgrade_continuity(conn)
    conn.close()
    print('Đã tạo các bảng bổ sung cho xác nhận thanh lý.')
    print('Bản sao lưu:',backup)

if __name__=='__main__':main()
