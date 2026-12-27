"""Check connection suitability against the same product's public connection evidence."""

# ruff: noqa: RUF001
import re
from collections.abc import Mapping

from ecommerce_agent.agent.runtime.subject_spans import inside_product_name, product_alias_indices

_BREAK = r"[，。；,;！？!?\n]|但是|不过|但|而且|并且|且"
_UNCERTAIN = r"未知|不详|尚未|未提供|未说明|未标注|无法确认|不能确认|无法判断|不能判断"
_CABLE_FREE = (
    r"(?:无需|无须|不用|不必)(?:接|插|连接)(?:线缆|电线|连接线|线)|免接线|"
    r"(?:不想|不希望|不愿)(?:被|受)?(?:线缆|电线|连接线)(?:的)?(?:限制|束缚|牵绊)|"
    r"(?:不受|不会被|摆脱|免受)(?:线缆|电线|连接线)(?:的)?(?:限制|束缚|牵绊)|"
    r"免线缆(?:使用|听音|连接)?"
)
_CONNECTION = re.compile(
    r"(?P<cable>" + _CABLE_FREE + r")|(?P<bluetooth>蓝牙|Bluetooth)|"
    r"(?P<wireless>无线(?!充电))|(?P<wired>有线)", re.I,
)
_NEGATIVE = r"(?:不是|并非|不支持|不具备|没有|不带|无)(?:使用|采用)?\s*$"
_PREDICATE_SUFFIX = (
    r"(?:的)?(?:音频|听音|播放|输入|传输)?"
    r"(?:连接(?:方式|类型|功能|能力|支持情况|规格|参数|资料|信息)?|"
    r"功能|能力|支持情况|版本|规格|参数|资料|信息)?"
)


def _negative(prefix: str, suffix: str = '') -> bool:
    negative = False
    while match := re.search(_NEGATIVE, prefix):
        negative = not negative
        prefix = prefix[:match.start()]
    return negative or bool(re.match(_PREDICATE_SUFFIX + r'(?:不支持|不具备)', suffix))


def affirmative_choice(text: str, names: tuple[str, ...]) -> bool:
    """V60's local choice/epistemic scope, shared by dimensional and connection needs."""
    targets = r"这款|该款|此款|这件|它|" + "|".join(re.escape(name) for name in names if name)
    choices = re.finditer(
        r"(?:可(?:以)?(?:先|优先)?(?:考虑|看)|推荐|选择|选用|可选)\s*(?:" + targets + r")|"
        r"(?:" + targets + r")(?:就|很|比较|也|更)?(?:可(?:以)?(?:先|优先)?(?:考虑|看)|"
        r"(?:可以)?(?:适合|合适|符合|满足))", text,
    )
    return any(
        not re.search(
            r"(?:不确定|不清楚|(?:不能|无法)(?:确定|确认|判断)|"
            r"是否|不建议|不要|不能|不|别)\s*$", text[:choice.start()],
        )
        and not re.match(
            r"(?:与否|的(?:适用性|说法|判断|结论))?(?:目前|还|仍)?(?:"
            + _UNCERTAIN + r"|尚不清楚|不清楚|不确定)", text[choice.end():],
        )
        for choice in choices
    )


def _uncertain(text: str, start: int, end: int) -> bool:
    before, after = text[:start], text[end:]
    qualified = re.search(
        r"(?:是否|是不是|能否)(?:是|为|属于|支持|具备)?\s*$|"
        r"(?:不确定|不清楚|不知道)(?:是否|能否|支持|具备)?\s*$|"
        r"(?:不能|无法|没有(?:足够)?(?:依据|证据))(?:据此)?(?:说|认为|断定|确认|判断|称)"
        r"(?:它|这款|该款|这|是|为|属于|支持|具备){0,8}\s*$|"
        r"(?:需|需要|应|应该|建议)(?:先|再)?(?:核对|确认|核实)(?:是否|支持)?\s*$|"
        r"(?:尚未|未|没有)(?:提供|标注|说明)(?:是否|支持)?\s*$", before,
    )
    if qualified and not re.search(r"(?:并非|不是|没有|不)\s*$", before[:qualified.start()]):
        return True
    return bool(re.match(
        _PREDICATE_SUFFIX
        + r"(?:(?:是否|能否)(?:支持|使用|连接)?)?"
        r"(?:目前|还|仍)?(?:" + _UNCERTAIN + r"|尚不清楚|不清楚|不确定)|"
        r"的(?:说法|描述|判断)(?:没有依据|不成立|尚未证实)", after,
    ))


def _same_product_predicate(prefix: str, subject: Mapping[str, object]) -> bool:
    """An explicit local subject overrides the description's default product owner."""
    name = str(subject.get('name', ''))
    own = r'本款|这款|该款|此款|本商品|这件|该商品'
    if name:
        own += '|' + re.escape(name)
    roles = list(re.finditer(
        r'(?P<own>' + own + r')|(?P<other>另(?:外)?一[款件个]|'
        r'其[他它](?:款|件|商品|产品)|别款|别的(?:商品|产品))', prefix,
    ))
    return not roles or roles[-1].lastgroup == 'own'


def _same_operation(subject: Mapping[str, object], suffix: str) -> bool:
    name = str(subject.get('name', ''))
    suffix = re.sub(r'^\s*(?:版本)?\s*\d+(?:\.\d+)?\s*', '', suffix)
    # A connection adjective modifying an accessory belongs to that object.
    noun = re.match(r'(?:头戴|入耳|贴耳)?(耳机|音箱|键盘|鼠标|遥控器)', suffix)
    if noun and noun.group(1) not in name:
        return False
    operation = ('audio' if re.search(r'耳机|音箱', name) else
                 'input' if re.search(r'键盘|鼠标', name) else None)
    if operation == 'audio' and re.match(r'输入', suffix):
        return False
    return not (operation == 'input' and re.match(r'音频|听音|播放', suffix))


def connection_state(subject: Mapping[str, object], feature: str = 'cable') -> int:
    """Battery/use-case/wearing-style fields do not establish a connection mode."""
    positive = negative = False
    for field in ('name', 'description'):
        public = str(subject.get(field, ''))
        cursor = 0
        for clause in re.split(_BREAK, public):
            clause_start = public.find(clause, cursor)
            cursor = clause_start + len(clause)
            for match in _CONNECTION.finditer(clause):
                subject_prefix = re.split(
                    r'[。；;！？!?\n]', public[:clause_start + match.start()],
                )[-1]
                if field == 'description' and not _same_product_predicate(subject_prefix, subject):
                    continue
                if _uncertain(clause, match.start(), match.end()):
                    continue
                mode = match.lastgroup
                if not _same_operation(subject, clause[match.end():]):
                    continue
                if mode == 'wireless' and not re.match(
                    r"音频|听音|播放|输入|连接|传输|耳机|键盘|鼠标|音箱", clause[match.end():],
                ):
                    continue
                if mode == 'bluetooth' and re.match(r'充电|供电', clause[match.end():]):
                    continue
                denied = _negative(clause[:match.start()], clause[match.end():])
                relevant = mode == feature or (
                    feature == 'cable' and mode in {'bluetooth', 'wireless'}
                ) or (
                    feature == 'wireless' and mode == 'bluetooth'
                )
                if relevant:
                    positive |= not denied
                    # Bluetooth proves a wireless mode; its denial does not rule
                    # out every other wireless mode. Exact-mode denial still holds.
                    negative |= denied and (mode != 'bluetooth' or feature == 'bluetooth')
            if feature in {'cable', 'wireless', 'bluetooth'} and re.search(
                r'仅(?:支持|能使用)有线|必须(?:接|插|连接)(?:线|线缆)', clause,
            ) and not re.search(_UNCERTAIN + r'|是否|并非|不是', clause):
                negative = True
    return 1 if positive and not negative else -1 if negative and not positive else 0


def _targets(
    text: str, subjects: list[dict[str, object]], default: list[dict[str, object]],
) -> list[dict[str, object]]:
    names = tuple(str(subject.get('name', '')) for subject in subjects)
    named = [subject for subject, name in zip(subjects, names, strict=True)
             if name and name in text]
    aliases = {re.sub(r'(?:\([^()]+\)|（[^（）]+）)$', '', name).rstrip() for name in names}
    # Resolve observed short names and suffix nouns, keeping ambiguous aliases plural.
    aliases = {name[index:] for name in aliases for index in range(len(name) - 1)}
    matches = [alias for alias in aliases if alias in text]
    if not named and matches:
        indices = product_alias_indices(max(matches, key=len), names)
        named = [subjects[index] for index in sorted(indices)]
    ordinal = re.search(r'第\s*([一二三四五六七八九十0-9]+)\s*(?:款|件|个)', text)
    if ordinal and not inside_product_name(text, ordinal.start(), ordinal.end(), names):
        from ecommerce_agent.agent.runtime.interaction import ordinal_index

        index = ordinal_index(ordinal.group(1))
        if index is None or index >= len(subjects):
            return []
        return [subjects[index]] if not named or subjects[index] in named else []
    return named or default


def unsupported_connection_use(text: str, subjects: list[dict[str, object]]) -> bool:
    names = tuple(str(subject.get('name', '')) for subject in subjects)
    for sentence in re.split(r'[。；;！？!?\n]', text):
        for match in _CONNECTION.finditer(sentence):
            if inside_product_name(sentence, match.start(), match.end(), names):
                continue
            clause_start = max((m.end() for m in re.finditer(_BREAK, sentence[:match.start()])),
                               default=0)
            clause = re.split(_BREAK, sentence[clause_start:], maxsplit=1)[0]
            start, end = match.start() - clause_start, match.end() - clause_start
            if _uncertain(clause, start, end):
                continue
            requirement = bool(re.search(r'如果|若|如需|需要|希望|不想|不愿', clause[:end]))
            tail = sentence[match.end():]
            if requirement and not affirmative_choice(tail, names):
                continue
            active = subjects
            for previous_clause in re.split(_BREAK, sentence[:clause_start]):
                active = _targets(previous_clause, subjects, active)
            targets = _targets(clause, subjects, active)
            if requirement:
                targets = _targets(tail, subjects, targets)
            negative = _negative(clause[:start], clause[end:])
            if not targets or any(connection_state(subject, match.lastgroup or 'cable')
                                  != (-1 if negative else 1) for subject in targets):
                return True
    return False
