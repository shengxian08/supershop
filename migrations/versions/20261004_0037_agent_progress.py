"""Expose approved task tool names in bounded progress."""

from alembic import op

revision = "20261004_0037"
down_revision = "20261004_0036"
branch_labels = None
depends_on = None
OLD_PROGRESS = (
    "progress_sequence >= 0 AND stage IN "
    "('queued','model','tool','finalizing','cancelling','succeeded','failed','interrupted') "
    "AND (tool_name IS NULL OR tool_name IN "
    "('get_order','get_order_status','search_products','get_product_detail','get_cart')) "
    "AND reserved_tokens >= 0 AND charged_tokens >= 0"
)
NEW_TOOLS = (
    "'search_products_filtered','compare_products','quote_purchase_plan','search_policy',"
    "'get_aftersales_context','prepare_aftersales_request','get_merchant_overview'"
)


def upgrade() -> None:
    op.drop_constraint(op.f("ck_agent_runs_run_progress_safe"), "agent_runs", type_="check")
    op.create_check_constraint(
        "run_progress_safe",
        "agent_runs",
        OLD_PROGRESS.replace("'get_cart'))", "'get_cart'," + NEW_TOOLS + "))"),
    )


def downgrade() -> None:
    op.execute("UPDATE agent_runs SET tool_name=NULL WHERE tool_name IN (" + NEW_TOOLS + ")")
    op.drop_constraint(op.f("ck_agent_runs_run_progress_safe"), "agent_runs", type_="check")
    op.create_check_constraint("run_progress_safe", "agent_runs", OLD_PROGRESS)
