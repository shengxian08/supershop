"""Retain policy sources and fixed, separately confirmed aftersale applications."""

from alembic import op

revision = "20261004_0036"
down_revision = "20261004_0035"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        
            "\nCREATE TABLE agent_policies (\n\ttenant_id UUID NOT NULL, \n\ti"
            "d UUID NOT NULL, \n\tpolicy_key VARCHAR(64) NOT NULL, \n\tversio"
            "n INTEGER NOT NULL, \n\ttitle VARCHAR(200) NOT NULL, \n\tsource "
            "VARCHAR(500) NOT NULL, \n\ttext TEXT NOT NULL, \n\teffective_fro"
            "m TIMESTAMP WITH TIME ZONE NOT NULL, \n\teffective_until TIMES"
            "TAMP WITH TIME ZONE, \n\tpublished BOOLEAN NOT NULL, \n\tpublish"
            "ed_at TIMESTAMP WITH TIME ZONE NOT NULL, \n\tpublisher_subject"
            " VARCHAR(256) NOT NULL, \n\tCONSTRAINT pk_agent_policies PRIMA"
            "RY KEY (tenant_id, id), \n\tCONSTRAINT fk_agent_policies_tenan"
            "t_id_tenants FOREIGN KEY(tenant_id) REFERENCES tenants (id) "
            "ON DELETE CASCADE, \n\tCONSTRAINT uq_agent_policies_tenant_id "
            "UNIQUE (tenant_id, policy_key, version), \n\tCONSTRAINT ck_age"
            "nt_policies_agent_policy_content CHECK (version>=1 AND char_"
            "length(text) BETWEEN 1 AND 10000), \n\tCONSTRAINT ck_agent_pol"
            "icies_agent_policy_period CHECK (effective_until IS NULL OR "
            "effective_until>effective_from)\n)\n\n"
        
    )
    op.execute(
        "CREATE INDEX ix_agent_policy_lookup ON agent_policies (tenant_id, policy_key, published)"
    )
    op.execute(
        
            "\nCREATE TABLE agent_aftersale_proposals (\n\ttenant_id UUID NO"
            "T NULL, \n\tid UUID NOT NULL, \n\tcustomer_id UUID NOT NULL, \n\ta"
            "ctor_subject VARCHAR(256) NOT NULL, \n\tclient_request_id UUID"
            " NOT NULL, \n\torder_id UUID NOT NULL, \n\tsource_run_id UUID, \n"
            "\tfingerprint VARCHAR(64) NOT NULL, \n\tdigest VARCHAR(64) NOT "
            "NULL, \n\tinput_snapshot JSONB NOT NULL, \n\torder_snapshot JSON"
            "B NOT NULL, \n\tstatus VARCHAR(16) NOT NULL, \n\tresult_snapshot"
            " JSONB, \n\tcreated_at TIMESTAMP WITH TIME ZONE NOT NULL, \n\tex"
            "pires_at TIMESTAMP WITH TIME ZONE NOT NULL, \n\tfinished_at TI"
            "MESTAMP WITH TIME ZONE, \n\tCONSTRAINT pk_agent_aftersale_prop"
            "osals PRIMARY KEY (tenant_id, id), \n\tCONSTRAINT fk_agent_aft"
            "ersale_proposals_tenant_id_customers FOREIGN KEY(tenant_id, "
            "customer_id) REFERENCES customers (tenant_id, id) ON DELETE "
            "CASCADE, \n\tCONSTRAINT fk_agent_aftersale_proposals_tenant_id"
            "_order_checkouts FOREIGN KEY(tenant_id, order_id) REFERENCES"
            " order_checkouts (tenant_id, order_id), \n\tCONSTRAINT fk_agen"
            "t_aftersale_proposals_tenant_id_agent_runs FOREIGN KEY(tenan"
            "t_id, source_run_id) REFERENCES agent_runs (tenant_id, id), "
            "\n\tCONSTRAINT uq_agent_aftersale_proposals_tenant_id UNIQUE ("
            "tenant_id, customer_id, actor_subject, client_request_id), \n"
            "\tCONSTRAINT ck_agent_aftersale_proposals_agent_aftersale_pro"
            "posal_status CHECK (status IN ('pending','confirmed','reject"
            "ed','expired')), \n\tCONSTRAINT ck_agent_aftersale_proposals_a"
            "gent_aftersale_proposal_digest CHECK (digest ~ '^[0-9a-f]{64"
            "}$' AND fingerprint ~ '^[0-9a-f]{64}$'), \n\tCONSTRAINT ck_age"
            "nt_aftersale_proposals_agent_aftersale_proposal_terminal CHE"
            "CK ((status='pending' AND finished_at IS NULL AND result_sna"
            "pshot IS NULL) OR (status='confirmed' AND finished_at IS NOT"
            " NULL AND result_snapshot IS NOT NULL) OR (status IN ('rejec"
            "ted','expired') AND finished_at IS NOT NULL AND result_snaps"
            "hot IS NULL))\n)\n\n"
        
    )
    op.execute(
        
            "CREATE INDEX ix_agent_aftersale_proposals_owner ON agent_aft"
            "ersale_proposals (tenant_id, customer_id, actor_subject, cre"
            "ated_at)"
        
    )


def downgrade() -> None:
    op.drop_table("agent_aftersale_proposals")
    op.drop_table("agent_policies")
