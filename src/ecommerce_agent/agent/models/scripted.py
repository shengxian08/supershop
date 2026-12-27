from collections.abc import Iterable

from ecommerce_agent.agent.models.contracts import ModelRequest, ModelResponse
from ecommerce_agent.agent.models.errors import ScriptedModelExhaustedError


class ScriptedModelProvider:
    def __init__(self, responses: Iterable[ModelResponse]) -> None:
        self._responses = tuple(responses)
        self._next_index = 0
        self._requests: list[ModelRequest] = []

    @property
    def requests(self) -> tuple[ModelRequest, ...]:
        return tuple(self._requests)

    @property
    def remaining(self) -> int:
        return len(self._responses) - self._next_index

    async def generate(self, request: ModelRequest) -> ModelResponse:
        self._requests.append(request)
        if self._next_index >= len(self._responses):
            raise ScriptedModelExhaustedError()
        response = self._responses[self._next_index]
        self._next_index += 1
        return response
