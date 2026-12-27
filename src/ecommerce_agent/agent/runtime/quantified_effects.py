"""Require same-product descriptive evidence for quantified changes, not category inference."""
# ruff: noqa: RUF001
import re
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal

from ecommerce_agent.agent.runtime.subject_spans import inside_product_name

_EFFECT = re.compile(
    r'(?P<direction>减少|降低|节省|节约|省下|少|增加|增添|多)'
    r'(?:使用|用|掉|了)?\s*(?P<count>[+-]?\d+(?:\.\d+)?|[零一二三四五六七八九十百千两]+)'
    r'\s*(?P<unit>根|条|个|件|次|步|台|张|支|%|％)'
    r'(?P<object>[\u4e00-\u9fffA-Za-z]{1,24})'
)
_INCREASE = frozenset({'增加', '增添', '多'})
_UNCERTAIN = re.compile(r'(?:不能保证|无法保证|无法确认|不能确认|尚未证实|未证明|'
                        r'不确定|是否|能否|假设|可能|也许|或许)[^，。；,;]{0,12}$')
_WISH = re.compile(r'(?:你|您)?(?:希望|想要|需要|要求|打算|想)[^，。；,;]{0,8}$')
_PRODUCT_ASSERTION = re.compile(r'这款|该款|这件|该件|商品|产品|它|可选|可考虑|推荐|选择|可管|满足')
_NEGATIVE_TOKEN = r'不是|并非|不能够|不(?:会|能|可)?|无法'
_NEGATIVE = re.compile(r'(?:(?:' + _NEGATIVE_TOKEN + r')\s*)+$')


def _count(raw: str) -> Decimal:
    if raw[0].isdigit() or raw[0] in '+-':
        return Decimal(raw)
    digits = dict(zip('零一二三四五六七八九两', (0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 2), strict=True))
    units = {'十': 10, '百': 100, '千': 1000}
    if not any(char in units for char in raw):
        return Decimal(''.join(str(digits[char]) for char in raw))
    total, digit = 0, 0
    for char in raw:
        if char in units:
            total += (digit or 1) * units[char]
            digit = 0
        else:
            digit = digits[char]
    return Decimal(total + digit)


@dataclass(frozen=True)
class _EffectClaim:
    start: int
    end: int
    key: tuple[bool, bool | None, Decimal, str, str]


def _claims(text: str, names: tuple[str, ...] = ()) -> tuple[_EffectClaim, ...]:
    claims = []
    for match in _EFFECT.finditer(text):
        if inside_product_name(text, match.start(), match.end(), names):
            continue
        prefix = re.split(r'[，。；,;！？!?\n]', text[:match.start()])[-1]
        if _UNCERTAIN.search(prefix):
            continue
        if _WISH.search(prefix) and not _PRODUCT_ASSERTION.search(text):
            continue
        denied = _NEGATIVE.search(prefix)
        ambiguous = denied is not None and len(re.findall(_NEGATIVE_TOKEN, denied.group())) > 1
        start = match.start() - len(denied.group()) if denied else match.start()
        claims.append(_EffectClaim(start, match.end(), (
            match.group('direction') in _INCREASE, None if ambiguous else denied is not None,
            _count(match.group('count')), match.group('unit').replace('％', '%'),
            match.group('object'),
        )))
    return tuple(claims)


def unsupported_effects(text: str, subject: Mapping[str, object]) -> tuple[_EffectClaim, ...]:
    """Names identify a product; only its own description can attest a quantity effect."""
    known = {claim.key for claim in _claims(str(subject.get('description', '')))
             if claim.key[1] is not None}
    names = tuple(str(subject[key]) for key in ('name', '_source_name') if subject.get(key))
    return tuple(claim for claim in _claims(text, names) if claim.key not in known)


def omit_unsupported_effects(text: str, subject: Mapping[str, object]) -> str:
    """Remove only rejected effects; the caller must revalidate every remaining claim."""
    for claim in reversed(unsupported_effects(text, subject)):
        start, end = claim.start, claim.end
        if start and text[start - 1] == '、':
            start -= 1
        elif end < len(text) and text[end] == '、':
            end += 1
        text = text[:start] + text[end:]
    return text
