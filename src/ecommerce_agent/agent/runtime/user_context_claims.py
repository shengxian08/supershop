"""Keep attributed personal context tied to user statements, not assistant suggestions."""
# ruff: noqa: RUF001
import re

_FACTS = tuple((key, re.compile(pattern)) for key, pattern in (
    ('home', r'在家(?:里|中)?(?!具|电|庭)|居家|家里|家中'),
    ('dorm', r'宿舍|寝室'), ('office', r'办公室|公司|工位'),
    ('school', r'学校|校园|教室'), ('student', r'学生|在读'),
    ('frequent', r'经常|平常|平时|常常|(?<![日正异])常(?=在|会|用|要|做|需)'),
    ('daily', r'每天|每日|天天'), ('long', r'长期|长时间'),
    ('commute', r'通勤'), ('travel', r'旅行|旅游'), ('business_travel', r'出差'),
    ('noisy', r'嘈杂|吵闹|很吵|噪声大|噪音大'), ('quiet', r'安静|清静'),
))
_LOCATIONS = frozenset({'home', 'dorm', 'office', 'school'})
_NEGATIVE = re.compile(
    r'(?:不|不会|不是|并非|没有|从不|不再)(?:是|在|还|再|主要|经常|平时)?\s*$|'
    r'(?:不要|别|不能|不应)(?:假定|假设|认为|当作|断言|说|觉得)(?:我|我们|本人)?\s*$|'
    r'(?:(?:没(?:有)?|未)|什么时候|何时|哪里|哪句|哪次)'
    r'(?:说过|说|提过|提到|表示|确认)(?:我|我们|本人)?\s*$'
)
_OTHER_SOURCE = re.compile(
    r'同事|朋友|家人|别人|孩子|他|她|假设|比如|例如|请说|写成|你说|您说|如果|假如|若|'
    r'(?:给|送给|替|帮)|(?:希望|想要|想|需要|打算)\s*$'
    r'|(?:你|您|助手)(?:刚才|之前|上次|曾经)?(?:说|提到|认为|认定|判断|知道)'
)
_CONDITIONAL = re.compile(r'(?:如果|若|假如|例如|比如)[^，,。；;你您]{0,8}$')
_POSTCONDITION = re.compile(
    r'的话(?=[，,。；;！？!?]|$|有|可|要|会|能|想|怎|需|应|再)|的情况下|的情形下'
)
_DENIED_ATTRIBUTION = re.compile(
    r'(?:不代表|不意味|不能说|不能断言|不能假定|不能假设|不是说|并非|不按|不根据|不依据|不了解|不掌握)'
    r'[^你您]{0,10}$|^(?:(?:我|我们|目前|现在|还|尚|仍|也|暂时)\s*)*不清楚\s*$'
)
_QUESTION_CRITERION = re.compile(
    r'(?:先|再|可以|可|建议)?(?:按|根据|判断|想清楚|想想|确认)\s*[“「"\x27]?\s*$'
)


def _proposed_question(prefix: str, attributed: str) -> bool:
    """An open question used as a criterion is not a reported personal fact."""
    return bool(_QUESTION_CRITERION.search(prefix)
                and re.search(r'哪(?:件|种|个|一)|什么|是否|多少|多久', attributed)
                and not re.search(r'记得|知道|说过|提过|确认过|\d', prefix + attributed))
_ACTIVITIES = tuple((key, re.compile(pattern)) for key, pattern in (
    ('office', r'办公|工作|打字|书写'), ('reading', r'阅读|读书|看书'),
    ('audio', r'听歌|听音乐|听音频|听音|听会议'), ('gaming', r'游戏|电竞'),
    ('study', r'学习|上课|自习'), ('sport', r'运动|跑步|健身'),
    ('commute', r'通勤'), ('travel', r'旅行|旅游|出差'),
))
_NEED_ATTRIBUTION = re.compile(r'需求|需要|偏好|习惯|场景|希望|想要')
_ACTIVITY_OTHER_SOURCE = re.compile(
    r'同事|朋友|家人|别人|孩子|他|她|假设|比如|例如|举例|请说|写成|如果|假如|若|'
    r'(?:你|您|助手)(?:刚才|之前|上次|曾经)?(?:说|提到|认为|认定|判断|知道)'
)
_ACTIVITY_NEGATIVE = re.compile(
    r'(?:不再|不会|不是|并非|没有|从不|不|无需|不用|取消|撤销|去掉)'
    r'(?:有|需要|想要|想|打算|希望)?\s*$'
)
_UNSTATED_ACTIVITY = re.compile(
    r'(?:没(?:有)?|未|什么时候|何时|哪里|哪句|哪次)'
    r'(?:说过|说|提过|提到|表示|确认)|'
    r'(?:不要|别|不能|不应)(?:假定|假设|认为|以为|当作|断言|说|觉得)'
)


def _clauses(text: str) -> list[str]:
    text = re.sub(r'但是|不过|而是|但', '，', text)
    return re.findall(r'[^，,。；;！？!?\n]+(?:[，,。；;！？!?\n]|$)', text)


def _activity_keys(text: str, *, positive_only: bool = False) -> set[str]:
    return {key for key, pattern in _ACTIVITIES for match in pattern.finditer(text)
            if not positive_only or not _NEGATIVE.search(text[:match.start()])}


def _known_context(user_texts: tuple[str, ...]) -> dict[str, str]:
    known: dict[str, str] = {}
    for source in user_texts:
        for clause in _clauses(source):
            if (re.search(r'改在|改到|搬到|换到|转到|目前在', clause)
                    and any(key in _LOCATIONS and pattern.search(clause)
                            for key, pattern in _FACTS)):
                for key in _LOCATIONS:
                    known.pop(key, None)
                    known.pop('!' + key, None)
            for key, pattern in _FACTS:
                for match in pattern.finditer(clause):
                    prefix = clause[:match.start()]
                    if _POSTCONDITION.search(clause[match.end():]):
                        continue
                    if _NEGATIVE.search(prefix):
                        known.pop(key, None)
                        known['!' + key] = clause
                    elif re.search(
                        r'只是(?:举例|例子|假设)|不是事实|别当真|不是真的', clause[match.end():],
                    ):
                        known.pop(key, None)
                        known.pop('!' + key, None)
                    elif (not _OTHER_SOURCE.search(prefix)
                          and not re.search(r'的(?:同事|朋友|家人|孩子)', clause[match.end():])):
                        known[key] = clause
                        known.pop('!' + key, None)
    return known


def _known_activity_context(user_texts: tuple[str, ...]) -> dict[str, str]:
    """A desired activity is user evidence; a proposed or third-party one is not."""
    known: dict[str, str] = {}
    for source in user_texts:
        for clause in _clauses(source):
            for key, pattern in _ACTIVITIES:
                for match in pattern.finditer(clause):
                    prefix, suffix = clause[:match.start()], clause[match.end():]
                    if (_POSTCONDITION.search(suffix)
                            or re.search(r'不(?:会)?在|不是在|不想在|不需要在', prefix)):
                        continue
                    unstated = _UNSTATED_ACTIVITY.search(prefix)
                    if unstated and not _ACTIVITY_OTHER_SOURCE.search(prefix[:unstated.start()]):
                        known.pop(key, None)
                        known.pop('!' + key, None)
                        continue
                    if _ACTIVITY_OTHER_SOURCE.search(prefix):
                        continue
                    if re.search(r'只是(?:举例|例子|假设)|不是事实|别当真|不是真的', suffix):
                        known.pop(key, None)
                        known.pop('!' + key, None)
                        continue
                    denied = bool(_ACTIVITY_NEGATIVE.search(prefix) or _NEGATIVE.search(prefix))
                    known[('!' if denied else '') + key] = clause
                    known.pop(('' if denied else '!') + key, None)
    return known


def has_user_preference_evidence(user_texts: tuple[str, ...]) -> bool:
    """Recognize concrete self-reported preferences/habits, not filters or other speakers."""
    statement = re.compile(
        r'(?:我|我们|本人)(?:'
        r'的(?:具体|日常|平常|使用|生活)?(?:喜好|偏好|习惯|习性)(?:是|为|包括)|'
        r'(?:(?:这次|现在|也|更|很|比较|特别|一直|通常|平时|明确)){0,3}'
        r'(?:不|并不)?(?:喜欢|偏爱|偏好|习惯)|'
        r'(?P<routine>平时|平常|通常|经常|每天|每日|常常|长期)'
        r')(?P<detail>.+)'
    )
    for source in user_texts:
        # Resolve a quotation's explicit local withdrawal before splitting its clauses.
        # Keep all other text, including real statements before or after that quotation.
        source = re.sub(
            r'(?:“[^”]*”|‘[^’]*’|「[^」]*」|『[^』]*』|"[^"]*"|\x27[^\x27]*\x27)'
            r'(?=[\s，,。；;]*(?:(?:但是|不过|但)[\s，,]*)?'
            r'(?:那|这)(?:句话|个说法|个例子)?'
            r'(?:只是(?:举例|例子|假设)|不是事实|不是真的|别当真))',
            ' ', source,
        )
        for clause in _clauses(source):
            if clause.endswith(('?', '？')):
                continue
            for match in statement.finditer(clause):
                prefix = clause[:match.start()]
                detail = match.group('detail').strip('，,。；;！？!?\n “”「」"\x27')
                if (not detail or _ACTIVITY_OTHER_SOURCE.search(prefix)
                        or _UNSTATED_ACTIVITY.search(prefix) or _POSTCONDITION.search(detail)
                        or re.search(r'只是(?:举例|例子|假设)|不是事实|别当真|不是真的', detail)
                        or re.match(r'未知|不清楚|不知道|尚未|还没|还不|没有明确', detail)):
                    continue
                if (match.group('routine') is not None and not _activity_keys(detail)
                        and not re.search(r'使用|收纳|整理|携带', detail)):
                    continue
                return True
    return False


def unsupported_user_context(text: str, user_texts: tuple[str, ...]) -> bool:
    """Check bounded personal facts and attributed needs, not general entailment."""
    known = _known_context(user_texts)
    activities = _known_activity_context(user_texts)
    for clause in _clauses(text):
        if clause.endswith(('?', '？')):
            continue
        pronouns = list(re.finditer(r'你|您', clause))
        for index, pronoun in enumerate(pronouns):
            prefix = clause[:pronoun.start()]
            if _CONDITIONAL.search(prefix) or _DENIED_ATTRIBUTION.search(prefix):
                continue
            end = pronouns[index + 1].start() if index + 1 < len(pronouns) else len(clause)
            attributed = clause[pronoun.end():end]
            if _proposed_question(prefix, attributed):
                continue
            if (attributed.startswith((
                '是否', '是不是', '如果', '若', '假如', '要是', '倘若', '假设',
            ))
                    or _POSTCONDITION.search(attributed)):
                continue
            if _NEED_ATTRIBUTION.search(attributed):
                for key, pattern in _ACTIVITIES:
                    for activity in pattern.finditer(attributed):
                        denied = bool(_ACTIVITY_NEGATIVE.search(attributed[:activity.start()])
                                      or _NEGATIVE.search(attributed[:activity.start()]))
                        if ('!' if denied else '') + key not in activities:
                            return True
            for key, pattern in _FACTS:
                for fact in pattern.finditer(attributed):
                    denied = _NEGATIVE.search(attributed[:fact.start()]) is not None
                    source = known.get(('!' if denied else '') + key)
                    uses = _activity_keys(attributed)
                    if (source is None or (uses and _activity_keys(source)
                                           and not uses.intersection(
                                               _activity_keys(source, positive_only=True)))):
                        return True
    return False
