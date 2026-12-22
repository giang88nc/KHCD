"""Represent a successful final notification, without scheduling real messages."""
from datetime import timedelta
from khcd import db, sms, live_loans as L
from khcd.domain import today, now


def eligible(app, *ids, days=8):
    with app.app_context():
        schema=app.config['DB_NAME']
        assert schema.startswith('khj_cd_test_') and app.config['ZNS_DB']==schema
        sms.ensure_schema()
        db.execute('CREATE TABLE IF NOT EXISTS zalo_messages LIKE khj_bl.zalo_messages')
        sent=now()-timedelta(days=days)
        for lid in ids:
            sku=L.loan(lid)['sku']
            due=today()-timedelta(days=80)
            db.execute('UPDATE cd_loans SET due_at=%s WHERE id=%s',(due,lid))
            db.execute('UPDATE cd_loan_logs SET due_at=%s WHERE loan_id=%s',(due,lid))
            cycle=L.latest(lid)['id']
            key='test_liquidation_'+str(lid)
            db.execute('DELETE FROM cd_sms_log WHERE loan_id=%s',(lid,))
            db.execute('DELETE FROM zalo_messages WHERE tracking_id=%s',(key,))
            zid=db.execute("""INSERT INTO zalo_messages(oa_account_id,external_template_id,channel,source_type,source_ref,
                 trn_id,recipient_ciphertext,recipient_masked,recipient_hash,template_data_json,tracking_id,dedupe_key,
                 status,attempt_count,created_at,updated_at,sent_at)
                 VALUES (1,'635511','phone','khcd_pawn',%s,%s,'x','090***001','h','{}',%s,%s,'sent',1,%s,%s,%s)""",
                 (str(lid),sku,key,key,sent,sent,sent))
            db.execute("""INSERT INTO cd_sms_log(loan_id,sku,cycle_log_id,level,vars_json,tracking_id,dedupe_key,
                        zalo_message_id,scheduled_at,status,sent_at,created_at,updated_at)
                        VALUES (%s,%s,%s,'nhac4','{}',%s,%s,%s,%s,'sent',%s,%s,%s)""",
                       (lid,sku,cycle,key,key,zid,sent,sent,sent,sent))


def confirm(client):
    data=client.get('/camdo/bien-nhan/thanh-ly?state=PENDING').json
    return dict(csrf_token='token',revision=data['revision'])
