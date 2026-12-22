"""Additive upgrade for native loans. Never modify legacy business rows."""
def upgrade(conn):
    with conn.cursor() as c:
        c.execute('ALTER TABLE cd_loans MODIFY legacy_pawn_id INT NULL')
        c.execute('ALTER TABLE cd_loan_logs MODIFY legacy_log_id INT NULL')
        changes={'cd_loans':{'version':'INT NOT NULL DEFAULT 0','count_print':'INT UNSIGNED NOT NULL DEFAULT 0'},'cd_loan_logs':{
          'request_key':'VARCHAR(64) NULL','note':'VARCHAR(255) NULL','actor_id':'BIGINT NULL',
          'employee_id':'VARCHAR(30) NULL','employee_name':'VARCHAR(255) NULL','reverses_log_id':'BIGINT NULL'}}
        for table,cols in changes.items():
            c.execute('SHOW COLUMNS FROM '+table);names={r[0] if not isinstance(r,dict) else r['Field'] for r in c.fetchall()}
            for name,typ in cols.items():
                if name not in names:c.execute('ALTER TABLE '+table+' ADD COLUMN '+name+' '+typ)
        c.execute('SHOW INDEX FROM cd_loan_logs');indexes={r[2] if not isinstance(r,dict) else r['Key_name'] for r in c.fetchall()}
        if 'uq_cd_request' not in indexes:c.execute('ALTER TABLE cd_loan_logs ADD UNIQUE KEY uq_cd_request(request_key)')
        if 'uq_cd_reverse' not in indexes:c.execute('ALTER TABLE cd_loan_logs ADD UNIQUE KEY uq_cd_reverse(reverses_log_id)')
    upgrade_payments(conn)
    upgrade_liquidation(conn)
    upgrade_inventory(conn)
    upgrade_continuity(conn)


def upgrade_continuity(conn):
    """Add only operational metadata. Never rewrite a receipt, payment or notice."""
    with conn.cursor() as cur:
        cur.execute("SHOW COLUMNS FROM cd_liquidation_queue LIKE 'scan_version'")
        if not cur.fetchone():
            cur.execute("ALTER TABLE cd_liquidation_queue ADD COLUMN scan_version INT NULL, ALGORITHM=INSTANT")
        cur.execute("""CREATE TABLE IF NOT EXISTS cd_kk_cache (
            category VARCHAR(12) NOT NULL, ref_id VARCHAR(40) NOT NULL,
            payload JSON NOT NULL, synced_at DATETIME NOT NULL,
            PRIMARY KEY (category,ref_id), INDEX ix_cache_time(category,synced_at)
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci""")


def upgrade_inventory(conn):
    statements = (
        '''CREATE TABLE IF NOT EXISTS cd_inventory_sessions (
            id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
            request_key CHAR(36) NOT NULL UNIQUE,
            scope VARCHAR(16) NOT NULL,
            started_at DATETIME NOT NULL,
            updated_at DATETIME NOT NULL,
            created_by BIGINT NOT NULL,
            created_username VARCHAR(150) NOT NULL,
            closed_at DATETIME NULL,
            closed_by VARCHAR(150) NULL,
            legacy_pending INT UNSIGNED NOT NULL DEFAULT 0,
            revision INT UNSIGNED NOT NULL DEFAULT 0,
            clear_revision INT UNSIGNED NOT NULL DEFAULT 0
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci''',
        '''CREATE TABLE IF NOT EXISTS cd_inventory_bags (
            session_id BIGINT NOT NULL,
            source VARCHAR(8) NOT NULL,
            loan_id BIGINT NOT NULL,
            sku VARCHAR(255) NOT NULL,
            expected TINYINT NOT NULL,
            snapshot JSON NOT NULL,
            observation JSON NULL,
            checked_at DATETIME NULL,
            checked_by VARCHAR(150) NULL,
            method VARCHAR(8) NULL,
            PRIMARY KEY (session_id,source,loan_id),
            CONSTRAINT fk_cd_inventory_session FOREIGN KEY (session_id) REFERENCES cd_inventory_sessions(id)
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci''',
    )
    with conn.cursor() as cursor:
        for sql in statements:
            cursor.execute(sql)
        cursor.execute("SHOW COLUMNS FROM cd_inventory_sessions LIKE 'clear_revision'")
        if cursor.fetchone() is None:
            cursor.execute('ALTER TABLE cd_inventory_sessions ADD COLUMN clear_revision INT UNSIGNED NOT NULL DEFAULT 0')


def upgrade_liquidation(conn):
    """Shared confirmation board and non-revenue batch log for gold liquidation."""
    ddl=[
'''CREATE TABLE IF NOT EXISTS cd_liquidation_batches (
 id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY, confirmation_date DATE NOT NULL,
 status VARCHAR(16) NOT NULL DEFAULT 'CONFIRMED', loan_count INT UNSIGNED NOT NULL DEFAULT 0,
 principal_total DECIMAL(18,0) NOT NULL DEFAULT 0, interest_total DECIMAL(18,0) NOT NULL DEFAULT 0,
 realized_total DECIMAL(18,0) NOT NULL DEFAULT 0, created_by BIGINT NULL,
 created_username VARCHAR(150) NOT NULL DEFAULT '', created_at DATETIME NOT NULL,
 updated_by BIGINT NULL, updated_at DATETIME NOT NULL,
 UNIQUE KEY uq_cd_liquidation_day(confirmation_date),
 KEY ix_cd_liquidation_date(confirmation_date,status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci''',
'''CREATE TABLE IF NOT EXISTS cd_liquidation_items (
 id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY, batch_id BIGINT NOT NULL, loan_id BIGINT NOT NULL,
 log_id BIGINT NULL, sku VARCHAR(255) NOT NULL, principal DECIMAL(18,0) NOT NULL,
 interest DECIMAL(18,0) NOT NULL, realized_amount DECIMAL(18,0) NULL,
 status VARCHAR(16) NOT NULL DEFAULT 'CONFIRMED', approved_at DATETIME NOT NULL,
 realized_at DATETIME NULL, undone_at DATETIME NULL, updated_by BIGINT NULL,
 KEY ix_cd_liquidation_item_batch(batch_id,status), KEY ix_cd_liquidation_item_loan(loan_id,status),
 UNIQUE KEY uq_cd_liquidation_log(log_id),
 CONSTRAINT fk_cd_liquidation_batch FOREIGN KEY(batch_id) REFERENCES cd_liquidation_batches(id),
 CONSTRAINT fk_cd_liquidation_loan FOREIGN KEY(loan_id) REFERENCES cd_loans(id),
 CONSTRAINT fk_cd_liquidation_log FOREIGN KEY(log_id) REFERENCES cd_loan_logs(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci''',
'''CREATE TABLE IF NOT EXISTS cd_liquidation_queue (
 id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY, loan_id BIGINT NOT NULL UNIQUE,
 sku VARCHAR(255) NOT NULL, status VARCHAR(16) NOT NULL DEFAULT 'PENDING',
 current_item_id BIGINT NULL, added_by BIGINT NULL, added_username VARCHAR(150) NOT NULL DEFAULT '',
 added_at DATETIME NOT NULL, updated_at DATETIME NOT NULL,
 KEY ix_cd_liquidation_queue_status(status,added_at),
 CONSTRAINT fk_cd_liquidation_queue_loan FOREIGN KEY(loan_id) REFERENCES cd_loans(id),
 CONSTRAINT fk_cd_liquidation_queue_item FOREIGN KEY(current_item_id) REFERENCES cd_liquidation_items(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci'''
    ]
    with conn.cursor() as c:
        for sql in ddl:c.execute(sql)
        c.execute('SHOW INDEX FROM cd_liquidation_batches')
        indexes={r[2] if not isinstance(r,dict) else r['Key_name'] for r in c.fetchall()}
        if 'uq_cd_liquidation_day' not in indexes:c.execute('ALTER TABLE cd_liquidation_batches ADD UNIQUE KEY uq_cd_liquidation_day(confirmation_date)')


def upgrade_payments(conn):
    """Additive only: historical IDs/channel rows and amounts remain untouched."""
    with conn.cursor() as c:
        c.execute('SHOW COLUMNS FROM cd_payments')
        names={r[0] if not isinstance(r,dict) else r['Field'] for r in c.fetchall()}
        for name,typ in {'cashPay':'DECIMAL(18,0) NULL','cardPay':'DECIMAL(18,0) NULL',
                         'payment_ref':'VARCHAR(14) NULL',
                         'session_slot':'BIGINT GENERATED ALWAYS AS (CASE WHEN channel IS NULL THEN log_id ELSE NULL END) STORED'}.items():
            if name not in names:c.execute('ALTER TABLE cd_payments ADD COLUMN '+name+' '+typ)
        c.execute('ALTER TABLE cd_payments MODIFY channel VARCHAR(10) NULL')
        c.execute('SHOW INDEX FROM cd_payments')
        indexes={r[2] if not isinstance(r,dict) else r['Key_name'] for r in c.fetchall()}
        if 'uq_cd_session_payment' not in indexes:c.execute('ALTER TABLE cd_payments ADD UNIQUE KEY uq_cd_session_payment(session_slot)')
        if 'uq_cd_payment_ref' not in indexes:c.execute('ALTER TABLE cd_payments ADD UNIQUE KEY uq_cd_payment_ref(payment_ref)')
        c.execute("SELECT CONSTRAINT_NAME FROM information_schema.TABLE_CONSTRAINTS WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='cd_payments' AND CONSTRAINT_NAME='ck_cd_payment_split'")
        if not c.fetchone():
            c.execute('ALTER TABLE cd_payments ADD CONSTRAINT ck_cd_payment_split CHECK '
                      '((channel IS NOT NULL AND cashPay IS NULL AND cardPay IS NULL) OR '
                      '(cashPay IS NOT NULL AND cardPay IS NOT NULL AND cashPay>=0 AND cardPay>=0 AND cashPay+cardPay=amount))')
