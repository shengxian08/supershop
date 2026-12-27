import json
from uuid import UUID

from ecommerce_agent.agent.models.contracts import (
    ConversationMessage,
    ModelAnswer,
    ModelToolCall,
    UserMessage,
    validate_completed_history,
)
from ecommerce_agent.agent.models.dialogue import (
    RevisionPlan,
    bound_revision_target,
    bounded_product_position,
    replacement_reference,
)
from ecommerce_agent.agent.models.interaction import UiContext, WorkflowPlan
from ecommerce_agent.agent.models.preferences import ReasoningEffort, ResponseMode
from ecommerce_agent.agent.models.references import EMPTY_REFERENCES, SessionReferences
from ecommerce_agent.agent.models.tasks import TaskMode
from ecommerce_agent.agent.models.usage import RunUsage
from ecommerce_agent.agent.runtime.budget import RunBudget
from ecommerce_agent.agent.runtime.dialogue import DialogueDecision
from ecommerce_agent.agent.runtime.errors import (
    DuplicateToolCallError,
    DuplicateToolCallIdError,
    DuplicateToolObservationError,
    PendingToolCallError,
    TerminalStateError,
    ToolObservationNameMismatchError,
    UnknownToolCallObservationError,
)
from ecommerce_agent.agent.runtime.interaction import InteractionDecision
from ecommerce_agent.agent.runtime.shopping_answers import _saved_subjects, previous_outcome
from ecommerce_agent.presentation.models import Presentation
from ecommerce_agent.tools.contracts import ToolExecutionResult, ToolFailure, ToolSuccess

type AgentTranscriptEntry = ModelToolCall | ToolExecutionResult


class AgentRunState:
    __slots__ = (
        "_final_answer",
        "_history",
        "_inherited_observations",
        "_model_steps",
        "_observed_ids",
        "_pending_by_id",
        "_run_id",
        "_seen_tool_call_ids",
        "_seen_tool_fingerprints",
        "_tool_calls",
        "_transcript",
        "_user_message",
        "budget",
        "checked_display_revision_source_run_id",
        "checked_explanation_source_run_id",
        "collaboration",
        "current_step",
        "dialogue",
        "explanation_source_invalid",
        "interaction",
        "previous_recommendation",
        "reasoning_effort",
        "recommendation_history",
        "references",
        "response_mode",
        "shopping_v2",
        "specialist",
        "task_mode",
        "ui_context",
        "unresolved_explanation_source",
        "workflow",
        "workflow_goal",
    )

    def __init__(
        self,
        *,
        run_id: UUID,
        user_message: str,
        history: tuple[ConversationMessage, ...] = (),
        references: SessionReferences = EMPTY_REFERENCES,
        response_mode: ResponseMode | None = None,
        reasoning_effort: ReasoningEffort | None = None,
        task_mode: TaskMode | None = None,
        budget: RunBudget | None = None,
        specialist: str | None = None,
        ui_context: UiContext | None = None,
        workflow: WorkflowPlan | None = None,
        workflow_goal: str | None = None,
        previous_recommendation: Presentation | None = None,
        recommendation_history: tuple[Presentation, ...] = (),
        shopping_v2: bool = False,
    ) -> None:
        self.previous_recommendation = previous_recommendation
        self.explanation_source_invalid = False
        self.unresolved_explanation_source = False
        self.checked_display_revision_source_run_id: UUID | None = None
        self.checked_explanation_source_run_id: UUID | None = None
        self.recommendation_history = bounded_recommendation_history(
            recommendation_history, previous_recommendation,
        )
        self.shopping_v2 = shopping_v2
        self.references = references
        self.response_mode = response_mode
        self.reasoning_effort = reasoning_effort
        self.task_mode = task_mode
        self.ui_context = ui_context
        self.workflow = workflow
        self.workflow_goal = workflow_goal
        self.interaction: InteractionDecision | None = None
        self.dialogue: DialogueDecision | None = None
        self._run_id = run_id
        self._user_message = UserMessage(content=user_message).content
        self._history = validate_completed_history(history)
        self.budget = budget or RunBudget()
        self.current_step = 0
        self.specialist = specialist
        self.collaboration: tuple[str, ...] = ()
        self._model_steps = 0
        self._tool_calls = 0
        self._transcript: list[AgentTranscriptEntry] = []
        self._inherited_observations: list[ToolExecutionResult] = []
        self._final_answer: ModelAnswer | None = None
        self._seen_tool_call_ids: set[str] = set()
        self._seen_tool_fingerprints: set[str] = set()
        self._pending_by_id: dict[str, str] = {}
        self._observed_ids: set[str] = set()

    @property
    def run_id(self) -> UUID:
        return self._run_id

    def recommendation_history_context(self) -> str:
        """Expose bounded historical evidence as data for the context builder."""
        return history_context(self.recommendation_history)

    def revision_recommendation(self) -> Presentation | None:
        """Bind the displayed list's evidence separately from latest and current policy."""
        if self.dialogue is None or self.dialogue.revision_reference != 'current_display':
            return self.previous_recommendation
        source = (self.references.displayed_recommendation_source_run_id
                  or self.references.recommendation_source_run_id)
        selected = resolve_explanation_source(
            self.recommendation_history, self.previous_recommendation, source,
        )
        return selected if self._current_revision_source_matches(selected) else None

    def explanation_recommendation(self) -> Presentation | None:
        """Select evidence without changing the latest recommendation or current policy."""
        if self.explanation_source_invalid:
            return None
        if self.dialogue is None or self.dialogue.intent != 'explain_recommendation':
            return self.revision_recommendation()
        if (self.unresolved_explanation_source
                and self.dialogue.explanation_source_run_id is None):
            return None
        selected = resolve_explanation_source(
            self.recommendation_history, self.previous_recommendation,
            self.dialogue.explanation_source_run_id,
        )
        if selected is not None and self.dialogue.explanation_source_run_id is not None:
            self.unresolved_explanation_source = False
            self.checked_explanation_source_run_id = self.dialogue.explanation_source_run_id
        return selected

    def validate_explanation_source(self) -> None:
        if (self.checked_explanation_source_run_id is not None and self.dialogue is not None
                and (self.dialogue.intent != 'explain_recommendation'
                     or self.dialogue.explanation_source_run_id
                     != self.checked_explanation_source_run_id)):
            raise ValueError('explanation_source_run_id cannot change a checked source '
                             'during repair')

    @property
    def user_message(self) -> str:
        return self._user_message

    @property
    def history(self) -> tuple[ConversationMessage, ...]:
        return self._history

    @property
    def model_steps(self) -> int:
        return self.budget.model_steps

    @property
    def local_steps(self) -> int:
        return self._model_steps

    @property
    def usage(self) -> RunUsage:
        return self.budget.usage

    @usage.setter
    def usage(self, value: RunUsage) -> None:
        self.budget.usage = value

    @property
    def tool_calls(self) -> int:
        return self.budget.tool_calls

    @property
    def transcript(self) -> tuple[AgentTranscriptEntry, ...]:
        return tuple(self._transcript)

    @property
    def inherited_observations(self) -> tuple[ToolExecutionResult, ...]:
        return tuple(self._inherited_observations)

    @property
    def observations(self) -> tuple[ToolExecutionResult, ...]:
        return (
            *self._inherited_observations,
            *(entry for entry in self._transcript if isinstance(entry, (ToolSuccess, ToolFailure))),
        )

    @property
    def final_answer(self) -> ModelAnswer | None:
        return self._final_answer

    def _current_revision_source_matches(
        self, selected: Presentation | None = None,
    ) -> bool:
        from ecommerce_agent.agent.runtime.shopping_answers import previous_outcome

        snapshot = selected if selected is not None else self.previous_recommendation
        expected_source = ((self.references.displayed_recommendation_source_run_id
                            or self.references.recommendation_source_run_id)
                           if selected is not None
                           else self.references.recommendation_source_run_id)
        saved = previous_outcome(snapshot)
        return (
            snapshot is not None and not snapshot.truncated
            and saved is not None and saved.outcome == 'verified'
            and saved.recommendation_source_run_id is not None
            and saved.recommendation_source_run_id == expected_source
            and not self.references.candidates_truncated
            and 1 <= len(saved.recommendations) <= 20
            and self.references.candidate_product_ids
            == tuple(item.product_id for item in saved.recommendations)
        )

    def semantic_revision_needs_source(self) -> bool:
        """Keep a rejected new semantic reference distinct from an unrestricted new list."""
        from ecommerce_agent.agent.runtime.shopping_answers import previous_outcome

        decision = self.dialogue
        plan = self.revision_plan()
        if plan is not None:
            return not plan.source_valid
        saved = previous_outcome(self.previous_recommendation)
        different_display = bool(self.references.candidate_product_ids) and (
            saved is None or self.references.candidate_product_ids
            != tuple(item.product_id for item in saved.recommendations)
        )
        return (
            self.shopping_v2 and decision is not None and decision.semantic_authority
            and decision.semantic_confirmed and decision.intent == 'revise_recommendation'
            and decision.answer_scope != 'constraints'
            and not decision.explicit_constraint_change
            and (self.interaction is None or (
                not self.interaction.compound and not self.interaction.mutations
            ))
            and bounded_product_position(self.user_message, 20)[0]
            # Every V2 local-edit path must honor its declared or current list.
            # A recognized action cannot authorize falling back to another list.
            # An unspecified legacy reference with the same complete order keeps
            # its existing validation even if it predates saved-source pointers.
            and (decision.revision_reference is not None
                 or self.references.candidates_truncated or different_display
                 or not replacement_reference(self.user_message, 20)[0])
        )

    def semantic_local_revision(self) -> bool:
        """Bind a checked revision to the complete list actually shown to this user."""
        from ecommerce_agent.agent.runtime.shopping_answers import _saved_subjects, previous_outcome

        decision = self.dialogue
        plan = self.revision_plan()
        if plan is not None:
            return plan.source_valid and plan.mode == 'replace_one'
        saved = previous_outcome(self.previous_recommendation)
        saved_reference = (decision is not None
                           and decision.revision_reference == 'saved_recommendation')
        if (
            not self.shopping_v2 or decision is None or not decision.semantic_authority
            or not decision.semantic_confirmed or decision.intent != 'revise_recommendation'
            or decision.answer_scope == 'constraints' or decision.explicit_constraint_change
            or (self.interaction is not None and (
                self.interaction.compound or self.interaction.mutations
                or (self.interaction.semantic_read_authority
                    and not self.interaction.read_intent_confirmed)
            ))
            or self.previous_recommendation is None or self.previous_recommendation.truncated
            or saved is None or saved.outcome != 'verified'
            or saved.recommendation_source_run_id is None
            or saved.recommendation_source_run_id != self.references.recommendation_source_run_id
            or (not saved_reference and not self._current_revision_source_matches())
            or not 1 <= len(saved.recommendations) <= 20
            or len(_saved_subjects(saved, self.previous_recommendation))
            != len(saved.recommendations)
            or decision.requested_count not in (None, len(saved.recommendations))
            or (decision.count_change_declared
                and decision.effective_requested_count != len(saved.recommendations))
            or {key: list(value) if isinstance(value, tuple) else value
                for key, value in decision.constraints.items()} != saved.constraints
            or set(decision.preference_fields) != set(saved.preference_fields)
        ):
            return False
        return replacement_reference(
            self.user_message, len(saved.recommendations), semantic_revision=True,
        )[0]

    def revision_plan(self) -> RevisionPlan | None:
        """Bind protocol 2 to the declared source, never to ordinals in the whole message."""
        from ecommerce_agent.agent.runtime.shopping_answers import _saved_subjects, previous_outcome

        decision = self.dialogue
        if (not self.shopping_v2 or decision is None or not decision.semantic_authority
                or decision.decision_version != 2 or not decision.semantic_confirmed
                or decision.intent != 'revise_recommendation' or decision.revision_mode is None):
            return None
        mode = decision.revision_mode
        if mode == 'reselect' and decision.revision_reference is None:
            return RevisionPlan(mode)
        selected = self.revision_recommendation()
        saved = previous_outcome(selected)
        historical_display = (decision.revision_reference == 'current_display'
            and self.references.displayed_recommendation_source_run_id is not None)
        expected_source = (self.references.displayed_recommendation_source_run_id
                           if historical_display else self.references.recommendation_source_run_id)
        retained_constraints = (self.references.selected_constraints or {}) if historical_display \
            else saved.constraints if saved is not None else {}
        retained_preferences = self.references.preference_fields if historical_display \
            else saved.preference_fields if saved is not None else ()
        original = tuple(item.product_id for item in saved.recommendations) if saved else ()
        subjects = _saved_subjects(saved, selected) if saved else []
        valid = (
            selected is not None and not selected.truncated
            and saved is not None and saved.outcome == 'verified'
            and saved.recommendation_source_run_id is not None
            and saved.recommendation_source_run_id == expected_source
            and 1 <= len(original) <= 20 and len(subjects) == len(original)
            and (decision.revision_reference == 'saved_recommendation'
                 or (decision.revision_reference == 'current_display'
                     and self._current_revision_source_matches(selected)))
            and (self.interaction is None or (
                not self.interaction.compound and not self.interaction.mutations
                and (not self.interaction.semantic_read_authority
                     or self.interaction.read_intent_confirmed)
            ))
        )
        index = None
        if mode == 'replace_one':
            target = decision.revision_target
            names = tuple(str(subject['name']) for subject in subjects)
            valid = bool(valid and target is not None
                and bound_revision_target(self.user_message, target, names)
                and not decision.explicit_constraint_change
                and decision.requested_count in (None, len(original))
                and (not decision.count_change_declared
                     or decision.effective_requested_count == len(original))
                and saved is not None and {
                    key: list(value) if isinstance(value, tuple) else value
                    for key, value in decision.constraints.items()
                } == {key: list(value) if isinstance(value, tuple) else value
                      for key, value in retained_constraints.items()}
                and set(decision.preference_fields) == set(retained_preferences))
            if valid and target is not None:
                index = target.position - 1
        return RevisionPlan(mode, original, index, valid)

    def validate_revision_source(self) -> None:
        """Keep source/target validation in the same transaction as semantic metadata."""
        plan = self.revision_plan()
        if plan is not None and not plan.source_valid:
            raise ValueError('revision source or target cannot bind the complete verified list; '
                             'do not substitute an older list or change retained conditions')
        selected = self.revision_recommendation()
        saved = previous_outcome(selected)
        source = saved.recommendation_source_run_id if saved is not None else None
        if (self.checked_display_revision_source_run_id is not None
                and (plan is None or source != self.checked_display_revision_source_run_id)):
            raise ValueError('revision source cannot change the checked displayed source')
        if (plan is not None and plan.source_valid and self.dialogue is not None
                and self.dialogue.revision_reference == 'current_display'
                and self.references.displayed_recommendation_source_run_id is not None):
            self.checked_display_revision_source_run_id = source

    @property
    def shopping_comparison_complete(self) -> bool:
        """Only a successful simple read in this run advances to answer synthesis."""
        return (
            self.shopping_v2 and self.dialogue is not None
            and self.dialogue.semantic_confirmed and self.dialogue.intent == "compare"
            and (self.interaction is None or not self.interaction.compound)
            and (self.interaction is None or not self.interaction.semantic_read_authority
                 or self.interaction.read_intent_confirmed)
            and any(isinstance(entry, ToolSuccess) and entry.tool_name == "compare_products"
                    for entry in self._transcript)
        )

    @property
    def is_terminal(self) -> bool:
        return self._final_answer is not None

    def _ensure_open(self) -> None:
        if self.is_terminal:
            raise TerminalStateError("Agent Run is already terminal")

    def start_model_step(self) -> None:
        self._ensure_open()
        self._model_steps += 1
        self.budget.model_steps += 1
        self.current_step = self.budget.model_steps

    def ensure_tool_call_is_new(
        self,
        call: ModelToolCall,
        fingerprint: str,
        *,
        read_only: bool = False,
    ) -> None:
        self._ensure_open()
        call_id = call.request.tool_call_id
        if call_id in self._seen_tool_call_ids:
            raise DuplicateToolCallIdError("Tool Call ID was already used")
        if not read_only and fingerprint in self._seen_tool_fingerprints:
            raise DuplicateToolCallError("Equivalent Tool Call was already used")

    def record_tool_call(
        self, call: ModelToolCall, fingerprint: str, *, read_only: bool = False
    ) -> None:
        self.ensure_tool_call_is_new(call, fingerprint, read_only=read_only)
        request = call.request
        self._seen_tool_call_ids.add(request.tool_call_id)
        if not read_only:
            self._seen_tool_fingerprints.add(fingerprint)
        self._pending_by_id[request.tool_call_id] = request.name
        self._transcript.append(call)
        self._tool_calls += 1
        self.budget.tool_calls += 1

    def inherit_observations(self, child: "AgentRunState") -> None:
        prefix = (child.specialist or "child").lower() + ":"
        for entry in child.observations:
            identity = prefix + entry.tool_call_id
            self._seen_tool_call_ids.add(identity)
            self._inherited_observations.append(entry.model_copy(update={"tool_call_id": identity}))

    def record_tool_result(self, result: ToolExecutionResult) -> None:
        self._ensure_open()
        call_id = result.tool_call_id
        if call_id in self._observed_ids:
            raise DuplicateToolObservationError("Tool Call already has an Observation")
        expected_name = self._pending_by_id.get(call_id)
        if expected_name is None:
            raise UnknownToolCallObservationError("Observation has no pending Tool Call")
        if expected_name != result.tool_name:
            raise ToolObservationNameMismatchError("Observation Tool name does not match")
        del self._pending_by_id[call_id]
        self._observed_ids.add(call_id)
        self._transcript.append(result)

    def record_answer(self, answer: ModelAnswer) -> None:
        self._ensure_open()
        if self._pending_by_id:
            raise PendingToolCallError("Cannot finish with a pending Tool Call")
        self._final_answer = answer


MAX_HISTORY_BYTES = 16384
MAX_HISTORY_SOURCES = 8


def complete_recommendation(snapshot: Presentation) -> bool:
    saved = previous_outcome(snapshot)
    return bool(
        saved is not None and saved.task_mode == 'shopping'
        and saved.intent in {'recommend', 'revise_recommendation'}
        and saved.answer_scope != 'constraints' and saved.outcome == 'verified'
        and saved.recommendation_source_run_id is not None and not snapshot.truncated
        and 1 <= len(saved.recommendations) <= 20
        and len(_saved_subjects(saved, snapshot)) == len(saved.recommendations)
        and len({(f.tool_call_id, f.path) for f in saved.facts}) == len(saved.facts)
    )


def _descriptor(snapshot: Presentation) -> dict[str, object]:
    saved = previous_outcome(snapshot)
    assert saved is not None
    operation = saved.verified_operation()
    return {
        'source_run_id': str(saved.recommendation_source_run_id),
        'constraints_at_that_time': saved.constraints,
        'count_mode_at_that_time': saved.recommendation_count_mode,
        'requested_count_at_that_time': saved.requested_recommendation_count,
        'choices': [item.model_dump(mode='json') for item in saved.recommendations],
        'facts': [fact.model_dump(mode='json') for fact in saved.facts],
        'published_subjects_at_that_time': _saved_subjects(saved, snapshot),
        'verified_operation': operation.model_dump(mode='json') if operation is not None else None,
    }


def history_context(history: tuple[Presentation, ...]) -> str:
    return json.dumps([_descriptor(p) for p in history], ensure_ascii=False,
                     separators=(',', ':')).replace('<', '\\u003c').replace('>', '\\u003e')


def bounded_recommendation_history(
    history: tuple[Presentation, ...], latest: Presentation | None = None,
) -> tuple[Presentation, ...]:
    """Only complete descriptors which fit the model's budget can be selected.

    Callers supply newest first. Ambiguous duplicate source bytes are rejected;
    identical repeated copies are harmless. The latest source has its own projection.
    """
    latest_data = previous_outcome(latest)
    latest_id = latest_data.recommendation_source_run_id if latest_data else None
    by_source: dict[UUID, Presentation] = {}
    conflicting: set[UUID] = set()
    for snapshot in history[:20]:
        saved = previous_outcome(snapshot)
        if saved is None or saved.recommendation_source_run_id is None:
            continue
        source = saved.recommendation_source_run_id
        if source == latest_id:
            continue
        if source in by_source and by_source[source] != snapshot:
            conflicting.add(source)
        by_source.setdefault(source, snapshot)
    maximum = MAX_HISTORY_SOURCES - int(latest_id is not None)
    selected: tuple[Presentation, ...] = ()
    for source, snapshot in by_source.items():
        if source in conflicting or not complete_recommendation(snapshot):
            continue
        proposed = (*selected, snapshot)
        if len(history_context(proposed).encode('utf-8')) <= MAX_HISTORY_BYTES:
            selected = proposed
        if len(selected) == maximum:
            break
    return selected


def resolve_explanation_source(
    history: tuple[Presentation, ...], latest: Presentation | None, source_run_id: UUID | None,
) -> Presentation | None:
    if source_run_id is None:
        return latest
    candidates = (*history, *((latest,) if latest is not None else ()))
    matches = []
    for snapshot in candidates:
        saved = previous_outcome(snapshot)
        if (saved is not None and saved.recommendation_source_run_id == source_run_id
                and complete_recommendation(snapshot)):
            matches.append(snapshot)
    return matches[0] if len(matches) == 1 else None
