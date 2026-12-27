"""Operator-reviewed recovery transitions, never supplier calls or inferred money outcomes."""

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection


async def quarantine_pending(connection: AsyncConnection) -> dict[str, int]:
    # These finite transitions keep channels in human review and invalidate old authority.
    statements = {
        "cart_proposals": (
            "UPDATE cart_proposals SET status='rejected', "
            "finished_at=clock_timestamp() WHERE status='pending'"
        ),
        "browser_sessions": "DELETE FROM browser_sessions",
        "browser_logins": "DELETE FROM browser_login_pending",
        "agent_runs": (
            "UPDATE agent_runs SET status='interrupted', "
            "failure_category='INTERRUPTED', "
            "completed_at=GREATEST(clock_timestamp(),started_at), "
            "updated_at=GREATEST(clock_timestamp(),updated_at), "
            "stage='interrupted', progress_sequence=progress_sequence+1 WHERE "
            "status='running'"
        ),
        "catalog_proposals": (
            "UPDATE catalog_proposals SET status='rejected', "
            "finished_at=clock_timestamp() WHERE status='pending'"
        ),
        "image_proposals": (
            "UPDATE image_proposals SET status='rejected', "
            "finished_at=clock_timestamp() WHERE status='pending'"
        ),
        "dispatch_proposals": (
            "UPDATE dispatch_proposals SET status='rejected', "
            "finished_at=clock_timestamp() WHERE status='pending'"
        ),
        "image_jobs": (
            "UPDATE image_jobs SET status='interrupted', error_code='interrupted', "
            "finished_at=clock_timestamp(), lease_expires_at=NULL WHERE status IN "
            "('queued','running')"
        ),
        "image_assets": (
            "UPDATE image_assets SET status='failed', lease_expires_at=NULL WHERE status='pending'"
        ),
        "payments": (
            "UPDATE payments SET state='review', code_url=NULL, "
            "failure_code='PAYMENT_REVIEW_REQUIRED', lease=NULL, lease_until=NULL, "
            "updated_at=clock_timestamp() WHERE state IN "
            "('creating','open','processing')"
        ),
        "refunds": (
            "UPDATE refunds SET state='review', "
            "failure_code='REFUND_REVIEW_REQUIRED', lease=NULL, lease_until=NULL, "
            "updated_at=clock_timestamp() WHERE state IN ('queued','processing')"
        ),
        "aftersales": (
            "WITH changed AS (UPDATE aftersales SET status='review', version=version+1, "
            "updated_at=clock_timestamp() WHERE status IN "
            "('refund_queued','refund_processing') RETURNING tenant_id,id) "
            "INSERT INTO aftersale_events "
            "(tenant_id,id,case_id,actor_customer_id,actor_subject,actor_role,action,"
            "note,trace_id,occurred_at) "
            "SELECT c.tenant_id,gen_random_uuid(),c.id,r.approver_customer_id,"
            "r.approver_subject,'system','refund_review',"
            "'Recovery requires manual channel review',r.id,clock_timestamp() "
            "FROM changed c JOIN refunds r ON r.tenant_id=c.tenant_id AND r.case_id=c.id"
        ),
        "payment_rechecks": (
            "UPDATE payment_rechecks SET status='cancelled', outcome='cancelled', "
            "finished_at=clock_timestamp(), lease=NULL, lease_until=NULL WHERE "
            "status IN ('queued','running')"
        ),
        "refund_rechecks": (
            "UPDATE refund_rechecks SET status='cancelled', outcome='cancelled', "
            "finished_at=clock_timestamp(), lease=NULL, lease_until=NULL WHERE "
            "status IN ('queued','running')"
        ),
        "refund_notifications": (
            "UPDATE refund_notifications SET state='failed', "
            "failure_code='REFUND_REVIEW_REQUIRED', lease=NULL, lease_until=NULL, "
            "updated_at=clock_timestamp() WHERE state='pending'"
        ),
        "reconciliations": (
            "UPDATE trade_reconciliations SET state='cancelled', "
            "finished_at=clock_timestamp(), lease=NULL, lease_until=NULL WHERE "
            "state IN ('queued','running')"
        ),
    }
    counts = {}
    for name, sql in statements.items():
        result = await connection.execute(text(sql))
        counts[name] = result.rowcount
    return counts
