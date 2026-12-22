"""Back up the live ledger and add the two inventory-only tables."""
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pymysql
from dotenv import dotenv_values


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from khcd.live_schema import upgrade_inventory


def main():
    config = dotenv_values(ROOT / '.env')
    if config.get('DB_NAME') != 'khj_cd' or not config.get('DB_PASSWORD'):
        raise SystemExit('Cần cấu hình CSDL khj_cd trước khi tạo bảng kiểm kê.')
    dump = Path(r'D:\PYTHON\mysql8\bin\mysqldump.exe')
    if not dump.is_file():
        raise SystemExit('Không tìm thấy công cụ sao lưu MySQL.')
    folder = ROOT / 'backups'
    folder.mkdir(exist_ok=True)
    backup = folder / f'khj_cd_inventory_{datetime.now():%Y%m%d_%H%M%S_%f}.sql'
    command = [str(dump), '--host=' + config['DB_HOST'], '--port=' + config['DB_PORT'],
               '--user=' + config['DB_USER'], '--single-transaction', '--skip-lock-tables', '--hex-blob',
               '--no-tablespaces', '--set-gtid-purged=OFF', config['DB_NAME']]
    with backup.open('xb') as stream:
        result = subprocess.run(command, stdout=stream, stderr=subprocess.PIPE,
                                env={**os.environ, 'MYSQL_PWD': config['DB_PASSWORD']}, timeout=240)
    if result.returncode or backup.stat().st_size < 1024:
        raise SystemExit('Sao lưu thất bại. Chưa tạo bảng kiểm kê.')
    with pymysql.connect(host=config['DB_HOST'], port=int(config['DB_PORT']), user=config['DB_USER'],
                         password=config['DB_PASSWORD'], database=config['DB_NAME'], autocommit=True) as conn:
        upgrade_inventory(conn)
    print('Đã tạo bảng kiểm kê. Bản sao lưu:', backup)


if __name__ == '__main__':
    main()
