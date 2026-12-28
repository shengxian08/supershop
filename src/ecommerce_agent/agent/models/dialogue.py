"""Bounded conversation decisions. These fields never grant business permission."""

# ruff: noqa: RUF001

import re
from dataclasses import dataclass
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, JsonValue


def _small_number(raw: str) -> int | None:
    raw = raw.replace("两", "二")
    digits = {char: number for number, char in enumerate("零一二三四五六七八九")}
    if raw.isascii() and raw.isdigit():
        return int(raw)
    if raw in digits:
        return digits[raw]
    if re.fullmatch(r"[一二三四五六七八九]?十[一二三四五六七八九]?", raw):
        tens, _, ones = raw.partition("十")
        return digits.get(tens, 1) * 10 + digits.get(ones, 0)
    return None


def _anaphoric_positions(text: str, count: int, *, negated: bool) -> set[int | None]:
    positions: set[int | None] = set()
    for anaphor in re.finditer(r'(?:换掉|替换|换)(?:它|这个|这件|这款|那个|那件|那款)', text):
        prefix = re.split(r'[，。；,.!?？]', text[:anaphor.start()])[-1]
        denied = bool(re.search(
            r'(?:别|不要|不用|不必|无需|不需要|不想)'
            r'(?:(?:再|重新|继续|贸然|随便|擅自|直接|轻易|又|先|马上|立刻|急着|去|地)\s*)*$',
            prefix,
        ))
        if denied != negated:
            continue
        targets = re.findall(r'第\s*([一二三四五六七八九十两0-9]+)\s*(?:款|件|个|项)',
                             text[:anaphor.start()])
        if targets:
            values = {_small_number(raw) for raw in targets}
            position = next(iter(values)) if len(values) == 1 else None
            positions.add(position - 1 if position is not None and 0 < position <= count
                          else None)
    return positions


def preserved_replacement_positions(text: str, count: int) -> frozenset[int | None]:
    """Keep explicitly denied anaphoric changes separate from positive requests."""
    return frozenset(_anaphoric_positions(text, count, negated=True)
                     - _anaphoric_positions(text, count, negated=False))


_PRODUCT_ORDINAL = re.compile(
    r"第\s*([一二三四五六七八九十百千万零0-9]+)\s*(?:个|件|款)?"
    r"(?!\s*[一二三四五六七八九十百千万零0-9轮次])"
)
_RELATIVE_PRODUCT_SUFFIX = (
    r'(?:的|那|这|\s)*(?:[一二两三四五六七八九十百千万零0-9]+|几|多|若干)?(?:个|件|款)'
)
_RELATIVE_PRODUCT_ORDINAL = re.compile(
    r'(?P<first>首位|(?:头|首|开头)' + _RELATIVE_PRODUCT_SUFFIX + r')|'
    r'(?P<middle>中间)|(?P<last>末位|最后' + _RELATIVE_PRODUCT_SUFFIX + r')'
)


def bounded_product_position(message: str, size: int) -> tuple[bool, int | None]:
    """Resolve one explicit position; callers must bind its list source separately."""
    numeric = tuple(_PRODUCT_ORDINAL.finditer(message))
    relative = tuple(_RELATIVE_PRODUCT_ORDINAL.finditer(message))
    if not numeric and not relative:
        return False, None
    if not 1 <= size <= 20 or len(numeric) + len(relative) != 1:
        return True, None
    if relative:
        suffix = re.split(r"[，,。；;！!？?\n]", message[relative[0].end():], maxsplit=1)[0]
        suffix = re.sub(r'^(?:首位|开头|首|头|中间|末位|最后)', '', relative[0].group()) + suffix
        quantity = re.match(
            r"(?:的|那|这|排|第|\s)*([一二两三四五六七八九十百千万零0-9]+|几|多|若干)"
            r"\s*(?:个|件|款|项)", suffix,
        )
        if quantity is not None and quantity.group(1) not in {"一", "1"}:
            return True, None
    if numeric:
        value = _small_number(numeric[0].group(1))
        index = value - 1 if value is not None else None
    elif relative[0].group('first') is not None:
        index = 0
    elif relative[0].group('middle') is not None:
        index = size // 2 if size % 2 else None
    else:
        index = size - 1
    return True, index if index is not None and 0 <= index < size else None


def replacement_reference(
    text: str, count: int, *, semantic_revision: bool = False,
) -> tuple[bool, int | None]:
    """Resolve one local replacement; ambiguous targets never authorize a whole-list change."""
    if semantic_revision:
        # The runtime supplies the checked revision intent and list source. This
        # fallback binds only a position; it cannot infer intent or select an ID.
        referenced: set[int | None] = set()
        keep = r'(?:保留|保持|沿用|照旧|留着|留下|留住)'
        for clause in re.split(
            r'[，。；;,.!?？\n]|(?:并且|并|而且|且)(?=(?:' + keep + r'|'
            r'(?:把|将)?(?:第|中间|正中|首位|头一|首个|开头|末位|最后)))', text,
        ):
            found, position = bounded_product_position(clause, count)
            if not found:
                continue
            preserved = False
            for match in re.finditer(keep, clause):
                before = clause[:match.start()]
                denial = re.search(
                    r'(?:不(?:要|用|必|需(?:要)?|想|能|可(?:以)?|应(?:该)?|该|得)?|别|无需)'
                    r'(?:(?:再|继续|先)\s*)*$', before,
                )
                if denial is None or re.search(
                    r'(?:不是|并非|不要|别|不)(?:再|继续|先)?$', before[:denial.start()],
                ):
                    preserved = True
            if preserved or re.search(
                r'不变|不动|'
                r'(?:别|不要|不用|不必|无需|不需要|不想)'
                r'(?:(?:再|重新|继续|先|马上|立刻|去)\s*)*'
                r'(?:动|改|调整|更换|换|替换|另选|重选|选|挑)',
                clause,
            ):
                continue
            referenced.add(position)
        return bool(referenced), next(iter(referenced)) if len(referenced) == 1 else None
    number = r"([一二三四五六七八九十两0-9]+)"
    unit = r"(?:款|件|个|项)"
    action = r"(?:换掉|替换|换|另选|重选|重新选)"
    positions: set[int | None] = set()
    for pattern in (
        rf"第\s*{number}\s*{unit}[^，。；,.!?？]{{0,12}}?{action}",
        rf"(?:换掉|替换|换|不要)第\s*{number}\s*{unit}",
    ):
        for match in re.finditer(pattern, text):
            value = _small_number(match.group(1))
            positions.add(value - 1 if value is not None and 0 < value <= count else None)
    for word, position in (
        (r"中间|正中", count // 2 if count % 2 == 1 else None),
        (r"首位|首个|开头", 0 if count else None),
        (r"末位|末尾|最后", count - 1 if count else None),
    ):
        if re.search(
            rf"(?:{word})[^，。；,.!?？]{{0,12}}?{action}|"
            rf"{action}[^，。；,.!?？]{{0,8}}?(?:{word})", text,
        ):
            plural = re.search(rf"(?:{word})(?:的)?\s*{number}\s*{unit}", text)
            if plural and _small_number(plural.group(1)) != 1:
                position = None
            positions.add(position)
    # Inspect every anaphoric action, including those after a directly named
    # target. More than one possible antecedent cannot authorize one local edit.
    positions.update(_anaphoric_positions(text, count, negated=False))
    return bool(positions), next(iter(positions)) if len(positions) == 1 else None


def requested_recommendation_count(text: str, *, semantic_revision: bool = False) -> int | None:
    """Read a requested choice count, excluding stock, reasons and negated requests."""
    requested: int | None = None
    local_replacement = replacement_reference(text, 21, semantic_revision=semantic_revision)[0]
    for match in re.finditer(
        r"(?:推荐|挑选|给我|挑|选|添|改为|改成|改到|调整为|增加到|减少到|缩减到|缩到|维持|"
        r"只给(?:我)?|只留|(?:^|[，。；])(?:仍(?:然)?)?要)\s*"
        r"([一二三四五六七八九十两0-9]+)\s*(?:款|件|个|样|项|种|副)",
        text,
    ):
        prefix = re.split(r"[，。；,.!?？]", text[:match.start()])[-1]
        suffix = text[match.end():]
        resizing = bool(re.match(
            r"改为|改成|改到|调整为|增加到|减少到|缩减到|缩到|只留", match.group(),
        ) or re.search(r"整份|整张|全部|总共|一共", prefix))
        if (
            re.search(r"(?:不要|别|不用|不需要)(?:再|重新)?$", prefix)
            or re.search(r"为什么|为啥|解释|之前|上次|刚才", prefix)
            or re.match(r"(?:推荐)?(?:理由|原因|解释|依据|建议)", suffix)
            or (local_replacement and not resizing)
            or (
                re.search(
                    r"第[一二三四五六七八九十两0-9]+[款件个项]|"
                    r"中间|正中|首位|首个|开头|末位|末尾|最后", prefix,
                )
                and not re.search(r"整份|整张|全部|总共|一共", prefix)
                and re.match(r"(?:选|挑)", match.group())
            )
        ):
            continue
        number = _small_number(match.group(1))
        if number is not None and number > 0:
            requested = number
    return requested


def is_policy_query(message: str) -> bool:
    """Recognize general policy questions without taking over an application request."""
    text = message.partition("\n\n附件：")[0]
    if not re.search(r"售后|退[货款换]|换货|\b(?:return|refund)\b", text, re.I):
        return False
    if re.search(
        r"(?:帮我|我要|我想|(?<!申)请|为我)(?:直接)?(?:申请|办理|提交|退货|退款)|"
        r"(?:准备|提交|办理).{0,8}(?:申请|提案)|物流|快递|运单|进度|状态|到哪|"
        r"(?:查|看).{0,4}(?:我的)?订单|订单(?:号)?\s*[A-Za-z0-9]", text
    ):
        return False
    return bool(re.search(
        r"政策|规则|规定|期限|时限|有效期|几天|多少天|多久|多长时间|条件|要求|入口|在哪|哪里|哪儿|"
        r"如何|怎么(?:申请|办理|退货)|\b(?:policy|requirements|deadline)\b", text, re.I
    ))


type TurnIntent = Literal[
    "browse_catalog",
    "recommend",
    "explain_recommendation",
    "revise_recommendation",
    "product_detail",
    "compare",
    "quote",
    "order_lookup",
    "tracking",
    "policy_query",
    "aftersale_request",
]
type QuestionField = Literal["use_case", "budget", "selection", "constraints", "order", "reason"]
type DialogueEvidence = Annotated[str, Field(strict=True, min_length=1, max_length=200)]
type RevisionMode = Literal['reselect', 'replace_one', 'replace_all']
type DialogueRemovalItems = Annotated[
    list[Annotated[str, Field(strict=True, min_length=1, max_length=100)]],
    Field(min_length=1, max_length=10),
]


class FactReference(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    tool_call_id: str = Field(min_length=1, max_length=128)
    path: str = Field(min_length=1, max_length=160)


class Recommendation(BaseModel):
    """An ordered choice with an explanation grounded in public observations."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    product_id: UUID
    reason: str = Field(min_length=1, max_length=1200)
    fact_refs: tuple[FactReference, ...] = Field(min_length=1, max_length=40)


class RevisionTarget(BaseModel):
    """A proposed position and local current-user quote, still requiring source validation."""

    model_config = ConfigDict(frozen=True, extra='forbid')
    position: int = Field(strict=True, ge=1, le=20,
                          description='One-based position in the declared complete source list.')
    quote: DialogueEvidence = Field(description=
        'Exact local current-user target quote, containing an ordinal, relative position, '
        'or unique full saved product name. Exclude source round numbers and other clauses. '
        'The server checks the quote in its surrounding current-user clause and source list.')


@dataclass(frozen=True, slots=True)
class RevisionPlan:
    """Ephemeral server-checked revision scope; it is never part of a saved result DTO."""

    mode: RevisionMode
    original_ids: tuple[UUID, ...] = ()
    target_index: int | None = None
    source_valid: bool = True

    @property
    def replacement(self) -> tuple[bool, int | None]:
        return self.mode == 'replace_one', self.target_index


def bound_revision_target(message: str, target: RevisionTarget, names: tuple[str, ...]) -> bool:
    """Validate the declared target evidence, without classifying the user's action."""
    if target.quote not in message or not 1 <= target.position <= len(names) <= 20:
        return False
    unique = {name: index + 1 for index, name in enumerate(names)
              if name and names.count(name) == 1}

    def positions(text: str, *, semantic_revision: bool = True) -> tuple[bool, int | None]:
        if unique:
            pattern = '|'.join(re.escape(name) for name in sorted(unique, key=len, reverse=True))
            text = re.sub(pattern, lambda match: f'第{unique[match.group()]}款', text)
        # This validates a declared target, not intent. A local quotation must
        # not turn an explicitly denied target into an affirmative selection.
        product = r'第\s*[一二三四五六七八九十百千万零0-9]+\s*(?:个|件|款)?'
        if re.search(
            r'(?:不是|并非|不指|不包括)\s*(?:(?:要|需要|想|打算)?'
            r'(?:更换|替换|换|另选|重选)\s*)?' + product + '|'
            + product + r'\s*(?:不是|并非)(?:要|需要|应该|打算)?'
            r'(?:更换|替换|换|另选|重选|目标)', text,
        ):
            return False, None
        return replacement_reference(text, len(names), semantic_revision=semantic_revision)

    expected = True, target.position - 1
    if positions(target.quote) != expected:
        return False
    # A clipped quote such as 第2款 cannot erase 不要替换 in the containing
    # clause. A source-round clause cannot supply the target of another clause.
    clauses = [match.group() for match in re.finditer(r'[^，。；;,.!?？\n]+', message)]
    quoted = [clause for clause in clauses if target.quote in clause]
    if not quoted or any(positions(clause) != expected for clause in quoted):
        return False
    # The model already declared replace_one. Validate its target against any
    # explicit replacement references in the complete current message, so a
    # motive quote cannot override a different requested position. This does
    # not infer the action or promote an ordinal-only motive into a target.
    for clause in clauses:
        if not positions(clause, semantic_revision=False)[0]:
            continue
        referenced, position = positions(clause)
        if referenced and position != target.position - 1:
            return False
    return True


class DialogueMetadata(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    decision_version: int = Field(default=1, strict=True, ge=1, le=2,
        description='Internal wire protocol. Production shopping V2 requires 2 on the first '
        'decision. Omission later retains that protocol; '
        'protocol 1 is explicit legacy replay only.')
    intent: TurnIntent | None = Field(
        default=None,
        description="The action requested NOW in the complete current user message. "
        "recommend selects new products; revise_recommendation changes an existing selection "
        "or its requirements. explain_recommendation explains the saved choices without a "
        "catalog read, including returning to that list after comparison or product details. "
        "Past changes and list sizes used to identify that saved list are references, not new "
        "replacement or resize requests. product_detail and compare read the currently requested "
        "objects; quote checks current prices. Do not inherit an action from history or from "
        "a product name. A separate request for current facts still needs current evidence.",
    )
    updates: dict[str, JsonValue] = Field(
        default_factory=dict, max_length=20,
        description="Only named semantic fields from this tool schema; omit unchanged fields. "
        "requested_count is the whole recommendation-list size for this turn, "
        "not a product filter.",
    )
    evidence: dict[str, DialogueEvidence] = Field(
        default_factory=dict, max_length=20,
        description="Exact local current-user quotes. Keep this object even when empty. "
        "Explicit evidence_source can supply missing fields, never replace an invalid quote.",
    )
    evidence_source: Literal["current_user_message"] | None = Field(
        default=None,
        description="Explicitly bind missing field evidence to the complete immutable current "
        "user message. Supplied local quotes must still match exactly; never use history or tools.",
    )
    count_mode: Literal["default", "unlimited"] | None = Field(
        default=None,
        description="Omission/null retains the verified recommendation quantity policy. "
        "default restores three recommendations; unlimited removes a fixed list size. "
        "Requires current evidence.count_mode or evidence_source. For a specific number "
        "use updates.requested_count instead; do not combine both declarations.",
    )
    remove_items: dict[str, DialogueRemovalItems] = Field(default_factory=dict, max_length=4)
    removal_evidence: dict[str, DialogueEvidence] = Field(default_factory=dict, max_length=4)
    answer_scope: Literal["recommendations", "constraints"] | None = Field(
        default=None,
        description="Default recommendations on a new turn; null resets to recommendations. "
        "Omission retains an earlier scope in the same turn. recommendations covers products, "
        "including why previous choices were recommended. constraints is only for a user request "
        "to review recorded or missing requirements, without requesting product selection. "
        "It returns a final unknown answer with recommend/revise_recommendation intent and no "
        "tool request. Missing personal habits must not turn an initial recommendation into "
        "a requirements review; never combine constraints with explain_recommendation.",
    )
    explanation_source_run_id: UUID | None = Field(default=None, description=(
        'Only for explain_recommendation: select the exact owned source_run_id from '
        'RECOMMENDATION_HISTORY_DATA or PREVIOUS_RECOMMENDATION_DATA. Null explains the '
        'latest saved recommendation. Match the requested historical conditions and ordered '
        'list; product overlap alone does not identify a source. Cite facts from that source. '
        'Historical conditions/count are evidence only and must not restore current policy. '
        'If the requested source is absent or ambiguous, ask for clarification.'))
    revision_reference: Literal["current_display", "saved_recommendation"] | None = Field(
        default=None,
        description="For revise_recommendation only: identify the list the CURRENT user asks "
        "to edit. current_display uses the most recently shown ordered candidates; omission "
        "does not authorize a different older list. saved_recommendation explicitly returns "
        "to PREVIOUS_RECOMMENDATION_DATA's verified saved list, even after a comparison or "
        "details changed the display. Use it only when the current user explicitly identifies "
        "that saved recommendation, with an exact evidence.revision_reference quote or "
        "evidence_source=current_user_message. Never infer this source from an ordinal alone. "
        "The server still verifies the saved source, complete list, conditions and positions.",
    )
    revision_mode: RevisionMode | None = Field(default=None, description=
        'For the CURRENT revise_recommendation decision: reselect selects the whole list under '
        'updated or retained requirements and may keep still-qualified old items; replace_one '
        'changes exactly one target and retains every other identity, position, condition and '
        'list size; replace_all replaces every old ID in the verified declared source list. '
        'Mentioning an old expensive item as a motive is not a replace_one target. '
        'A source round number is not a product position. Provide current evidence.revision_mode '
        'or evidence_source. The first revision requires a mode; other intents use null. '
        'Omitted/null later fields retain the checked mode only within this same turn.')
    revision_target: RevisionTarget | None = Field(default=None, description=
        'Required only for replace_one. The exact local quote and bounded one-based position '
        'must identify the same unique, affirmative target within revision_reference. '
        'reselect and replace_all require null. Omission/null retains a checked target later '
        'in the same turn; never inherit a target from history.')
    selection: Literal["select", "read"] | None = Field(default=None, description=
        'Current product commitment, independent of reading details. '
        '我选第二款，先查看详情 means select; 查看第二款详情 alone means read. '
        'A later read clause does not cancel an explicit current product choice. '
        'Use current_user_message source or an exact evidence.selection quote. '
        'This field never authorizes purchase or changes product identity.')
