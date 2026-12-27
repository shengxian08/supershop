"""Independent controlled positive/negative oracles for actual displayed objects."""
import copy
from typing import Any

import pytest

from tests.unit.test_shopping_dialogue_evaluation import module, observation


def display(action: str, *, carry_decoy: bool = False) -> tuple[dict[str, Any], dict[str, Any]]:
    current = observation(('a', 'b', 'c'))
    task = current['result']['presentation']['blocks'][0]
    task['data']['intent'] = action
    task['data']['constraints'] = {'max_price_minor': 200}
    task['data']['recommendations'] = task['data']['recommendations'][:1] if carry_decoy else []
    if action == 'product_detail':
        block = {'kind': 'product_detail', 'data': copy.deepcopy(current['products']['c'])}
        expected = {'intent': action, 'constraints': {'max_price_minor': 200},
                    'selection_position': 3, 'reference_turn': 1}
    else:
        block = {'kind': 'product_comparison', 'data': {
            'items': [copy.deepcopy(current['products'][p]) for p in ('a', 'c')]}}
        expected = {'intent': action, 'constraints': {'max_price_minor': 200},
                    'compare_positions': [1, 3], 'reference_turn': 1}
    current['result']['presentation']['blocks'] = [task, block]
    return current, expected


@pytest.mark.parametrize('action', ['product_detail', 'compare'])
def test_actual_displayed_product_satisfies_hard_condition_without_recommendation_array(
    action: str,
) -> None:
    row, expected = display(action)
    grade = module().grade_turn(expected, row, [observation(('a', 'b', 'c'))])
    assert grade['assertions']['hard_constraints']
    assert grade['assertions']['selected_identity' if action == 'product_detail'
                               else 'comparison_identity']


@pytest.mark.parametrize('action', ['product_detail', 'compare'])
@pytest.mark.parametrize('change', ['over_budget', 'missing_block', 'unknown_id', 'eligible_decoy'])
def test_missing_or_ineligible_displayed_objects_cannot_borrow_a_recommendation_array(
    action: str, change: str,
) -> None:
    row, expected = display(action, carry_decoy=change == 'eligible_decoy')
    if change in {'over_budget', 'eligible_decoy'}:
        row['products']['c']['price_minor'] = 201
    elif change == 'missing_block':
        row['result']['presentation']['blocks'].pop()
    else:
        row['products'].pop('c')
    grade = module().grade_turn(expected, row, [observation(('a', 'b', 'c'))])
    assert not grade['assertions']['hard_constraints']


@pytest.mark.parametrize('reference_kind', ['comparison', 'recommendation', None, 'bad'])
def test_explicit_display_source_is_not_replaced_by_another_list(
    reference_kind: str | None,
) -> None:
    source, _expected = display('compare', carry_decoy=True)
    original_task = observation(('a', 'b', 'c'))['result']['presentation']['blocks'][0]['data']
    source['result']['presentation']['blocks'][0]['data']['recommendations'] = original_task[
        'recommendations']
    current, expected = display('product_detail')
    expected.update(reference_kind=reference_kind, selection_position=2)
    if reference_kind == 'recommendation':
        current['result']['presentation']['blocks'][1]['data'] = current['products']['b']
        source = observation(('a', 'b', 'c'))
    grade = module().grade_turn(expected, current, [source])
    assert grade['assertions']['selected_identity'] is (reference_kind in {
        'comparison', 'recommendation'})


def test_default_reference_kind_keeps_original_recommendation_semantics() -> None:
    current, expected = display('product_detail')
    grade = module().grade_turn(expected, current, [observation(('a', 'b', 'c'))])
    assert grade['assertions']['selected_identity']


@pytest.mark.parametrize('action', ['product_detail', 'compare'])
def test_actual_objects_must_also_respect_exclusions_with_an_eligible_decoy(action: str) -> None:
    row, expected = display(action, carry_decoy=True)
    expected['exclude_terms'] = ['Product c']
    grade = module().grade_turn(expected, row, [observation(('a', 'b', 'c'))])
    assert not grade['assertions']['exclusion:Product c']


def test_explicit_recommendation_source_cannot_be_only_a_hidden_array() -> None:
    source, _ = display('compare', carry_decoy=True)
    original_task = observation(('a', 'b', 'c'))['result']['presentation']['blocks'][0]['data']
    source['result']['presentation']['blocks'][0]['data']['recommendations'] = original_task[
        'recommendations']
    current, expected = display('product_detail')
    expected.update(reference_kind='recommendation', selection_position=2)
    current['result']['presentation']['blocks'][1]['data'] = current['products']['b']
    grade = module().grade_turn(expected, current, [source])
    assert not grade['assertions']['selected_identity']
