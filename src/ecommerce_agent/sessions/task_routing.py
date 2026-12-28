"""Choose a task from explicit intent; routing never supplies identity or permission."""

# ruff: noqa: RUF001

import re

from ecommerce_agent.agent.models.interaction import UiContext, WorkflowPlan
from ecommerce_agent.agent.models.tasks import TaskMode
from ecommerce_agent.agent.runtime.dispatch import (
    carrier_input,
    resume_supplement,
    selection_positions,
)
from ecommerce_agent.portfolio.purchase_intent import (
    parse_purchase_intent,
    parse_purchase_quantity_reply,
)

_AFTERSALES = re.compile(
    r"售后|退货|退款|退换|换货|订单|物流|快递|发货|refund|return\b|order\b|shipment|tracking",
    re.IGNORECASE,
)
_MERCHANT = re.compile(
    r"店铺数据|待发货|库存偏低|补货|调价|经营|优先处理|"
    r"商品文案|店铺.*文案|营销文案|商品.*发布|修改商品|运营概览|上架|下架|改价|草稿修改|商品草稿|草稿商品|"
    r"商品.*草稿.*提案|商品.*修改.*提案|"
    r"\bmerchant\b|\bcatalog\b|marketing copy",
    re.IGNORECASE,
)
_PERSONAL_ORDER = re.compile(r"我的订单|本人订单|我买的|我购买的|my order|my purchase", re.I)
_SHOPPING = re.compile(
    r"选购|挑选|推荐|比较|对比|预算|购物车|商品|详情|报价|耳机|音箱|台灯|键盘|"
    r"买什么|多少钱|现货|库存|"
    r"headphone|earbud|speaker|shopping|compare|budget|cart\b|recommend|price|stock|product",
    re.IGNORECASE,
)
_DIRECT_BUY = re.compile(
    r"直接(?:帮我)?(?:买|购买|下单)|一键购买|立即(?:购买|下单)|买(?:一|两|[1-5])(?:件|个|副)|"
    r"buy (?:this|that|one)|purchase this",
    re.IGNORECASE,
)
_CONSULT = re.compile(
    r"选购|推荐|挑|比较|对比|预算|适合|便宜|以内|以下|recommend|compare|budget", re.IGNORECASE
)
_FOLLOWUP = re.compile(
    r"这(?:个|款|一|些)|那(?:个|款|一|些)|第[一二三四五六七八九十0-9]+|其他.*不变|"
    r"更轻|更便宜|续航|头戴|入耳|佩戴|预算|改成|换成|选|原因|损坏|不合适|昨天|重新开始|重新挑|查看全部|办公|游戏|通勤|运动|旅行|家用|"
    r"质量|颜色|尺码|不喜欢|坏了|不需要|故障|"
    r"same|second|first|cheaper|lighter|instead|keep|reason|damaged|yesterday|quality|broken|color",
    re.IGNORECASE,
)


def resolve_task_mode(
    message: str,
    previous: TaskMode | None = None,
    explicit: TaskMode | None = None,
    *,
    previous_message: str | None = None,
) -> TaskMode | None:
    """Explicit selection wins; clear new intent precedes bounded follow-up inheritance."""
    if explicit is not None:
        return explicit
    if (
        re.sub(r"[。.!]+$", "", message.strip()) in {"准备商品修改提案", "准备发货提案"}
        or "准备发货提案" in message
    ):
        # Keep the existing portfolio shortcut contracts in their original
        # guarded proposal flow; discovery still grants no merchant permission.
        return None
    if _MERCHANT.search(message):
        if re.search(r"待发货|优先处理", message) and _PERSONAL_ORDER.search(message):
            return "aftersales"
        return "merchant_ops"
    if _AFTERSALES.search(message):
        return "aftersales"
    if parse_purchase_intent(message) is not None and not _CONSULT.search(message):
        return None
    if (
        parse_purchase_quantity_reply(message) is not None
        and previous_message is not None
        and parse_purchase_intent(previous_message) is not None
    ):
        return None
    if _DIRECT_BUY.search(message) and not _CONSULT.search(message):
        return None
    if (
        previous == "aftersales"
        and re.search(
            r"损坏|质量|故障|颜色.*(?:不喜欢|不对)|尺码.*不合适|坏了|不需要|damaged|quality|broken",
            message,
            re.IGNORECASE,
        )
        and not _CONSULT.search(message)
    ):
        return previous
    # Keep the pre-existing single-item synthetic buy flow. Its own adapter still
    # checks an unambiguous current product, buyer identity, quantity and amount.
    if _SHOPPING.search(message):
        return "shopping"
    if (
        previous
        and re.fullmatch(
            r"[\s\d一二三四五六七八九十百千万零两点.,元块人民币克公斤小时件个副份美元欧英镑日圆¥$€]*"
            r"|(?:CNY|USD|EUR|SGD|JPY)\s*[0-9.,]+",
            message.strip(),
            re.IGNORECASE,
        )
        and message.strip()
    ):
        return previous
    return previous if previous and _FOLLOWUP.search(message) else None


def resolve_context_task_mode(
    message: str,
    previous: TaskMode | None = None,
    *,
    ui_context: UiContext | None = None,
    previous_message: str | None = None,
) -> TaskMode | None:
    """Explicit current language, then current business page, then old topic."""
    message = message.partition("\n\n附件：")[0]
    unquoted = re.sub(r'“[^”]*”|「[^」]*」|‘[^’]*’|"[^"\n]*"', "", message)
    routing_message = "，".join(
        clause
        for clause in re.split(r"[，,。；;！!？?\n]", unquoted)
        if not re.search(
            r"不要|(?<!分)别|没(?:有)?要求|只读|不(?:改价|加购|发货|发布|上架|下架|执行|保存)",
            clause,
        )
    )
    explicit = resolve_task_mode(routing_message, previous_message=previous_message)
    if (
        ui_context is not None
        and ui_context.page in {"merchant", "marketing"}
        and not re.search(r"我(?:要|想)?买|我自己的|给我推荐|选购|挑选", routing_message)
        and (
            (
                not _AFTERSALES.search(routing_message)
                and re.search(
                    r"商品|产品|售价|标题|版本|草稿|第[一二三四五六七八九十0-9]+", routing_message
                )
            )
            or re.search(r"店铺|店内|商家|运营", routing_message)
        )
    ):
        return "merchant_ops"
    if (
        ui_context is not None
        and ui_context.page
        in {
            "fulfillment",
            "merchant-aftersales",
            "refund-reviews",
            "reconciliations",
            "reconciliation-reviews",
            "payment-reviews",
        }
        and _AFTERSALES.search(routing_message)
        and not _PERSONAL_ORDER.search(message)
    ):
        return "merchant_ops"
    if explicit is not None or parse_purchase_intent(message) is not None:
        return explicit
    if ui_context is not None and re.search(
        r"这|那|当前|刚才|第|处理中|进度|继续|改成|改为|this|that|selected",
        message,
        re.I,
    ):
        if ui_context.page in {
            "refund-reviews",
            "merchant-aftersales",
            "fulfillment",
            "merchant",
            "marketing",
        }:
            return "merchant_ops"
        if ui_context.page == "shop":
            return "shopping"
        if ui_context.page in {"purchases", "aftersales"}:
            return "aftersales"
    return resolve_task_mode(message, previous, previous_message=previous_message)


def continues_workflow(
    message: str,
    workflow: WorkflowPlan,
    ui_context: UiContext | None = None,
) -> bool:
    """Only a bounded follow-up can inherit the most recent unfinished goal."""
    message = message.partition("\n\n附件：")[0]
    if workflow.status in {"completed", "cancelled"} or len(message) > 400:
        return False
    dispatch = workflow.task_mode == "merchant_ops" and any(
        step.kind == "dispatch" for step in workflow.steps
    )
    if dispatch:
        amendment = resume_supplement(message, workflow)
        independent = re.search(
            r"我的订单|本人订单|我买的|我购买的|查询|查看|推荐|选购|购买|重新开始|新任务|另外|不要发货",
            amendment,
        )
        if independent:
            return False
        if (selection_positions(amendment) is not None or carrier_input(amendment) is not None
                or re.fullmatch(
                    r"(?:订单(?:号)?\s*[:：]?\s*)?[A-Za-z][A-Za-z0-9]*(?:-[A-Za-z0-9]+)+[。.]?",
                    amendment.strip())
                or re.search(
                    r"^(?:继续|接着|补充|重新准备|下一页|刷新候选|取消.{0,8}任务|先别继续|不要了|不需要了|不用了)",
                    amendment)):
            return ui_context is None or not ui_context.selection or all(
                entity.kind == "order" for entity in ui_context.selection)
    current_mode = resolve_context_task_mode(message, ui_context=ui_context)
    dispatch_details = any(s.kind == "dispatch" for s in workflow.steps) and bool(
        re.match(r"^(?:快递(?:公司)?|承运商|运单(?:号)?)[为是:：\s]", message)
    )
    if (
        current_mode is not None
        and workflow.task_mode is not None
        and current_mode != workflow.task_mode
        and not dispatch_details
    ):
        return False
    if ui_context is not None:
        targets = {s.target.kind: s.target.id for s in workflow.steps if s.target is not None}
        if any(e.kind in targets and targets[e.kind] != e.id for e in ui_context.selection):
            return False
        if (
            targets
            and ui_context.selection
            and not any(e.kind in targets for e in ui_context.selection)
        ):
            return False
    needs_reason = any(
        s.kind == "aftersale_request" and s.status in {"pending", "needs_input", "failed"}
        for s in workflow.steps
    )
    if (
        not needs_reason
        and re.search(r"破损|损坏|坏了|不合适|质量|故障|尺码|颜色不对", message)
        and not re.search(r"继续|补充|原任务|改成|改为|数量", message)
    ):
        return False
    return bool(
        re.search(
            r"^(?:继续|接着|补充|刚才|原任务|还是|原因|快递|运单|预算|改成|改为|数量|取消.{0,8}任务|先别继续|不要了|不需要了|不用了)|"
            r"破损|损坏|坏了|不合适|质量|故障|尺码|颜色不对|"
            r"^(?:CNY|USD|EUR|SGD)?\s*\d+(?:\.\d+)?\s*(?:元|件|个|副|块)?[。.!]?$",
            message.strip(),
            re.I,
        )
    )
