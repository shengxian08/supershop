"""Read historical choices without treating remembered business facts as current facts."""

# ruff: noqa: RUF001

import re
from uuid import UUID

from ecommerce_agent.agent.models.dialogue import FactReference, Recommendation
from ecommerce_agent.presentation.models import Presentation, ProductSearchBlock
from ecommerce_agent.presentation.task_models import TaskOutcomeBlock


def recover_recommendation(
    presentation: Presentation,
    assistant_text: str,
    run_id: UUID,
) -> Presentation | None:
    """Bind modern choices, or conservatively recover explicitly named legacy list rows.

    Search cards alone do not identify recommended choices. Legacy recovery requires
    both a named row in the saved answer and facts attributed to that exact name.
    Callers must authorize the owner, session and source run before invoking this.
    """
    blocks = [b for b in presentation.blocks if isinstance(b, TaskOutcomeBlock)]
    if not blocks:
        return None
    original = blocks[-1]
    task = original.data
    if task.task_mode != "shopping" or task.intent not in {"recommend", "revise_recommendation"}:
        return None
    if task.recommendation_source_run_id not in (None, run_id):
        return None
    recommendations = task.recommendations
    if not recommendations:
        searches = [b for b in presentation.blocks if isinstance(b, ProductSearchBlock)]
        if not searches:
            return None
        products = searches[-1].data.items
        names = [p.name for p in products]
        recovered: list[Recommendation] = []
        for line in assistant_text.splitlines():
            # The former deterministic answer renderer used '- name: reasons'.
            # A sentence mentioning a name or merely saying 'three choices' is
            # deliberately insufficient to reconstruct a recommendation list.
            match = re.match(r"^\s*(?:[-*•]|\d+[.、)])\s*(.+)$", line)
            if match is None:
                continue
            row = match.group(1).replace("**", "").strip()
            for product in products:
                name = product.name
                if names.count(name) != 1 or not row.startswith(name):
                    continue
                suffix = row[len(name) :]
                if suffix and suffix[0] not in "：:，,。；; \t—-":
                    continue
                if any(term in suffix for term in ("不推荐", "不建议", "排除", "不适合")):
                    continue
                facts = tuple(f for f in task.facts if f.subject == name)
                if not facts or any(r.product_id == product.product_id for r in recovered):
                    continue
                recovered.append(
                    Recommendation(
                        product_id=product.product_id,
                        reason=row[:1200],
                        fact_refs=tuple(
                            FactReference(tool_call_id=f.tool_call_id, path=f.path) for f in facts
                        ),
                    )
                )
                break
            if len(recovered) == 20:
                break
        recommendations = tuple(recovered)
    if not recommendations:
        return None
    bound = task.model_copy(
        update={
            "recommendations": recommendations,
            "recommendation_source_run_id": run_id,
        }
    )
    return presentation.model_copy(
        update={
            "blocks": tuple(
                TaskOutcomeBlock(data=bound) if b is original else b for b in presentation.blocks
            )
        }
    )
