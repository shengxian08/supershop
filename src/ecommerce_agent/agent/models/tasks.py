"Application task contracts. A model cannot choose trusted identity or expand scopes."

# ruff: noqa: RUF001

from typing import Literal, TypedDict

type TaskMode = Literal["shopping", "merchant_ops", "aftersales"]


class TaskOptions(TypedDict, total=False):
    task_mode: TaskMode


NEW_TASK_TOOLS = frozenset(
    {
        "search_products_filtered",
        "compare_products",
        "quote_purchase_plan",
        "search_policy",
        "get_aftersales_context",
        "prepare_aftersales_request",
        "get_merchant_overview",
        "list_customer_orders",
        "get_managed_refund",
        "get_managed_order",
    }
)
TASK_TOOLS: dict[TaskMode, frozenset[str]] = {
    "shopping": frozenset(
        {
            "search_products",
            "get_product_detail",
            "get_cart",
            "propose_cart_change",
            "search_products_filtered",
            "compare_products",
            "quote_purchase_plan",
        }
    ),
    "merchant_ops": frozenset(
        {
            "list_managed_products",
            "get_managed_product",
            "list_managed_orders",
            "propose_catalog_change",
            "propose_image_task",
            "get_merchant_overview",
            "get_managed_refund",
            "get_managed_order",
            "propose_order_dispatch",
            "propose_order_dispatch_batch",
        }
    ),
    "aftersales": frozenset(
        {
            "get_order",
            "get_order_status",
            "search_policy",
            "get_aftersales_context",
            "prepare_aftersales_request",
            "list_customer_orders",
            "get_managed_refund",
        }
    ),
}

_TASK_MODE_INSTRUCTIONS: dict[TaskMode, str] = {
    "shopping": (
        "当前任务为选购。保存用户约束。存在歧义先澄清。"
        "商品、库存和价格必须重新查询。"
        "报价仅包含工具计算的已知小计、未知运费与优惠应明确标注。"
        "修改购物车只生成待确认提案。"
        "查询关键词只填商品类型或名称，不要把预算和用途拼进 query。"
        "耳机的泛称查询使用 query=耳机；入耳式、头戴式、贴耳式放入 wearing_style，"
        "不要把佩戴方式重复拼成商品名称。"
        "佩戴方式、重量、续航和用途使用结构化筛选。"
        "不要入耳式应使用 excluded_wearing_styles=[in_ear]，不要擅自把它缩窄为仅头戴式。"
        "同任务跟进保留 SESSION_REFERENCE_DATA 的条件，只更新用户明确修改的项目。"
        "比较按候选展示顺序传 product_ids；"
        "用户选第二款时使用有序 candidate_product_ids 的第二个ID。"
        "选中后先用 get_product_detail 核对；加入购物车前先 get_cart，再准备 propose_cart_change。"
    ),
    "merchant_ops": (
        "当前任务为商家运营。基于获准商品事实准备内容或图片任务提案。未知参数不能编造。独立核对事实后再提出修改。任务受理、出图、"
        "采用、发布是不同状态。禁止自行发布或推断财务指标。"
        "查询一笔店铺订单、金额、商品或物流时用 get_managed_order，"
        "只传明确 order_id 或 order_no 中的一项。get_order/get_order_status 是顾客本人订单工具，"
        "不可用于替代商家订单读取；list_managed_orders 只用于列表发现，不能代替指定订单的精确核对。"
    ),
    "aftersales": (
        "当前任务为售后。先理解本轮完整意图，区分政策咨询、订单与物流查询和售后申请。"
        "只问退货期限、条件、入口等通用政策时，设置 dialogue.intent=policy_query，"
        "用 evidence.intent 引用本轮原文。直接调用一次 search_policy，"
        "query 使用退货、returns 等简短关键词，不查订单、不要求选单或提供原因、不准备提案。"
        "最终 JSON 设置 intent=policy_query，facts 只引用本次命中且相关的 items.N.title、"
        "items.N.source、items.N.version 和 items.N.text，按原文引用，不推断个案资格。"
        "未命中或检索失败时返回 unknown，不编造政策或追问订单。"
        "只查订单、商品明细、配送到哪里或退款进度时，"
        "设置 dialogue.intent=order_lookup 或 tracking，并用 evidence.intent 引用本轮原文。"
        "订单与物流查询不要求售后原因、不查政策、不准备申请提案。"
        "未给订单号时先 list_customer_orders；根据本人订单摘要中真实的商品名称、"
        "订单号、时间和状态判断哪些符合用户全部条件，不能展示不相关的最近订单。"
        "多笔订单都符合只读范围时，保留所有匹配订单，按需逐笔调用 get_order 或"
        "get_order_status；直接使用已返回的本人订单ID或订单号，不必先让用户选一笔。"
        "物流请求需查询每笔匹配订单的 get_order_status，已付款不能推断已发货、"
        "承运商、位置或送达时间。没有查到物流、尚未查询与查询失败分别如实说明。"
        "最终JSON的 facts 只引用匹配订单的原始 tool_call_id 与 items.N 字段路径；"
        "每笔至少引用 order_no 或 status，不改变原始数组序号，不夹带不匹配订单事实。"
        "没有足够证据确认目标、结果有未读分页或查询失败时说明实际范围与缺失，"
        "只在确实无法定位用户所指订单时询问订单号或必要条件。"
        "只有明确要求申请售后才进入下述申请流程，分别解释政策出处及版本、"
        "当前订单状态和待人工判断事项。收集必要信息、准备申请提案。"
        "聊天中的确认不能替代独立确认。不得编造退款期限或运费归责。"
        "准备售后申请且用户没有提供订单、无明确选中引用时，"
        "先 list_customer_orders，展示本人订单供选择，不为申请自动选择一笔。"
        "用户已明确给出订单ID或订单号时，直接 get_aftersales_context，"
        "仅传 order_id 或 order_no 中的一个；不要再重复列订单。"
        "该工具已验证本人权限，并返回当前订单ID、状态、币种、金额和已有售后记录。"
        "准备申请时这些事实已经足够，不要为重复核对状态或金额再调用 get_order/get_order_status。"
        "有明确物流或历史明细需求时才额外读取对应工具。"
        "准备售后申请时，当前订单读取成功但用户没有给出具体申请原因，立即结束工具调用，"
        "输出 outcome=needs_input、clarification_fields=[reason]，具体询问原因；"
        "此时不要查政策或准备提案，也不要自行填写理由。"
        "用户指定订单返回 not_found、PURCHASE_NOT_FOUND 或 forbidden/权限拒绝时，"
        "立即结束该订单任务，输出 unknown 或 needs_input 并请求本人订单号。"
        "不得换用本人其它订单，不要列出订单后自动选择一笔，也不要通过别的工具继续探查被拒绝的订单。"
        "本人当前订单与用户提供的原因均已明确后，政策只调用 search_policy 一次，"
        "query 使用 returns 或退货等简短关键词，按公开 policy_key、标题和正文读取当前政策。"
        "成功返回 items=[] 表示本次没有可引用的政策记录，立即停止政策搜索，"
        "不要改为 refund 等关键词反复查询，也不要编造政策来源、版本或适用性。"
        "只有本人当前订单已读取且用户原因已明确时，"
        "空政策结果仍可用 policy_ids=[] 调用 prepare_aftersales_request，"
        "仅保存等待独立确认的申请提案，并明确政策适用性需要人工审核。"
        "有政策时只使用本次成功返回的政策ID；不得把政策或历史引用当成额外权限。"
        "准备提案后即输出当前提案状态和确认步骤，不继续重复查询；"
        "不得把待确认提案说成申请已提交、退款已批准或资金已到账。"
    ),
}

_TASK_RESULT_INSTRUCTIONS = (
    "For this explicit task mode your final answer content MUST be JSON: "
    '{"outcome":"answer|needs_input|unknown", "content":"Chinese explanation or question", '
    '"constraints":{}, "clarification_fields":[], "facts":[{"tool_call_id":"observed id", '
    '"path":"dot.path.with.0.array.indices", "value":123}]}. '
    "Cite exact current successful observations, not historical messages. "
    "Fact paths are relative to each successful observation's output: "
    "use items.0.price_minor for a search and price_minor for a detail, without output. prefix. "
    "Cite only scalar fields, never whole objects, arrays or product identifiers. "
    "Keep content brief, at most 300 Chinese characters, and cite at most 12 distinct "
    "customer-relevant facts: prices, stock and requested specifications or order status. "
    "Do not repeat facts or cite has_more, product_version, published_revision "
    "or technical version. "
    "Use exact ProductFilter constraint names: max_price_minor, currency, product_type, "
    "wearing_style, excluded_wearing_styles, max_weight_g, min_battery_hours, "
    "noise_cancelling, use_case, exclude_terms, available_only, sort_by. "
    "Copy unchanged understood constraints into followups; an explicitly removed constraint "
    "may be null. Do not invent names such as budget_max_minor or require_in_stock. "
    "Never describe a proposal as executed. Unknown totals stay unknown. "
    "No citations means no verified business outcome. "
    "Include relevant policy sources when available."
)

TASK_INSTRUCTIONS: dict[TaskMode, str] = {
    mode: instructions + "\n\n" + _TASK_RESULT_INSTRUCTIONS
    for mode, instructions in _TASK_MODE_INSTRUCTIONS.items()
}
