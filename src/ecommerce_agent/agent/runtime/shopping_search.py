"""Recognize when a current authorized query has enough complete recommendation evidence."""
import re
from collections.abc import Mapping
from typing import Literal
from uuid import UUID

from pydantic import JsonValue, ValidationError

from ecommerce_agent.agent.models.dialogue import RevisionPlan, replacement_reference
from ecommerce_agent.agent.runtime.shopping_answers import (
    _positive_support,
    _saved_subjects,
    previous_outcome,
)
from ecommerce_agent.commerce.shopping import ProductFilter, ProductSpecifications
from ecommerce_agent.presentation.dialogue_answers import _eligible
from ecommerce_agent.presentation.models import Presentation
from ecommerce_agent.tools.contracts import ToolCallRequest, ToolExecutionResult, ToolSuccess


def replacement_recall_count(
    previous: Presentation | None, message: str, *, semantic_revision: bool = False,
    revision: RevisionPlan | None = None,
) -> int | None:
    """Bind a local recall scope to complete saved identities, never to model arguments."""
    if revision is not None:
        return (len(revision.original_ids) if revision.source_valid
                and revision.mode == 'replace_one' and revision.target_index is not None else None)
    saved = previous_outcome(previous)
    if (previous is None or previous.truncated or saved is None or saved.outcome != 'verified'
            or saved.recommendation_source_run_id is None
            or not 1 <= len(saved.recommendations) <= 20
            or len(_saved_subjects(saved, previous)) != len(saved.recommendations)):
        return None
    replacing, index = replacement_reference(
        message, len(saved.recommendations), semantic_revision=semantic_revision,
    )
    for action in re.finditer(r'换掉|替换|换|另选|重选|重新选', message):
        prefix = re.split(r'[\uFF0C\u3002\uFF1B,.!?\uFF1F]', message[:action.start()])[-1]
        if re.search(
            r'(?:别|不要|不用|不必|无需|不需要|不想|不会|不能|不打算|不)'
            r'(?:(?:再|重新|继续|贸然|随便|擅自|直接|轻易|又|先|马上|立刻|急着|去|地)\s*)*$',
            prefix,
        ):
            return None
    # A coordinated list is not the single target required by this fast path,
    # even if a legacy resolver only recognizes its first ordinal.
    ordinal = r'第\s*[一二三四五六七八九十两0-9]+\s*[款件个项]'
    if re.search(r'(?:换掉|替换|换|另选|重选)\s*' + ordinal
                 + r'\s*(?:和|与|及|、)\s*' + ordinal, message):
        return None
    return len(saved.recommendations) if replacing and index is not None else None


def _matches_discovery(item: Mapping[str, object], query: ProductFilter) -> bool:
    terms = tuple(value.strip().casefold() for value in (query.query, *query.query_terms)
                  if value.strip())
    if not terms or any(term in value.casefold() for term in terms for key in (
        'name', 'description', 'sku', 'category',
    ) if isinstance(value := item.get(key), str)):
        return True
    try:
        specifications = ProductSpecifications.model_validate(item.get('specifications'))
    except (TypeError, ValidationError):
        return False
    return (query.preferred_use_case is not None
            and query.preferred_use_case in specifications.use_cases)


def recommendation_query_complete(
    request: ToolCallRequest,
    result: ToolExecutionResult,
    *,
    constraints: Mapping[str, JsonValue],
    preference_fields: tuple[str, ...],
    requested_count: int | None,
    count_mode: Literal["default", "specified", "unlimited"] | None = None,
    previous: Presentation | None = None,
    user_message: str = '',
    semantic_revision: bool = False,
    revision: RevisionPlan | None = None,
) -> bool:
    """A completion hint, never authority to choose a product or weaken a condition."""
    count = (1 if count_mode == "unlimited" else 3) if requested_count is None else requested_count
    if (
        type(count) is not int or not 1 <= count <= 20
        or (revision is not None and not revision.source_valid)
        or request.name != 'search_products_filtered'
        or not isinstance(result, ToolSuccess)
        or result.tool_name != request.name or result.tool_call_id != request.tool_call_id
        or not isinstance(result.output, Mapping) or result.output.get('has_more') is not False
        or ('truncated' in result.output and result.output['truncated'] is not False)
    ):
        return False
    expected = {key: value for key, value in constraints.items()
                if key in ProductFilter.model_fields}
    if 'use_case' in preference_fields:
        expected['preferred_use_case'] = expected.pop('use_case', None)
    expected['limit'] = 20
    narrowed_local = False
    try:
        actual_query = ProductFilter.model_validate(request.arguments)
        verified_query = ProductFilter.model_validate(expected)
        if actual_query != verified_query:
            # Optional discovery may narrow a local query without changing its
            # hard conditions. It is sufficient only when that actual result
            # still contains all retained identities and a distinct alternative.
            transient = {key: getattr(verified_query, key) for key in ('query', 'query_terms')
                         if key not in constraints}
            if (replacement_recall_count(
                previous, user_message, semantic_revision=semantic_revision,
                revision=revision,
            ) is None
                    or actual_query.model_copy(update=transient) != verified_query):
                return False
            narrowed_local = True
    except (ValidationError, TypeError, ValueError):
        return False
    items = result.output.get('items')
    requirements = constraints.get('required_features', ())
    if not isinstance(items, (tuple, list)) or not 1 <= len(items) <= 20:
        return False
    if not isinstance(requirements, (tuple, list)) or any(
        not isinstance(v, str) for v in requirements
    ):
        return False
    seen: set[UUID] = set()
    eligible: set[UUID] = set()
    for item in items:
        if not isinstance(item, Mapping):
            return False
        if narrowed_local and not _matches_discovery(item, actual_query):
            return False
        identity = item.get('product_id')
        if not isinstance(identity, str):
            return False
        try:
            identity_ = UUID(identity)
        except ValueError:
            return False
        if identity_ in seen:
            return False
        seen.add(identity_)
        if not all(isinstance(item.get(key), str) and str(item[key]).strip()
                   for key in ('name', 'sku')):
            return False
        price, available, currency = (
            item.get('price_minor'), item.get('available'), item.get('currency')
        )
        if (type(price) is not int or not 0 <= price <= 2**53 - 1
                or type(available) is not int or not 0 <= available <= 2**53 - 1
                or not isinstance(currency, str) or not re.fullmatch(r'[A-Z]{3}', currency)):
            return False
        public = str(item.get('name', '')) + ' ' + str(item.get('description', ''))
        if _eligible(item, constraints, preference_fields) and all(
            isinstance(feature, str) and _positive_support(feature, public)
            for feature in requirements
        ):
            eligible.add(identity_)
    saved = previous_outcome(previous)
    old = tuple(item.product_id for item in saved.recommendations) if saved is not None else ()
    if revision is not None and revision.mode == 'replace_all':
        eligible.difference_update(revision.original_ids)
    replacing, index = revision.replacement if revision is not None else replacement_reference(
        user_message, len(old), semantic_revision=semantic_revision,
    )
    if replacing:
        if (saved is None or not _saved_subjects(saved, previous) or index is None
                or (requested_count is not None and requested_count != len(old))):
            return False
        return ({id_ for position, id_ in enumerate(old) if position != index} <= eligible
                and bool(eligible - set(old)))
    return len(eligible) >= count
