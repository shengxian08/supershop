"""Allow customer cart queries in bounded run progress."""

from alembic import op

revision = "20260913_0030"
down_revision = "20260913_0029"
branch_labels = None
depends_on = None


def _replace(tools: str) -> None:
    op.drop_constraint(op.f("ck_agent_runs_run_progress_safe"), "agent_runs", type_="check")
    op.create_check_constraint(
        "run_progress_safe", "agent_runs",
        "progress_sequence >= 0 AND stage IN "
        "('queued','model','tool','finalizing','cancelling','succeeded','failed','interrupted') "
        f"AND (tool_name IS NULL OR tool_name IN ({tools})) "
        "AND reserved_tokens >= 0 AND charged_tokens >= 0",
    )


def upgrade() -> None:
    _replace("'get_order','get_order_status','search_products','get_product_detail','get_cart'")


def downgrade() -> None:
    # Old readers use the generic tool-stage label. Business snapshots stay intact.
    op.execute("UPDATE agent_runs SET tool_name = NULL WHERE tool_name = 'get_cart'")
    _replace("'get_order','get_order_status','search_products','get_product_detail'")
