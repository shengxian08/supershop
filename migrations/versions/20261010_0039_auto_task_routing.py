"""Keep requested automatic mode distinct from the persisted execution direction."""

import sqlalchemy as sa
from alembic import op

revision = "20261010_0039"
down_revision = "20261010_0038"
branch_labels = None
depends_on = None
OLD_PROGRESS = (
    "progress_sequence >= 0 AND stage IN ('queued','model','tool','finalizing','cancelling',"
    "'succeeded','failed','interrupted') AND (tool_name IS NULL OR tool_name IN "
    "('get_order','get_order_status','search_products','get_product_detail','get_cart',"
    "'search_products_filtered','compare_products','quote_purchase_plan','search_policy',"
    "'get_aftersales_context','prepare_aftersales_request','get_merchant_overview')) "
    "AND reserved_tokens >= 0 AND charged_tokens >= 0"
)
NEW_PROGRESS = OLD_PROGRESS.replace(
    "'get_merchant_overview'))", "'get_merchant_overview','list_customer_orders'))"
)


def upgrade() -> None:
    op.add_column(
        "agent_runs",
        sa.Column("auto_task_mode", sa.Boolean(), nullable=False, server_default="false"),
    )
    op.drop_constraint(op.f("ck_agent_runs_run_progress_safe"), "agent_runs", type_="check")
    op.create_check_constraint("run_progress_safe", "agent_runs", NEW_PROGRESS)


def downgrade() -> None:
    op.execute("UPDATE agent_runs SET tool_name=NULL WHERE tool_name='list_customer_orders'")
    op.drop_constraint(op.f("ck_agent_runs_run_progress_safe"), "agent_runs", type_="check")
    op.create_check_constraint("run_progress_safe", "agent_runs", OLD_PROGRESS)
    op.drop_column("agent_runs", "auto_task_mode")
