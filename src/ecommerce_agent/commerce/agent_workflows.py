"""Owned task summaries projected from verified business facts, without run logs."""

# ruff: noqa: RUF001 -- localized business summaries use Chinese punctuation.

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal, Protocol
from uuid import UUID

from pydantic import Field

from ecommerce_agent.agent.models.interaction import (
    UiEntity,
    WorkflowAction,
    WorkflowPlan,
    WorkflowProposal,
    WorkflowStatus,
    WorkflowStep,
)
from ecommerce_agent.commerce.purchasing import PurchaseModel
from ecommerce_agent.security.actor import ActorContext

type WorkflowErrorCode = Literal[
    "WORKFLOW_NOT_FOUND", "WORKFLOW_ACCESS_DENIED", "WORKFLOW_STORAGE_UNAVAILABLE"
]


class WorkflowError(Exception):
    def __init__(self, code: WorkflowErrorCode) -> None:
        self.code = code
        super().__init__(code)


class WorkflowPage(PurchaseModel):
    items: tuple[WorkflowPlan, ...] = Field(max_length=20)
    has_more: bool
    next_cursor: str | None


class WorkflowRepository(Protocol):
    async def get(self, actor: ActorContext, workflow_id: UUID) -> WorkflowPlan: ...
    async def list(self, actor: ActorContext, cursor: UUID | None = None) -> WorkflowPage: ...


class WorkflowService:
    def __init__(self, repository: WorkflowRepository) -> None:
        self.repository = repository

    @staticmethod
    def _identity(actor: ActorContext) -> None:
        if not actor.subject or not actor.subject.strip() or len(actor.subject) > 256:
            raise WorkflowError("WORKFLOW_ACCESS_DENIED")

    async def get(self, actor: ActorContext, workflow_id: UUID) -> WorkflowPlan:
        self._identity(actor)
        return await self.repository.get(actor, workflow_id)

    async def list(self, actor: ActorContext, cursor: UUID | None = None) -> WorkflowPage:
        self._identity(actor)
        return await self.repository.list(actor, cursor)


@dataclass(frozen=True, slots=True)
class WorkflowEvidence:
    """Facts loaded after owner, current role and proposal source checks."""

    proposal: WorkflowProposal | None = None
    proposal_status: str | None = None
    operation: str | None = None
    published: bool | None = None
    job_status: str | None = None
    case_id: UUID | None = None
    case_status: str | None = None
    refund_state: str | None = None
    order_id: UUID | None = None
    order_status: str | None = None
    payment_state: str | None = None
    has_order_receipt: bool = False
    has_dispatch_receipt: bool = False


_WRITE_KINDS = {"catalog_change", "cart_change", "dispatch", "image_task", "aftersale_request"}
_MERCHANT_KINDS = {"catalog_change", "dispatch", "image_task", "refund_recovery"}
_MANAGER_KINDS = {"dispatch", "refund_recovery"}
_PAGES = {
    "agent",
    "shop",
    "merchant",
    "purchases",
    "fulfillment",
    "payment-reviews",
    "aftersales",
    "merchant-aftersales",
    "refund-reviews",
    "marketing",
    "reconciliations",
    "reconciliation-reviews",
}


def merchant_access_allowed(plan: WorkflowPlan, role: str | None) -> bool:
    if any(
        step.kind in _MANAGER_KINDS
        or managed_refund_step(plan, step)
        or step.operation == "managed_order"
        for step in plan.steps
    ):
        return role == "catalog_manager"
    if plan.task_mode == "merchant_ops" or any(s.kind in _MERCHANT_KINDS for s in plan.steps):
        return role in {"catalog_editor", "catalog_manager"}
    return True


def managed_refund_step(plan: WorkflowPlan, step: WorkflowStep) -> bool:
    return step.kind == "refund_recovery" or (
        step.kind == "refund_lookup"
        and (plan.task_mode == "merchant_ops" or step.operation == "managed_refund")
    )


def _status(steps: tuple[WorkflowStep, ...]) -> WorkflowStatus:
    values = {step.status for step in steps}
    for status in ("failed", "needs_input", "needs_confirmation", "running", "pending"):
        if status in values:
            return status
    return "cancelled" if "cancelled" in values else "completed"


def _proposal_step(step: WorkflowStep, fact: WorkflowEvidence, workflow_id: UUID) -> WorkflowStep:
    proposal = fact.proposal
    if proposal is None:
        cancelled = step.status == "cancelled" and step.proposal is None
        resume = (
            WorkflowAction(kind="resume", target="workflow", entity_id=workflow_id)
            if step.proposal is None and step.status in {"pending", "needs_input", "failed"}
            else None
        )
        return step.model_copy(
            update={
                "status": "cancelled" if cancelled else "needs_input",
                "detail": "任务已取消。" if cancelled else "尚未找到本任务的有效提案，请补充条件。",
                "proposal": None,
                "action": resume,
            }
        )
    status: WorkflowStatus = "needs_confirmation"
    detail = "提案已准备，等待确认。"
    action = WorkflowAction(kind="proposal", target=proposal.kind, entity_id=proposal.proposal_id)
    if fact.proposal_status == "rejected":
        status, detail = "cancelled", "提案已拒绝，未执行该操作。"
    elif fact.proposal_status in {"expired", "stale"}:
        status, detail = "needs_input", "原提案已失效，需要重新核对条件。"
    elif fact.proposal_status == "applied":
        status = "completed"
        if proposal.kind == "catalog":
            if fact.operation in {"create", "update"}:
                detail = "商品草稿已保存。"
                if step.operation == "publish":
                    status, detail = "needs_input", "商品草稿已保存，尚未发布。"
            elif fact.operation == "publish":
                if fact.published:
                    detail = "商品已发布。"
                else:
                    status, detail = "needs_input", "发布操作有回执，商品当前未处于上架状态。"
            elif fact.operation == "unpublish":
                detail = "商品下架操作已完成。"
            elif fact.operation == "archive":
                detail = "商品归档操作已完成。"
            else:
                status, detail = "needs_input", "商品操作需要核对原提案。"
        elif proposal.kind == "cart":
            detail = "购物车变更已确认执行。"
        elif proposal.kind == "dispatch":
            if fact.has_dispatch_receipt and fact.order_status in {
                "shipped", "delivered", "completed",
            }:
                detail = "订单发货已确认。"
            else:
                status, detail = "needs_input", "原发货提案已处理，需要核对当前订单状态。"
    elif proposal.kind == "image" and fact.proposal_status == "accepted":
        if fact.job_status == "succeeded":
            status, detail = "completed", "图片任务已生成结果，可查看原提案。"
        elif fact.job_status == "failed":
            status, detail = "failed", "图片任务生成失败，请查看原提案。"
        elif fact.job_status in {"cancelled", "interrupted"}:
            status, detail = "cancelled", "图片任务已停止。"
        else:
            status, detail = "running", "图片任务已接受，正在等待生成结果。"
    elif proposal.kind == "aftersale" and fact.proposal_status == "confirmed":
        status, detail = "completed", "售后申请已提交，退款结果仍以实际售后和退款状态为准。"
        if fact.case_id is not None:
            action = WorkflowAction(kind="aftersale", target="aftersales", entity_id=fact.case_id)
    return step.model_copy(
        update={
            "status": status,
            "detail": detail,
            "proposal": proposal,
            "action": action,
        }
    )


def _refund_step(step: WorkflowStep, fact: WorkflowEvidence, merchant: bool) -> WorkflowStep:
    action = (
        WorkflowAction(
            kind="aftersale",
            target="merchant-aftersales" if merchant else "aftersales",
            entity_id=fact.case_id,
        )
        if fact.case_id is not None
        else None
    )
    if fact.refund_state == "succeeded":
        status: WorkflowStatus = "completed"
        detail = "退款渠道结果已核实为成功。"
    elif step.kind == "refund_lookup" and fact.refund_state is not None:
        status, detail = "completed", "已查到当前退款状态：" + fact.refund_state + "。"
    elif fact.refund_state in {"queued", "processing"}:
        status, detail = "running", "退款处理中，尚无成功回执。"
    elif fact.refund_state == "review" or fact.case_status == "review":
        status, detail = "needs_confirmation", "退款需要人工核对，可进入原售后处理页恢复。"
    elif fact.case_status in {"rejected", "withdrawn"}:
        status, detail = "cancelled", "原售后申请已结束，未确认退款成功。"
    else:
        status, detail = "needs_input", "尚未查到可核实的退款结果。"
    return step.model_copy(
        update={"status": status, "detail": detail, "action": action, "proposal": None}
    )


def _purchase_step(step: WorkflowStep, fact: WorkflowEvidence) -> WorkflowStep:
    action = None
    status: WorkflowStatus = "needs_input"
    detail = "尚未找到本任务关联的原订单回执。"
    if fact.has_order_receipt and step.target is not None:
        action = WorkflowAction(kind="navigate", target="purchases", entity_id=step.target.id)
        if fact.order_status == "cancelled" or fact.payment_state == "expired":
            status, detail = "cancelled", "原订单已取消或支付已过期。"
        elif fact.payment_state == "paid":
            status, detail = "completed", "原订单支付结果已核实。"
        elif fact.payment_state == "review":
            status, detail = "needs_confirmation", "原订单支付需要核对，请查看原购买记录。"
        else:
            status, detail = "running", "原订单已创建，支付结果仍待核实。"
    return step.model_copy(
        update={"status": status, "detail": detail, "action": action, "proposal": None}
    )


def _purchase_read(
    step: WorkflowStep,
    plan: WorkflowPlan,
    evidence: Mapping[str, WorkflowEvidence],
    *,
    purchase_only: bool,
) -> WorkflowStep | None:
    # A receipt proves the read of its own order, never an arbitrary pending goal.
    if step.status not in {"pending", "running"} or step.missing_fields:
        return None
    fact = evidence.get(step.id)
    target = step.target
    if target is None and purchase_only and not plan.choices and not plan.clarification:
        if sum(
            item.kind == "cart_change" and item.operation == "purchase" for item in plan.steps
        ) != 1:
            return None
        if sum(item.kind == "order_lookup" and item.target is None for item in plan.steps) != 1:
            return None
        purchases = {
            item.target.id: evidence[item.id]
            for item in plan.steps
            if item.kind == "cart_change"
            and item.operation == "purchase"
            and item.target is not None
            and item.target.kind == "order"
            and item.id in evidence
            and evidence[item.id].has_order_receipt
            and evidence[item.id].order_id == item.target.id
        }
        if len(purchases) == 1:
            order_id, fact = next(iter(purchases.items()))
            # Competing order targets make an implicit follow-up ambiguous.
            if any(
                item.target is not None
                and item.target.kind == "order"
                and item.target.id != order_id
                for item in plan.steps
            ):
                return None
            target = UiEntity(kind="order", id=order_id)
    if (
        target is None
        or target.kind != "order"
        or fact is None
        or not fact.has_order_receipt
        or fact.order_id != target.id
        or fact.order_status
        not in {
            "pending_payment",
            "paid",
            "processing",
            "shipped",
            "delivered",
            "cancelled",
            "refund_pending",
            "refunded",
        }
    ):
        return None
    return step.model_copy(
        update={
            "target": target,
            "status": "completed",
            "detail": "已核对本次购买订单，付款和配送进度以当前订单状态为准。",
            "action": WorkflowAction(kind="navigate", target="purchases", entity_id=target.id),
            "proposal": None,
        }
    )


def project_workflow(
    plan: WorkflowPlan,
    evidence: Mapping[str, WorkflowEvidence],
    *,
    purchase_only: bool = False,
) -> WorkflowPlan:
    steps: list[WorkflowStep] = []
    for step in plan.steps:
        fact = evidence.get(step.id)
        if step.kind == "cart_change" and step.operation == "purchase":
            steps.append(_purchase_step(step, fact or WorkflowEvidence()))
        elif step.kind in _WRITE_KINDS:
            steps.append(_proposal_step(step, fact or WorkflowEvidence(), plan.id))
        elif step.kind in {"refund_lookup", "refund_recovery"}:
            steps.append(
                _refund_step(step, fact or WorkflowEvidence(), managed_refund_step(plan, step))
            )
        elif (
            step.kind == "order_lookup"
            and (lookup := _purchase_read(step, plan, evidence, purchase_only=purchase_only))
            is not None
        ):
            steps.append(lookup)
        else:
            action = None
            if step.status in {"pending", "needs_input", "failed"}:
                action = WorkflowAction(kind="resume", target="workflow", entity_id=plan.id)
            elif (
                step.action is not None
                and step.action.kind == "navigate"
                and step.action.target in _PAGES
            ):
                action = step.action
            steps.append(step.model_copy(update={"proposal": None, "action": action}))
    projected = tuple(steps)
    completed = sum(step.status == "completed" for step in projected)
    return plan.model_copy(
        update={
            "steps": projected,
            "status": _status(projected),
            "summary": f"已完成 {completed}/{len(projected)} 个步骤；进度按当前业务记录核实。",
        }
    )
