import os
import uuid
from pathlib import Path
import pytest
import pymysql
from dotenv import dotenv_values
from khcd import auth
from django.contrib.auth.hashers import make_password
from khcd import create_app
from scripts.migrate import upgrade

@pytest.fixture(scope='session')
def mysql_config():
    path=os.environ.get('KHCD_TEST_ENV')
    if not path: pytest.skip('Set KHCD_TEST_ENV to a local admin config for isolated MySQL tests.')
    cfg=dotenv_values(path)
    name='khj_cd_test_'+uuid.uuid4().hex[:12]
    conn=pymysql.connect(host=cfg['DB_HOST'],port=int(cfg['DB_PORT']),user=cfg['DB_USER'],password=cfg['DB_PASSWORD'],autocommit=True,charset='utf8mb4')
    with conn.cursor() as c:
        c.execute(f'CREATE DATABASE `{name}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci')
        c.execute(f'CREATE DATABASE `{name}_auth` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci')
        c.execute('USE `'+name+'_auth`');c.execute(auth.AUTH_DDL)
        # Copy schema only. No real customer records enter the test database.
        for table in ('pawn','pawn_log','pawn_status'):
            c.execute(f'SHOW CREATE TABLE `{cfg["DB_NAME"]}`.`{table}`')
            ddl=c.fetchone()[1]
            c.execute('USE `'+name+'`');c.execute(ddl)
    with conn.cursor() as c:
        c.execute('SHOW CREATE TABLE khj_bl.document_contacts')
        ddl=c.fetchone()[1]
        c.execute('USE `'+name+'`');c.execute(ddl)
    with conn.cursor() as c:
        # Retired legacy tables are test fixtures only; never recreate in production.
        c.execute("CREATE TABLE customer (id INT AUTO_INCREMENT PRIMARY KEY,phone VARCHAR(20),name VARCHAR(255),cccd VARCHAR(30),addr VARCHAR(255),birthday DATE NULL,bday DATE NULL,created DATETIME NULL,updated DATETIME NULL,gender VARCHAR(20),note TEXT) ENGINE=InnoDB")
        c.execute("CREATE TABLE gold_price (id INT PRIMARY KEY,name VARCHAR(100),scut VARCHAR(20),unit VARCHAR(20),sort INT,value DECIMAL(18,0)) ENGINE=InnoDB")
    upgrade(conn)
    from khcd.loan_conversion import DDL as CONVERSION_DDL
    with conn.cursor() as c:
        for ddl in CONVERSION_DDL:c.execute(ddl)
    from khcd.live_schema import upgrade as live_upgrade
    live_upgrade(conn)
    with conn.cursor() as c:c.execute(auth.AUTH_DDL)
    with conn.cursor() as c:
        c.execute('''CREATE TABLE thau_nhom (
          id BIGINT AUTO_INCREMENT PRIMARY KEY,trn_ids JSON NOT NULL,bill_codes JSON NOT NULL,kieu JSON NOT NULL,
          cust_id VARCHAR(15) NOT NULL DEFAULT '',cust_name VARCHAR(200) NOT NULL DEFAULT '',emp_id VARCHAR(15) NOT NULL DEFAULT '',
          pay_method VARCHAR(10) NOT NULL DEFAULT 'cash',tien_mat DECIMAL(18,3) NOT NULL DEFAULT 0,tien_ck DECIMAL(18,3) NOT NULL DEFAULT 0,
          bu DECIMAL(18,3) NOT NULL DEFAULT 0,bot DECIMAL(18,3) NOT NULL DEFAULT 0,ghi_chu VARCHAR(300) NOT NULL DEFAULT '',
          ck_bank VARCHAR(12) NOT NULL DEFAULT '',ck_stk VARCHAR(40) NOT NULL DEFAULT '',ck_nd VARCHAR(60) NOT NULL DEFAULT '',
          ck_ten VARCHAR(100) NOT NULL DEFAULT '',anh_hinh1 LONGBLOB NULL,anh_hinh2 LONGBLOB NULL,anh_qr LONGBLOB NULL,
          created_at DATETIME(6) NOT NULL,user_id INT NULL,nghiep_vu VARCHAR(10) NOT NULL DEFAULT 'thau',INDEX(nghiep_vu)
        ) ENGINE=InnoDB''')
    with conn.cursor() as c:
        c.execute("INSERT INTO gold_price (id,name,scut,unit,sort) VALUES (1,'VÀNG 610','61','chỉ',1),(2,'VÀNG 9999','99','chỉ',2),(7,'Khác','#','#',7)")
        for i,label in [(1,'Cầm mới'),(4,'Gia hạn'),(5,'Chuộc đồ')]:c.execute('INSERT INTO pawn_status (id,name) VALUES (%s,%s)',(i,label))
    with conn.cursor() as c:
        c.execute('CREATE TABLE gold_prices (id BIGINT PRIMARY KEY AUTO_INCREMENT,gold_type VARCHAR(50),buy DECIMAL(15,0),effective_at DATETIME,is_current TINYINT) ENGINE=InnoDB')
        c.execute("INSERT INTO gold_prices(gold_type,buy,effective_at,is_current) VALUES ('9999',6000000,NOW(),1),('610',4000000,NOW(),1)")
    yield dict(cfg,DB_NAME=name,ZNS_DB=name,DOCUMENT_CONTACT_DB=name,GOLD_PRICE_DB=name,AUTH_SOURCE_DB=name+'_auth',THAU_NHOM_DB=name,DB_READ_ONLY=False,TESTING=True,SECRET_KEY='test-key-only',MIN_INTEREST_DAYS=1,CUSTOMER_MASTER='legacy',CD_LIVE='0')
    assert name.startswith('khj_cd_test_') and len(name)==24
    with conn.cursor() as c:
        c.execute('DROP DATABASE `'+name+'`')
        c.execute('DROP DATABASE `'+name+'_auth`')
    conn.close()

@pytest.fixture
def app(mysql_config):
    app=create_app(mysql_config)
    with app.app_context():
        from khcd import db
        for t in ('cd_kk_cache','thau_nhom','document_contacts','cd_liquidation_queue','cd_liquidation_items','cd_liquidation_batches','cd_payments','cd_loan_logs','cd_loan_items','cd_loans','khcd_pawn_photo','khcd_pawn_desk','khcd_event','khcd_customer_meta','khcd_pawn_meta','khcd_pawn_customer','pawn_log','pawn','customer'):
            db.execute('DELETE FROM '+t)
        db.execute('DELETE FROM gold_prices')
        db.execute("INSERT INTO gold_prices(gold_type,buy,effective_at,is_current) VALUES ('9999',6000000,NOW(),1),('610',4000000,NOW(),1)")
        db.execute('DELETE FROM auth_user')
        db.execute('DELETE FROM '+auth.source_table())
        db.execute('INSERT INTO '+auth.source_table()+''' (id,username,password,first_name,last_name,email,is_active,is_staff,is_superuser,date_joined)
          VALUES (1,'khj_admin',%s,'Test','Admin','',1,1,1,UTC_TIMESTAMP())''',(make_password('test-pass'),))
        auth.sync_all()
    from khcd.views import attempts
    attempts.clear()
    return app

@pytest.fixture
def client(app):
    c=app.test_client()
    with app.app_context():
        user=auth.sync_user(username='khj_admin');signature=auth.session_signature(user)
    with c.session_transaction() as s:
        s.update(user='khj_admin',user_id=1,auth_version=1,auth_signature=signature,csrf='token')
    return c
