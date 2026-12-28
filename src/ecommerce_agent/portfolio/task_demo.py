"""Allowlisted synthetic task decisions. Demonstrates wiring, not model ability."""
# ruff: noqa: RUF001

import json
import re
from collections.abc import Iterable, Mapping
from decimal import Decimal
from typing import Any, Literal

from pydantic import ValidationError

from ecommerce_agent.agent.models.contracts import (
    ModelAnswer,
    ModelRequest,
    ModelResponse,
    ModelToolCall,
    SystemMessage,
    ToolResultMessage,
    UserMessage,
)
from ecommerce_agent.agent.models.dialogue import is_policy_query
from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.commerce.shopping import ProductFact, ProductFilter
from ecommerce_agent.portfolio.fixtures import (
    PORTFOLIO_CART_PROMPT,
    PORTFOLIO_CATALOG_PROMPT,
    PORTFOLIO_PRODUCT_ID,
)
from ecommerce_agent.tools.contracts import (
    ToolCallRequest,
    ToolFailure,
    ToolSuccess,
    to_json_object,
    to_mutable_json_value,
)

_UUID = r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}"
_NUMBER = r"[0-9]{1,12}(?:\.[0-9]{1,2})?"
_STYLES = {
    "over_ear": r"包耳|罩耳|over[- ]ear",
    "on_ear": r"贴耳|压耳|on[- ]ear",
    "in_ear": r"入耳|in[- ]ear|earbuds?",
}


def _ordinal(prompt: str) -> int | None:
    match = re.search(r"第([一二两三四五六七八九十1-9])(?:款|个|笔|件|商品|订单)", prompt)
    if match:
        value = "一二三四五六七八九十".find(match[1]) + 1
        return (int(match[1]) if match[1].isdigit() else 2 if match[1] == "两" else value) - 1
    english = re.search(r"\b(first|second|third|fourth|fifth|sixth|seventh|eighth)\b", prompt, re.I)
    return (
        ("first", "second", "third", "fourth", "fifth", "sixth", "seventh", "eighth").index(
            english[1].lower()
        )
        if english
        else None
    )


def _shopping_constraints(
    prompt: str,
    references: SessionReferences,
) -> tuple[dict[str, object], bool]:
    previous = references.selected_constraints if references.selected_task == "shopping" else None
    values: dict[str, object] = {
        key: value
        for key, value in (previous or {}).items()
        if key in ProductFilter.model_fields and key != "limit"
    }
    if previous and "budget_minor" in previous and "max_price_minor" not in values:
        values["max_price_minor"] = previous["budget_minor"]
    updates: dict[str, object] = {}
    for type_, pattern in (
        ("headphones", r"耳机|headphones?|earbuds?"),
        ("speaker", r"音箱|speaker"),
        ("keyboard", r"键盘|keyboard"),
        ("charger", r"充电|charger"),
        ("lamp", r"台灯|lamp"),
    ):
        if re.search(pattern, prompt, re.I):
            updates["product_type"] = type_
            break
    for category, pattern in (
        ("digital", r"数码|digital"),
        ("home", r"家居|homeware"),
        ("daily", r"日用|daily"),
    ):
        if re.search(pattern, prompt, re.I):
            updates["category"] = category
    for currency, pattern in (
        ("CNY", r"人民币|(?<![美欧港日])元|\bCNY\b|\bRMB\b|￥|¥"),
        ("USD", r"美元|\bUSD\b"),
        ("EUR", r"欧元|\bEUR\b"),
    ):
        if re.search(pattern, prompt, re.I):
            updates["currency"] = currency
            break
    budget = re.search(
        rf"(?<![\d.\-])({_NUMBER})\s*(?:元|人民币|CNY|RMB|USD|EUR|美元|欧元)",
        prompt,
        re.I,
    ) or re.search(
        rf"(?:预算|budget|under)\s*(?:改成|改为|设为|to|is|为|是|[：:])?"
        rf"\s*(?:CNY|RMB|USD|EUR)?\s*({_NUMBER})",
        prompt,
        re.I,
    )
    if budget:
        updates["max_price_minor"] = int(Decimal(budget[1]) * 100)
    for use_case, pattern in (
        ("commute", r"通勤|commut"),
        ("office", r"办公|办公室|office"),
        ("sport", r"运动|sport|running"),
        ("travel", r"旅行|旅途|travel"),
        ("gaming", r"游戏|gaming"),
        ("home", r"居家|at home"),
    ):
        if re.search(pattern, prompt, re.I):
            updates["use_case"] = use_case
            break
    exclusions: list[str] = []
    for style, pattern in _STYLES.items():
        if re.search(
            rf"(?:不要|不选|排除|别选|no\s+|not\s+)(?:\s*\S{{0,3}}\s*)?(?:{pattern})", prompt, re.I
        ):
            exclusions.append(style)
        elif re.search(pattern, prompt, re.I):
            updates["wearing_style"] = style
    if exclusions:
        updates["excluded_wearing_styles"] = tuple(exclusions)
    weight = re.search(r"([0-9]{1,6})\s*(?:克|g)\s*(?:以内|以下|或更轻)?", prompt, re.I)
    if weight:
        updates["max_weight_g"] = int(weight[1])
    battery = re.search(
        r"续航\s*(?:至少|不低于|超过|>=|≥)?\s*([0-9]{1,4})\s*(?:小时|h)",
        prompt,
        re.I,
    ) or re.search(r"([0-9]{1,4})\s*小时\s*(?:以上|起)", prompt, re.I)
    if battery is None:
        battery = re.search(
            r"(?:at least|minimum)\s*([0-9]{1,4})\s*(?:hours?|h)\b",
            prompt,
            re.I,
        )
    if battery:
        updates["min_battery_hours"] = int(battery[1])
    if re.search(r"不要降噪|不带降噪|without noise.cancel", prompt, re.I):
        updates["noise_cancelling"] = False
    elif re.search(r"降噪|noise.cancel", prompt, re.I):
        updates["noise_cancelling"] = True
    for sort_by, pattern in (
        ("price_asc", r"价格从低到高|最便宜|cheapest|price.asc"),
        ("price_desc", r"价格从高到低|price.desc"),
        ("weight_asc", r"最轻|lightest|weight.asc"),
        ("battery_desc", r"续航最长|longest battery|battery.desc"),
    ):
        if re.search(pattern, prompt, re.I):
            updates["sort_by"] = sort_by
    terms = re.findall(r"(?:排除|不含)\s*[“\"']([^”\"']{1,50})[”\"']", prompt)
    if terms:
        updates["exclude_terms"] = tuple(terms)
    values.update(updates)
    return values, bool(updates)


def _quantity(prompt: str) -> tuple[int | None, bool]:
    count = re.search(
        r"(?:总数|数量|设为|改为|再加|添加|加入|加|买|add|quantity|set to)"
        r"[^0-9一二两三四五六七八九十]{0,10}([0-9]{1,3}|[一二两三四五六七八九十])\s*(?:件|个|副|more)?",
        prompt,
        re.I,
    )
    if count is None:
        count = re.fullmatch(
            r"\s*([0-9]{1,3}|[一二两三四五六七八九十])\s*(?:件|个|副|units?)?\s*",
            prompt,
            re.I,
        )
        if count is None:
            return None, False
        additive = False
    else:
        additive = not bool(re.search(r"总数|数量|设为|改为|set to", prompt, re.I))
    value = (
        int(count[1])
        if count[1].isdigit()
        else 2
        if count[1] == "两"
        else "一二三四五六七八九十".index(count[1]) + 1
    )
    return value, additive


def _reason(prompt: str) -> str | None:
    explicit = re.search(r"(?:原因|reason)\s*(?:是|为|[:：])?\s*(.+)", prompt, re.I)
    if explicit:
        return explicit[1].strip() if len(explicit[1].strip()) <= 500 else None
    match = re.search(
        r"商品损坏|破损|坏了|故障|无法正常使用|尺寸不合适|不想要了|不喜欢|少件|缺件|错发|"
        r"不符合描述|质量问题|damaged|broken|wrong item|missing item|"
        r"changed my mind|not working|doesn.t fit",
        prompt,
        re.I,
    )
    return match[0] if match else None


def _matches_current_product(value: dict[str, Any], constraints: dict[str, object]) -> bool:
    try:
        product = ProductFact.model_validate(value)
        criteria = ProductFilter.model_validate(constraints)
    except ValidationError:
        return False
    if criteria.category is not None and product.category != criteria.category:
        return False
    if criteria.currency is not None and product.currency != criteria.currency:
        return False
    if criteria.min_price_minor is not None and product.price_minor < criteria.min_price_minor:
        return False
    if criteria.max_price_minor is not None and product.price_minor > criteria.max_price_minor:
        return False
    if criteria.available_only and product.available <= 0:
        return False
    specs = product.specifications
    for field in ("product_type", "wearing_style", "noise_cancelling"):
        required = getattr(criteria, field)
        if required is not None and getattr(specs, field) != required:
            return False
    if criteria.excluded_wearing_styles and (
        specs.wearing_style is None or specs.wearing_style in criteria.excluded_wearing_styles
    ):
        return False
    if criteria.max_weight_g is not None and (
        specs.weight_g is None or specs.weight_g > criteria.max_weight_g
    ):
        return False
    if criteria.min_battery_hours is not None and (
        specs.battery_hours is None or specs.battery_hours < criteria.min_battery_hours
    ):
        return False
    if criteria.use_case is not None and criteria.use_case not in specs.use_cases:
        return False
    text = "\n".join((product.name, product.sku, product.description)).casefold()
    return (not criteria.query.strip() or criteria.query.strip().casefold() in text) and not any(
        term.casefold() in text for term in criteria.exclude_terms
    )


def task_demo(request: ModelRequest) -> ModelResponse | None:
    system = "\n".join(m.content for m in request.messages if isinstance(m, SystemMessage))
    mode = next(
        (
            name
            for name, label in (
                ("shopping", "选购"),
                ("merchant_ops", "商家运营"),
                ("aftersales", "售后"),
            )
            if "当前任务为" + label in system
        ),
        None,
    )
    if mode is None:
        return None
    users = [m for m in request.messages if isinstance(m, UserMessage)]
    prompt = users[-1].content if users else ""
    policy_only = mode == "aftersales" and is_policy_query(prompt)
    current_start = max(
        (index for index, m in enumerate(request.messages) if isinstance(m, UserMessage)),
        default=-1,
    )
    current_messages = request.messages[current_start + 1 :]
    available = {t.name for t in request.tools}
    observations = [
        m.result
        for m in current_messages
        if isinstance(m, ToolResultMessage) and isinstance(m.result, ToolSuccess)
    ]

    def latest(name: str) -> ToolSuccess | None:
        return next((r for r in reversed(observations) if r.tool_name == name), None)

    def data(result: ToolSuccess) -> dict[str, Any]:
        value = to_mutable_json_value(result.output)
        return value if isinstance(value, dict) else {}

    def call(name: str, args: Mapping[str, object]) -> ModelResponse:
        if latest(name) is not None:
            return answer("该步骤已读取当前结果，请补充明确条件后继续。", outcome="needs_input")
        if name not in available:
            return answer("当前阶段没有可用工具、请补充任务条件。", outcome="needs_input")
        return ModelToolCall(
            request=ToolCallRequest(
                tool_call_id="task-" + name, name=name, arguments=to_json_object(args)
            )
        )

    def answer(
        text: str,
        *,
        facts: Iterable[Mapping[str, object]] = (),
        constraints: Mapping[str, object] | None = None,
        outcome: Literal["answer", "needs_input", "unknown"] = "answer",
        clarification_fields: tuple[str, ...] = (),
    ) -> ModelAnswer:
        return ModelAnswer(
            content=json.dumps(
                {
                    "outcome": outcome,
                    **({"intent": "policy_query"} if policy_only else {}),
                    "content": text,
                    "facts": list(facts)[:40],
                    "constraints": constraints or {},
                    "clarification_fields": clarification_fields,
                },
                ensure_ascii=False,
            )
        )

    def claims(
        result: ToolSuccess, fields: tuple[str, ...], prefix: str = ""
    ) -> list[dict[str, object]]:
        value: Any = data(result)
        if prefix:
            for part in prefix.rstrip(".").split("."):
                if isinstance(value, dict):
                    value = value.get(part, {})
                elif isinstance(value, list) and part.isdigit() and int(part) < len(value):
                    value = value[int(part)]
                else:
                    value = {}
        return [
            {"tool_call_id": result.tool_call_id, "path": prefix + field, "value": value[field]}
            for field in fields
            if field in value and type(value[field]) in (str, int, bool)
        ]

    if any(
        isinstance(message, ToolResultMessage) and isinstance(message.result, ToolFailure)
        for message in current_messages
    ):
        return answer("工具读取或提案未成功、请核查当前状态后重新发起任务。", outcome="unknown")

    if mode == "shopping":
        if not prompt.startswith("多条件选购"):
            constraints, changed = _shopping_constraints(prompt, request.references)
            explicit = re.search(_UUID, prompt)
            ordinal = _ordinal(prompt)
            selected = explicit[0].lower() if explicit else None
            if prompt == PORTFOLIO_CART_PROMPT:
                # This exact existing fixture prompt identifies a product by its name;
                # words inside that name do not create new published specifications.
                constraints, changed = _shopping_constraints("", request.references)
                selected = str(PORTFOLIO_PRODUCT_ID)
            if selected is None and ordinal is not None:
                candidates = request.references.candidate_product_ids
                if (
                    request.references.products_truncated
                    or request.references.candidates_truncated
                    or not 0 <= ordinal < len(candidates)
                ):
                    return answer(
                        "请提供所选商品的明确编号；当前候选顺序不完整，不能确定这一款。",
                        outcome="needs_input",
                        constraints=constraints,
                        clarification_fields=("product_id",),
                    )
                selected = str(candidates[ordinal])
            cart_action = bool(
                re.search(r"购物车|\bcart\b|总数\s*(?:设为|改为)", prompt, re.I)
            ) and not bool(re.search(r"不要.*购物车|别.*购物车|do not.*cart", prompt, re.I))
            if (
                not cart_action
                and not changed
                and len(users) > 1
                and request.references.selected_task == "shopping"
                and _quantity(prompt)[0] is not None
                and re.search(r"购物车|\bcart\b", users[-2].content, re.I)
                and not re.search(r"不要.*购物车|别.*购物车|do not.*cart", users[-2].content, re.I)
            ):
                cart_action = True
            if (
                selected is None
                and not changed
                and request.references.selected_task == "shopping"
                and request.references.selected_product_id is not None
            ):
                selected = str(request.references.selected_product_id)
            if selected is not None:
                checked = latest("get_product_detail")
                if checked is None:
                    return call("get_product_detail", {"product_id": selected})
                current = data(checked)
                if current.get("product_id") != selected or not isinstance(
                    current.get("currency"), str
                ):
                    return answer("选中商品的当前事实无法核对，请重新选择。", outcome="unknown")
                currency = current["currency"]
                if constraints.get("currency") not in (None, currency):
                    return answer(
                        "当前商品币种与预算币种不同，请明确预算币种。",
                        outcome="needs_input",
                        constraints=constraints,
                        clarification_fields=("currency",),
                    )
                if (
                    re.search(r"查看|详情|view|detail", prompt, re.I)
                    and not cart_action
                    and not re.search(r"我选|选择|choose|select", prompt, re.I)
                ):
                    return answer(
                        "已读取这款商品的当前详情。",
                        facts=claims(
                            checked,
                            ("name", "description", "price_minor", "currency"),
                        ),
                        constraints=constraints,
                    )
                quantity, additive = _quantity(prompt)
                if cart_action:
                    cart = latest("get_cart")
                    if cart is None:
                        return call("get_cart", {"offset": 0, "limit": 10})
                    cart_data = data(cart)
                    rows = cart_data.get("items", [])
                    existing = next(
                        (
                            row
                            for row in rows
                            if isinstance(row, dict) and row.get("product_id") == selected
                        ),
                        None,
                    )
                    if (
                        quantity is None
                        or quantity > 99
                        or (
                            additive and existing is None and cart_data.get("has_more") is not False
                        )
                    ):
                        return answer(
                            "请明确这款商品在购物车中的最终总数量（0到99件）。",
                            outcome="needs_input",
                            constraints=constraints,
                            clarification_fields=("quantity",),
                        )
                    before = existing.get("quantity") if existing else 0
                    if type(before) is not int or before < 0:
                        return answer("购物车中的当前数量无法核对。", outcome="unknown")
                    quantity = quantity + before if additive else quantity
                    if not 0 <= quantity <= 99:
                        return answer(
                            "请将最终总数量控制在0到99件。",
                            outcome="needs_input",
                            constraints=constraints,
                            clarification_fields=("quantity",),
                        )
                else:
                    quantity = 1 if quantity is None else quantity
                quoted = latest("quote_purchase_plan")
                if quantity > 0 and quoted is None:
                    return call(
                        "quote_purchase_plan",
                        {
                            "currency": currency,
                            "lines": [{"product_id": selected, "quantity": quantity}],
                        },
                    )
                if quoted is not None:
                    quoted_data = data(quoted)
                    lines = quoted_data.get("lines", [])
                    if (
                        not isinstance(lines, list)
                        or len(lines) != 1
                        or not isinstance(lines[0], dict)
                        or lines[0].get("product", {}).get("product_id") != selected
                    ):
                        return answer("当前报价与所选商品不一致，请重新核对。", outcome="unknown")
                    if quoted_data.get("stock_sufficient") is not True:
                        return answer(
                            "当前库存不足，请调整数量或选择其他商品。",
                            outcome="needs_input",
                            constraints=constraints,
                            clarification_fields=("quantity",),
                        )
                    current_product = lines[0]["product"]
                    maximum = constraints.get("max_price_minor")
                    if (
                        type(maximum) is int
                        and current_product.get("price_minor", maximum + 1) > maximum
                    ):
                        return answer(
                            "当前价格超出你的预算，请调整预算或重新选购。",
                            outcome="needs_input",
                            constraints=constraints,
                            clarification_fields=("budget",),
                        )
                    if not _matches_current_product(current_product, constraints):
                        return answer(
                            "当前商品规格已无法满足之前的硬条件，请调整条件或重新选购。",
                            outcome="needs_input",
                            constraints=constraints,
                            clarification_fields=("product_id", "wearing_style"),
                        )
                proposed = latest("propose_cart_change")
                if cart_action and proposed is None:
                    return call(
                        "propose_cart_change", {"product_id": selected, "quantity": quantity}
                    )
                facts = (
                    claims(quoted, ("subtotal_minor", "currency", "stock_sufficient"))
                    if quoted
                    else []
                )
                if quoted:
                    facts += claims(
                        quoted, ("name", "price_minor", "currency", "available"), "lines.0.product."
                    )
                if proposed:
                    facts += claims(
                        proposed, ("status", "quantity", "requires_explicit_confirmation")
                    )
                return answer(
                    "购物车提案已准备，需在页面独立确认。"
                    if proposed
                    else "已核对当前报价，运费和优惠仍未知，库存未预留。",
                    facts=facts,
                    constraints=constraints,
                )
            if cart_action:
                return answer(
                    "请先选择要加入购物车的具体商品。",
                    outcome="needs_input",
                    constraints=constraints,
                    clarification_fields=("product_id",),
                )
            missing: list[str] = []
            if not constraints.get("product_type") and not constraints.get("query"):
                missing.append("product_type")
            if constraints.get("max_price_minor") is None:
                missing.append("budget")
            elif not constraints.get("currency"):
                missing.append("currency")
            if missing:
                questions = {
                    "product_type": "希望选购哪类商品？",
                    "budget": "你的预算上限和币种是什么？",
                    "currency": "预算使用什么币种，例如人民币CNY？",
                }
                return answer(
                    "".join(questions[field] for field in missing),
                    outcome="needs_input",
                    constraints=constraints,
                    clarification_fields=tuple(missing),
                )
            try:
                criteria = ProductFilter.model_validate(constraints)
                constraints = criteria.model_dump(mode="json", exclude_unset=True)
            except ValidationError:
                return answer(
                    "请核对预算、重量、续航和佩戴方式的条件范围。",
                    outcome="needs_input",
                    clarification_fields=("budget", "wearing_style"),
                )
            searched = latest("search_products_filtered")
            if searched is None:
                return call(
                    "search_products_filtered", {"available_only": True, **constraints, "limit": 8}
                )
            products = data(searched).get("items", [])
            if not isinstance(products, list) or not products:
                return answer(
                    "没有满足已知硬条件的商品，请调整预算或规格条件。",
                    outcome="needs_input",
                    constraints=constraints,
                    clarification_fields=("budget", "wearing_style"),
                )
            ids = [
                p["product_id"] for p in products[:8] if isinstance(p, dict) and "product_id" in p
            ]
            compared = latest("compare_products")
            if compared is None:
                return call("compare_products", {"product_ids": ids})
            facts = []
            for index, _ in enumerate(data(compared).get("items", [])[:8]):
                facts += claims(
                    compared, ("name", "price_minor", "currency", "available"), f"items.{index}."
                )
                facts += claims(
                    compared,
                    (
                        "product_type",
                        "wearing_style",
                        "weight_g",
                        "battery_hours",
                        "noise_cancelling",
                        "source",
                    ),
                    f"items.{index}.specifications.",
                )
            return answer(
                "已比较当前候选，可查看详情或选定一款后核对报价。",
                facts=facts,
                constraints=constraints,
            )
        budget = re.search(r"预算([0-9]{1,6})元", prompt)
        constraints = {
            "category": "digital",
            "currency": "CNY",
            "max_price_minor": int(budget[1]) * 100 if budget else 50000,
        }
        searched = latest("search_products_filtered")
        if searched is None:
            return call(
                "search_products_filtered", {**constraints, "available_only": True, "limit": 3}
            )
        products = data(searched).get("items")
        if not isinstance(products, list) or not products:
            return answer(
                "没有满足已知条件的商品、请调整约束。",
                outcome="needs_input",
                constraints=constraints,
            )
        ids = [p["product_id"] for p in products[:3] if isinstance(p, dict) and "product_id" in p]
        compared = latest("compare_products")
        if compared is None:
            return call("compare_products", {"product_ids": ids})
        quoted = latest("quote_purchase_plan")
        if quoted is None:
            current_products = data(compared).get("items", [])
            remaining = constraints["max_price_minor"]
            lines = []
            for candidate in sorted(
                (
                    p
                    for p in current_products
                    if isinstance(p, dict) and type(p.get("price_minor")) is int
                ),
                key=lambda p: p["price_minor"],
            ):
                if (
                    candidate.get("currency") == "CNY"
                    and candidate.get("available", 0) > 0
                    and 0 <= candidate["price_minor"] <= remaining
                    and "product_id" in candidate
                ):
                    lines.append({"product_id": candidate["product_id"], "quantity": 1})
                    remaining -= candidate["price_minor"]
                    if len(lines) == 2:
                        break
            if not lines:
                return answer(
                    "当前比较结果不满足预算或库存条件、请调整选购约束。",
                    outcome="needs_input",
                    constraints=constraints,
                )
            return call(
                "quote_purchase_plan",
                {"currency": "CNY", "lines": lines},
            )
        return answer(
            "已知商品小计由业务程序计算、运费与优惠未知。",
            facts=claims(quoted, ("subtotal_minor", "currency", "stock_sufficient")),
            constraints=constraints,
        )

    if mode == "merchant_ops":
        product = latest("get_managed_product")
        if product is None:
            reference = re.search(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", prompt)
            return call(
                "get_managed_product",
                {"product_id": reference[0] if reference else str(PORTFOLIO_PRODUCT_ID)},
            )
        current = data(product).get("product", {})
        if not isinstance(current, dict):
            return answer("商品事实不可读取。", outcome="unknown")
        facts = claims(
            product, ("name", "description", "price_minor", "currency", "version"), "product."
        )
        price_change = prompt.strip() == PORTFOLIO_CATALOG_PROMPT
        draft = str(current.get("description", ""))
        if not price_change:
            draft += " 公开演示内容建议、请由商家核对。"
        if (
            request.messages
            and isinstance(request.messages[0], SystemMessage)
            and request.messages[0].content.startswith(("CONTENT_SPECIALIST", "FACT_CHECKER"))
        ):
            return answer(
                draft
                if request.messages[0].content.startswith("CONTENT_SPECIALIST")
                else "已独立读取当前商品字段、文案仍需人工核对。",
                facts=facts,
            )
        proposed = latest("propose_catalog_change")
        if proposed is None:
            content = {
                key: current.get(key)
                for key in ("name", "description", "price_minor", "currency", "category", "images")
            }
            content["description"] = draft
            if price_change:
                content["price_minor"] = 32_900
            return call(
                "propose_catalog_change",
                {
                    "operation": "update",
                    "product_id": current.get("product_id"),
                    "expected_version": current.get("version"),
                    "sku": None,
                    "content": content,
                },
            )
        return answer(draft, facts=facts)

    if policy_only:
        policy = latest("search_policy")
        if policy is None:
            return call("search_policy", {"query": "退货 returns 售后", "limit": 3})
        policy_facts = [
            fact
            for index, _ in enumerate(data(policy).get("items", [])[:3])
            for fact in claims(policy, ("title", "source", "version", "text"), f"items.{index}.")
        ]
        if not policy_facts:
            return answer("未查到相关政策。", outcome="unknown")
        return answer("请参阅本次查询到的政策原文。", facts=policy_facts)

    number = re.search(
        r"(?:订单|\border)\s*(?:号)?\s*[:：#]?\s*([A-Za-z0-9_-]{1,64})", prompt, re.I
    )
    explicit_id = re.search(_UUID, prompt)
    order_no = number[1] if number else None
    ordinal = _ordinal(prompt)
    if order_no is None and explicit_id is None and ordinal is not None:
        orders = request.references.order_numbers
        if request.references.orders_truncated or not 0 <= ordinal < len(orders):
            return answer(
                "请提供明确订单号；当前订单列表不完整，不能确定这一笔。",
                outcome="needs_input",
                clarification_fields=("order_no",),
            )
        order_no = orders[ordinal]
    if (
        order_no is None
        and explicit_id is None
        and request.references.selected_task == "aftersales"
        and not request.references.orders_truncated
        and len(request.references.order_numbers) == 1
    ):
        order_no = request.references.order_numbers[0]
    context = latest("get_aftersales_context")
    if context is None:
        if explicit_id is not None:
            return call("get_aftersales_context", {"order_id": explicit_id[0]})
        if order_no is not None:
            return call("get_aftersales_context", {"order_no": order_no})
        orders_result = latest("list_customer_orders")
        if orders_result is None:
            return call("list_customer_orders", {"limit": 5})
        rows = data(orders_result).get("items", [])
        facts = []
        for index, _ in enumerate(rows[:5]):
            facts += claims(
                orders_result,
                ("order_no", "status", "currency", "total_amount_minor"),
                f"items.{index}.",
            )
        return answer(
            "请选择列表中的本人订单，再继续准备售后申请。"
            if rows
            else "没有查询到本人订单，请提供明确订单号或核对账户。",
            outcome="needs_input",
            facts=facts,
            clarification_fields=("order_no",),
        )
    current_order = data(context)
    if order_no is not None and current_order.get("order_no") != order_no:
        return answer("当前订单事实与所选订单不一致，请重新选择。", outcome="unknown")
    context_facts = claims(context, ("order_no", "status", "currency", "total_amount_minor"))
    if re.search(r"查看|进度|状态|status|view", prompt, re.I) and not re.search(
        r"申请|办理|退货|apply|return", prompt, re.I
    ):
        return answer("已读取当前订单与售后记录，请核对实际处理进度。", facts=context_facts)
    if current_order.get("status") in {
        "refunded",
        "refund_pending",
        "cancelled",
        "pending_payment",
    }:
        return answer(
            "已读取当前订单状态，请核对已有售后记录和申请条件。",
            facts=context_facts,
            outcome="needs_input",
            clarification_fields=("order_no",),
        )
    reason = _reason(prompt)
    if reason is None and len(users) > 1 and request.references.selected_task == "aftersales":
        previous_number = re.search(
            r"(?:订单|\border)\s+([A-Za-z0-9_-]{1,64})", users[-2].content, re.I
        )
        if previous_number is None or previous_number[1] == current_order.get("order_no"):
            reason = _reason(users[-2].content)
    if reason is None:
        return answer(
            "请说明这笔订单申请售后的具体原因，例如商品损坏或尺寸不合适。",
            facts=context_facts,
            outcome="needs_input",
            clarification_fields=("reason",),
        )
    policy = latest("search_policy")
    if policy is None:
        return call("search_policy", {"query": "returns", "limit": 5})
    proposed = latest("prepare_aftersales_request")
    if proposed is None:
        policies = data(policy).get("items", [])
        return call(
            "prepare_aftersales_request",
            {
                "order_id": data(context).get("order_id"),
                "reason": reason,
                "policy_ids": [
                    p["id"] for p in policies[:5] if isinstance(p, Mapping) and "id" in p
                ],
            },
        )
    facts = context_facts + claims(proposed, ("status", "requires_explicit_confirmation"))
    for index, _ in enumerate(data(policy).get("items", [])[:5]):
        facts += claims(policy, ("title", "source", "version"), f"items.{index}.")
    return answer("申请提案等待页面中的独立确认，订单政策适用性仍需人工审核。", facts=facts)
