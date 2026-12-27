"""Validate structured comparison parts against their own completed snapshots."""

# ruff: noqa: RUF001
import re
from collections.abc import Mapping
from typing import cast

from pydantic import JsonValue

from ecommerce_agent.agent.models.comparisons import ComparisonExplanation, UnknownComparisonField
from ecommerce_agent.agent.runtime.shopping_answers import _positive_support
from ecommerce_agent.agent.runtime.subject_spans import inside_product_name
from ecommerce_agent.agent.runtime.task_results import _Claim, _fact_entity, _read
from ecommerce_agent.presentation.customer_text import _plain, decorate_fact, readable_money
from ecommerce_agent.presentation.dialogue_answers import _eligible, _products
from ecommerce_agent.presentation.task_models import TaskFact
from ecommerce_agent.tools.contracts import ToolCallRequest, ToolExecutionResult, ToolSuccess


class ComparisonValidationError(ValueError):
    def __init__(
        self, message: str, *, stale: bool = False, issues: tuple[str, ...] = (),
    ) -> None:
        super().__init__(message)
        self.stale = stale
        self.issues = issues


_LABELS: dict[str, str] = {
    "weight_g": "重量",
    "battery_hours": "续航",
    "noise_cancelling": "是否支持主动降噪",
    "wearing_style": "佩戴方式",
    "use_cases": "用途规格",
    "bluetooth_version": "蓝牙版本",
    "charging_interface": "充电接口",
    "compatibility": "兼容机型清单",
    "switch_type": "轴体",
    "brightness": "亮度参数",
    "colour_temperature": "色温参数",
    "microphone_performance": "麦克风通话表现",
    "comfort_measurements": "佩戴舒适度评测",
    "sound_quality_measurements": "音质测评",
    "latency_measurements": "延迟测量",
    "noise_performance_measurements": "降噪效果评测",
}
_PUBLIC_FIELDS = {
    "weight_g": r"(?:重量|净重|重)\s*(?:为|约|是)?\s*\d+(?:\.\d+)?\s*(?:克|g\b|kg\b|公斤|千克)",
    "battery_hours": r"续航\s*(?:为|约|是|可达|最长|长达)?\s*\d+(?:\.\d+)?\s*(?:小时|h\b)",
    "noise_cancelling": r"(?:不支持|不具备|不带|没有)(?:主动)?降噪|主动降噪",
    "use_cases": (
        r"(?:适合|适用于|用于|面向)(?:日常)?(?:办公|居家|家用|通勤|运动|旅行|游戏)|"
        r"(?:办公|居家|家用|通勤|运动|旅行|游戏)(?:用途|场景)"
    ),
    "wearing_style": r"头戴式|入耳式|贴耳式|头戴耳机|入耳耳机|贴耳耳机",
    "bluetooth_version": r"(?:蓝牙|Bluetooth)\s*(?:版本)?\s*\d+(?:\.\d+)?",
    "charging_interface": r"USB[- ]?C|Type[- ]?C|Lightning|Micro[- ]?USB|充电接口",
    "compatibility": r"兼容",
    "switch_type": r"轴体|红轴|青轴|茶轴|银轴|黑轴",
    "brightness": r"亮度|流明|照度|\d+\s*(?:lm|lux)",
    "colour_temperature": r"色温|\d+\s*K\b",
    "microphone_performance": r"通话清晰|通话测试|通话评测|通话质量",
    "comfort_measurements": r"舒适度(?:测试|评测|测评)|佩戴(?:测试|评测|测评)",
    "sound_quality_measurements": r"音质(?:测试|评测|测评)|频响(?:测试|曲线)",
    "latency_measurements": r"延迟(?:测试|测量|\s*\d)|\d+\s*(?:毫秒|ms\b)",
    "noise_performance_measurements": r"降噪(?:测试|评测|测评|深度)|\d+\s*dB\b",
}
_NEGATIVE_NOISE_USE = re.compile(
    r"(?P<boundary>^|[。；;！？!?\n])(?P<claim>\s*(?:取舍是)?"
    r"(?:需要|要求)(?:主动)?降噪(?:的)?场景下不适用)(?=[。；;！？!?\n]|$)"
)


def _value(product: Mapping[str, object], field: str) -> object:
    if field == "price_minor":
        value = product.get(field)
    else:
        specs = product.get("specifications")
        if (
            not isinstance(specs, Mapping)
            or not isinstance(specs.get("source"), str)
            or not str(specs["source"]).strip()
        ):
            return None
        value = specs.get(field)
    if value is None:
        return None
    if field in {"price_minor", "weight_g", "battery_hours"}:
        if type(value) is not int or value < 0:
            raise ComparisonValidationError("数值规格必须是有来源的非负整数。")
    elif field == "noise_cancelling" and type(value) is not bool:
        raise ComparisonValidationError("降噪支持状态必须是有来源的布尔值。")
    elif field == "wearing_style" and value not in {"in_ear", "over_ear", "on_ear"}:
        raise ComparisonValidationError("佩戴方式不是有效公开规格。")
    elif field == "use_cases" and (
        not isinstance(value, (tuple, list))
        or any(
            v
            not in {
                "office",
                "home",
                "commute",
                "sport",
                "travel",
                "gaming",
            }
            for v in value
        )
    ):
        raise ComparisonValidationError("用途规格格式无效。")
    return value


def _uncertain_mention(text: str, start: int, end: int) -> bool:
    prefix, suffix = text[max(0, start - 40) : start], text[end : end + 25]
    return bool(
        re.search(
            r"(?:尚未|未|没有)(?:提供|标注|说明|给出|确认|进行|完成)"
            r"(?:具体|明确|相关|准确|是否|能否|支持|版本|资料|信息|数据|\s)*$|"
            r"(?:不清楚|未知|无法确认|不能确认)(?:是否|能否|支持|版本|\s)*$|"
            r"(?:没有|无)(?:相关|具体|任何|足够)?$|(?:是否|能否)(?:支持|使用|采用)?$",
            prefix,
        )
        or re.match(
            r"\s*(?:数据|资料|参数|规格|报告|支持情况)?\s*"
            r"(?:未知|未提供|尚未|不详|待确认)",
            suffix,
        )
    )


def _missing(product: Mapping[str, object], field: UnknownComparisonField) -> bool:
    value = _value(product, field)
    if value is not None and not (field == "use_cases" and value in ([], ())):
        return False
    if field not in _PUBLIC_FIELDS:
        return True
    public = " ".join(str(product.get(k, "")) for k in ("name", "description"))
    if field == "bluetooth_version":
        for match in re.finditer(
            r"(?:不支持|未支持|不具备|没有|无)(?:蓝牙|Bluetooth)", public, re.I
        ):
            if not _uncertain_mention(public, match.start(), match.end()) and not re.search(
                r"并非|不是",
                public[max(0, match.start() - 4) : match.start()],
            ):
                return False
    return not any(
        not _uncertain_mention(public, m.start(), m.end())
        and not (
            field == "use_cases"
            and re.search(r"(?:不|并非|未必|不一定|可能|或许)$", public[: m.start()])
        )
        for m in re.finditer(_PUBLIC_FIELDS[field], public, re.I)
    )


def _money_currency(left: Mapping[str, object], right: Mapping[str, object]) -> str:
    currency = left.get("currency")
    if (
        not isinstance(currency, str)
        or not re.fullmatch(r"[A-Z]{3}", currency)
        or right.get("currency") != currency
    ):
        raise ComparisonValidationError("金额比较需要相同且明确的币种。")
    return currency


def _admissible(
    product: Mapping[str, object],
    constraints: Mapping[str, JsonValue],
    preferences: tuple[str, ...],
) -> bool:
    features = constraints.get("required_features") or ()
    public = str(product.get("name", "")) + " " + str(product.get("description", ""))
    return (
        _eligible(product, constraints, preferences)
        and isinstance(features, (tuple, list))
        and all(isinstance(f, str) and _positive_support(f, public) for f in features)
    )


def render_structured_comparison(
    explanation: ComparisonExplanation,
    introduction: str,
    claims: tuple[_Claim, ...],
    observations: tuple[ToolExecutionResult, ...],
    requests: tuple[ToolCallRequest, ...],
    constraints: Mapping[str, JsonValue],
    preference_fields: tuple[str, ...],
) -> tuple[str, tuple[TaskFact, ...]]:
    # Imported at call time: the adapter owns envelope parsing; this module owns
    # independent per-group data/part validation and never calls a model/tool.
    from ecommerce_agent.agent.runtime.shopping_comparisons import _comparison_supported, _name

    completed = [
        r for r in observations if isinstance(r, ToolSuccess) and r.tool_name == "compare_products"
    ]
    approved = {r.tool_call_id: r for r in requests if r.name == "compare_products"}
    if not approved or tuple(g.tool_call_id for g in explanation.groups) != tuple(
        r.tool_call_id for r in completed
    ):
        raise ComparisonValidationError("比较分组必须完整对应本轮已完成的调用顺序。")
    if len({r.tool_call_id for r in completed}) != len(completed):
        raise ComparisonValidationError("比较来源调用不能重复。")
    completed_ids: set[tuple[str, ...]] = set()
    for result in completed:
        request = approved.get(result.tool_call_id)
        result_rows = result.output.get("items") if isinstance(result.output, Mapping) else None
        completed_order = (
            tuple(str(p.get("product_id")) for p in result_rows if isinstance(p, Mapping))
            if isinstance(result_rows, (list, tuple))
            else ()
        )
        expected = request.arguments.get("product_ids") if request is not None else None
        if (
            not isinstance(expected, (list, tuple))
            or completed_order != tuple(expected)
            or not 2 <= len(completed_order) <= 10
            or len(set(completed_order)) != len(completed_order)
        ):
            raise ComparisonValidationError("比较分组与实际获准的有序商品不一致。")
        completed_ids.add(completed_order)
    for request in approved.values():
        requested_ids = request.arguments.get("product_ids")
        if (
            not isinstance(requested_ids, (tuple, list))
            or any(not isinstance(identity, str) for identity in requested_ids)
            or tuple(str(identity) for identity in requested_ids) not in completed_ids
        ):
            raise ComparisonValidationError("仍有比较请求尚未成功完成。")

    successful = [r for r in observations if isinstance(r, ToolSuccess)]
    latest = _products(successful)
    source_claims = {(c.tool_call_id, c.path.removeprefix("output.")) for c in claims}
    facts: dict[tuple[str, str], TaskFact] = {}

    def add_fact(result: ToolSuccess, path: str, identity: str) -> None:
        key = (result.tool_call_id, path)
        if key in facts:
            return
        entity, _ = _fact_entity(result.output, path)
        value = _read(result.output, path)
        if (
            entity != ("product_id", identity)
            or isinstance(value, (Mapping, list, tuple))
            or value is None
        ):
            raise ComparisonValidationError("比较依据必须是同一商品的非空标量。")
        if type(value) is int and abs(value) > 2**53 - 1:
            raise ComparisonValidationError("必要数值引用超出当前展示字段范围，不能完整展示。")
        facts[key] = decorate_fact(
            TaskFact(
                tool_call_id=result.tool_call_id,
                tool_name=result.tool_name,
                path=path,
                value=cast(JsonValue, value),
            ),
            result,
        )
        if len(facts) > 40:
            raise ComparisonValidationError("比较必要依据超过展示上限，请缩小比较范围。")

    groups: list[tuple[ToolSuccess, list[dict[str, object]], list[dict[str, object]]]] = []
    for result in completed:
        raw = cast(Mapping[str, object], result.output)["items"]
        rows = [dict(cast(Mapping[str, object], p)) for p in cast(tuple[object, ...], raw)]
        subjects: list[dict[str, object]] = []
        for product in rows:
            identity = str(product.get("product_id"))
            newest = latest.get(identity)
            if newest is None or any(
                product.get(k) != newest[0].get(k)
                for k in (
                    "name",
                    "description",
                    "price_minor",
                    "currency",
                    "available",
                    "specifications",
                )
            ):
                raise ComparisonValidationError("比较来源快照已经过期，请重新比较。", stale=True)
            name = _name(product.get("name"))
            if not name:
                raise ComparisonValidationError("比较对象缺少可识别的公开名称。")
            subject = {**product, "name": name, "_source_name": product.get("name")}
            specs = product.get("specifications")
            if (
                isinstance(specs, Mapping)
                and isinstance(specs.get("source"), str)
                and str(specs["source"]).strip()
            ):
                subject.update({"specifications." + str(k): v for k, v in specs.items()})
            subjects.append(subject)
        if len({s["name"] for s in subjects}) != len(subjects):
            raise ComparisonValidationError("同名比较对象需要进一步区分。")
        groups.append((result, rows, subjects))
    if introduction != "比较说明":
        raise ComparisonValidationError("content只填写比较说明，完整自然理由放逐件reason。")
    rendered = [introduction]
    reason_issues: list[str] = []
    for group_index, (group, (result, rows, subjects)) in enumerate(
        zip(explanation.groups, groups, strict=True)
    ):
        ids = [str(p.get("product_id")) for p in rows]
        if tuple(str(i.product_id) for i in group.items) != tuple(ids):
            raise ComparisonValidationError("逐件说明必须保留该分组的全部商品、数量和顺序。")
        if len(explanation.groups) > 1:
            rendered.append(f"第{group_index + 1}组")
        by_id = dict(zip(ids, rows, strict=True))
        index_by_id = {identity: i for i, identity in enumerate(ids)}

        def numeric_pair(
            left: str,
            right: str,
            field: str,
            *,
            group_products: Mapping[str, dict[str, object]] = by_id,
            source_result: ToolSuccess = result,
            indices: Mapping[str, int] = index_by_id,
        ) -> tuple[int, int]:
            if left == right or left not in group_products or right not in group_products:
                raise ComparisonValidationError("数值比较只能使用本组两个不同的真实商品。")
            values = [_value(group_products[identity], field) for identity in (left, right)]
            if any(type(v) is not int for v in values):
                raise ComparisonValidationError("数值比较缺少同单位且有来源的规格。")
            for identity in (left, right):
                prefix = f"items.{indices[identity]}."
                add_fact(
                    source_result,
                    prefix
                    + ("price_minor" if field == "price_minor" else "specifications." + field),
                    identity,
                )
                if field == "price_minor":
                    add_fact(source_result, prefix + "currency", identity)
            if field == "price_minor":
                _money_currency(group_products[left], group_products[right])
            return cast(int, values[0]), cast(int, values[1])

        for ordinal, item in enumerate(group.items):
            identity = str(item.product_id)
            own = by_id[identity]
            reason_path = f'comparison.groups.{group_index}.items.{ordinal}.reason'
            negative_conditions = [m for m in _NEGATIVE_NOISE_USE.finditer(item.reason)
                                   if not inside_product_name(
                                       item.reason, m.start('claim'), m.end('claim'),
                                       (str(subjects[ordinal]['name']),),
                                   )]
            negative_supported = (
                not negative_conditions or _value(own, 'noise_cancelling') is False
            )
            verification_reason = item.reason
            if negative_conditions and negative_supported:
                add_fact(result, f'items.{ordinal}.specifications.noise_cancelling', identity)
                for match in reversed(negative_conditions):
                    verification_reason = (
                        verification_reason[:match.start('claim')]
                        + '不支持降噪' + verification_reason[match.end('claim'):]
                    )
            cross_product_reason = (
                any(
                    str(s["name"]) in item.reason
                    for s in subjects
                    if str(s.get("product_id")) != identity
                )
                or any(
                    not inside_product_name(
                        item.reason, match.start(), match.end(), (str(subjects[ordinal]["name"]),)
                    )
                    for match in re.finditer(
                        r"前者|后者|另一款|另外一款|第[一二三四五六七八九十0-9]+[款件个]",
                        item.reason,
                    )
                )
                or re.search(
                    r'(?:两款|两者|两件|双方|每款|它们)(?:都|均|也|的)?'
                    r'(?:支持|不支持|是|为|重|重量|续航|售价|价格|采用|具备|带有|标注|属于|头戴|入耳|贴耳)',
                    item.reason,
                ) is not None
            )
            if cross_product_reason:
                reason_issues.append(
                    reason_path + '不能使用另一商品名称或序号/另一款指代；'
                    '只保留本商品用途与已知规格，跨商品差异放differences/选择条件放preferences。'
                )
            elif not negative_supported:
                reason_issues.append(reason_path + '所述降噪用途限制需要明确的有来源False规格。')
            elif not _comparison_supported(
                    str(subjects[ordinal]["name"]) + "。" + verification_reason,
                    subjects,
                    constraints,
                    preference_fields,
                    scope_product_id=identity,
                ):
                reason_issues.append(
                    reason_path + '的条件或规格表达无法核实；只说明本商品用途与有依据事实，'
                    '选择条件放preferences，缺失资料放unknowns，不添加能力保证。'
                )
            for reference in item.fact_refs:
                path = reference.path.removeprefix("output.")
                if (
                    reference.tool_call_id != result.tool_call_id
                    or not path.startswith(f"items.{ordinal}.")
                    or (reference.tool_call_id, path) not in source_claims
                ):
                    raise ComparisonValidationError("逐件理由的引用必须是本组该商品已核对的标量。")
                add_fact(result, path, identity)
            rendered.append(f"{ordinal + 1}. **{_plain(str(own['name']))}**：{item.reason}")
            seen_preferences: set[tuple[str, str | None]] = set()
            for preference in item.preferences:
                against = (
                    str(preference.against_product_id) if preference.against_product_id else None
                )
                preference_key = (preference.kind, against)
                if preference_key in seen_preferences or not _admissible(
                    own, constraints, preference_fields
                ):
                    raise ComparisonValidationError("选择条件重复或商品不符合当前硬条件。")
                seen_preferences.add(preference_key)
                if preference.kind == "noise_cancelling":
                    if against is not None or _value(own, "noise_cancelling") is not True:
                        raise ComparisonValidationError("需要降噪的选择必须有明确支持来源。")
                    add_fact(result, f"items.{ordinal}.specifications.noise_cancelling", identity)
                    rendered.append("   如果需要降噪，可以考虑这款；公开规格明确标注支持降噪。")
                else:
                    field, label = {
                        "lower_price": ("price_minor", "控制预算"),
                        "lighter_weight": ("weight_g", "较轻重量"),
                        "longer_battery": ("battery_hours", "较长续航"),
                    }[preference.kind]
                    if against is None:
                        raise ComparisonValidationError("数值选择条件需要明确的本组另一商品。")
                    a, b = numeric_pair(identity, against, field)
                    if not (a > b if preference.kind == "longer_battery" else a < b):
                        raise ComparisonValidationError("选择条件的数值方向与本组公开数据不符。")
                    other_name = _plain(str(by_id[against]["name"]))
                    rendered.append(f"   如果更看重{label}，相较{other_name}，可以考虑这款。")
        seen_differences: set[tuple[str, str, str]] = set()
        for difference in group.differences:
            left, right = str(difference.left_product_id), str(difference.right_product_id)
            ordered_pair = sorted((left, right))
            difference_key = (difference.field, ordered_pair[0], ordered_pair[1])
            if difference_key in seen_differences:
                raise ComparisonValidationError("同一组的同一数值差异不能重复。")
            seen_differences.add(difference_key)
            a, b = numeric_pair(left, right, difference.field)
            label = {"price_minor": "当前售价", "weight_g": "重量", "battery_hours": "续航"}[
                difference.field
            ]
            left_name, right_name = (
                _plain(str(by_id[left]["name"])),
                _plain(str(by_id[right]["name"])),
            )
            if a == b:
                rendered.append(f"{left_name}与{right_name}的{label}相同。")
                continue
            delta = abs(a - b)
            direction = (
                ("高" if a > b else "低")
                if difference.field == "price_minor"
                else (
                    ("重" if a > b else "轻")
                    if difference.field == "weight_g"
                    else ("长" if a > b else "短")
                )
            )
            if difference.field == "price_minor":
                currency = _money_currency(by_id[left], by_id[right])
                amount = readable_money(delta, currency).replace(" 元", "元")
            else:
                amount = str(delta) + ("克" if difference.field == "weight_g" else "小时")
            rendered.append(f"{left_name}的{label}比{right_name}{direction}{amount}。")
        seen_unknowns: set[tuple[str, str]] = set()
        for unknown in group.unknowns:
            unknown_ids = [str(i) for i in unknown.product_ids]
            if len(set(unknown_ids)) != len(unknown_ids) or any(
                i not in by_id for i in unknown_ids
            ):
                raise ComparisonValidationError("未知项必须只引用本组不同的商品。")
            for identity in unknown_ids:
                unknown_key = (unknown.field, identity)
                if unknown_key in seen_unknowns or not _missing(by_id[identity], unknown.field):
                    raise ComparisonValidationError("不能把已知的公开规格或已提供资料说成未知。")
                seen_unknowns.add(unknown_key)
            names = "、".join(_plain(str(by_id[i]["name"])) for i in unknown_ids)
            rendered.append(
                f"{names}的当前公开资料尚未提供可核验的{_LABELS[unknown.field]}，暂不能据此比较。"
            )
    if reason_issues:
        chunks: list[str] = []
        for issue in reason_issues:
            if chunks and len(chunks[-1]) + len(issue) + 1 <= 800:
                chunks[-1] += '；' + issue
            else:
                chunks.append(issue)
        raise ComparisonValidationError('逐件理由未通过核对。', issues=tuple(chunks))
    return "\n\n".join(rendered), tuple(facts.values())
