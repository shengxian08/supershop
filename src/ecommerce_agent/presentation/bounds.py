"""Fit public task results without cutting amounts or losing the task status."""

# ruff: noqa: RUF001

from ecommerce_agent.presentation.models import (
    MAX_PRESENTATION_BYTES,
    CartBlock,
    CustomerOrdersBlock,
    Presentation,
    PresentationBlock,
    ProductComparisonBlock,
    ProductSearchBlock,
)
from ecommerce_agent.presentation.task_models import TaskOutcome, TaskOutcomeBlock


def _comparison_overflow(block: TaskOutcomeBlock) -> TaskOutcomeBlock:
    return TaskOutcomeBlock(data=TaskOutcome(
        task_mode=block.data.task_mode,intent=block.data.intent,outcome='unknown',
        summary='比较信息未能完整展示，请减少商品数量或缩小比较范围后继续。',
        issues=('Comparison evidence exceeds complete presentation limit',),
    ))


def bounded_answer(text: str, max_bytes: int) -> str:
    if len(text.encode()) <= max_bytes:
        return text
    notice = "更多信息请查看结果卡片。"
    if len(notice.encode()) > max_bytes:
        return notice.encode()[:max_bytes].decode(errors="ignore") or "."
    lines: list[str] = []
    for line in text.splitlines():
        candidate = "\n".join((*lines, line, notice))
        if len(candidate.encode()) > max_bytes:
            break
        lines.append(line)
    return "\n".join((*lines, notice))


def _bounded_task(block: TaskOutcomeBlock) -> tuple[TaskOutcomeBlock, bool]:
    changed = False
    while len(block.model_dump_json().encode()) > MAX_PRESENTATION_BYTES // 2:
        data = block.data
        update: dict[str, object]
        if data.comparison_details is not None:
            return _comparison_overflow(block),True
        if data.recommendations:
            update = {
                "recommendations": (),
                "recommendation_reasons": (),
                "recommended_product_id": None,
                "facts": (),
                "draft": None,
                "outcome": "unknown",
                "summary": "推荐依据过多。请减少本次推荐数量后继续核对。",
                "issues": ("Recommendation evidence exceeds presentation limit",),
            }
        elif data.subtasks:
            update = {"subtasks": data.subtasks[:-1]}
        elif data.draft:
            update = {"draft": None}
        elif data.facts:
            facts = data.facts[:-1]
            update = {"facts": facts}
            if not facts and data.outcome == "verified":
                update["outcome"] = "unknown"
        elif data.constraints:
            update = {"constraints": {}}
        else:
            update = {"summary": None, "issues": (), "clarification_fields": ()}
        block = block.model_copy(update={"data": data.model_copy(update=update)})
        changed = True
    return block, changed


def _smaller(block: PresentationBlock) -> PresentationBlock | None:
    if isinstance(block, (ProductSearchBlock, ProductComparisonBlock)):
        if len(block.data.items) <= 1:
            return None
        return block.model_copy(
            update={
                "data": block.data.model_copy(
                    update={
                        "items": block.data.items[:-1],
                        "has_more": True,
                    }
                )
            }
        )
    if isinstance(block, CustomerOrdersBlock):
        if len(block.data.items) <= 1:
            return None
        items = block.data.items[:-1]
        return block.model_copy(
            update={
                "data": block.data.model_copy(
                    update={
                        "items": items,
                        "has_more": True,
                        "next_cursor": str(items[-1].order_id),
                    }
                )
            }
        )
    if isinstance(block, CartBlock):
        if len(block.data.items) <= 1:
            return None
        data = block.data
        offset = (
            (data.next_offset - len(data.items))
            if data.next_offset is not None
            else data.item_count - len(data.items)
        )
        cart_items = data.items[:-1]
        return block.model_copy(
            update={
                "data": data.model_copy(
                    update={
                        "items": cart_items,
                        "has_more": True,
                        "next_offset": offset + len(cart_items),
                    }
                )
            }
        )
    # A quote subtotal covers every line. Omitting its whole card is preferable
    # to relabeling a partial selection with a full or recomputed total.
    return None


def merge_task_presentation(original: Presentation | None, task: TaskOutcomeBlock) -> Presentation:
    if task.data.comparison_details is not None:
        sources = (tuple(b for b in original.blocks if not isinstance(b,TaskOutcomeBlock))
                   if original else ())
        if (len(task.model_dump_json().encode()) > MAX_PRESENTATION_BYTES//2
                or (original is not None and original.truncated)):
            return Presentation(blocks=(_comparison_overflow(task),),truncated=True)
        try:
            return Presentation(blocks=(*sources,task),truncated=False)
        except ValueError:
            return Presentation(blocks=(_comparison_overflow(task),),truncated=True)
    task, reduced = _bounded_task(task)
    truncated = reduced or bool(original and original.truncated)
    chosen: list[PresentationBlock] = []
    for source in original.blocks if original else ():
        block: PresentationBlock | None = source
        while block is not None:
            try:
                Presentation(blocks=(*chosen, block, task), truncated=truncated)
            except ValueError:
                block = _smaller(block)
                truncated = True
            else:
                chosen.append(block)
                break
    return Presentation(blocks=(*chosen, task), truncated=truncated)
