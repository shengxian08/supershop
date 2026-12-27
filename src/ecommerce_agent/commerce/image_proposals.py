from uuid import UUID

from ecommerce_agent.commerce.assets import _scope
from ecommerce_agent.media.image_proposals import ImageProposal, ImageProposalRepository
from ecommerce_agent.media.jobs import ImageJobInput
from ecommerce_agent.security.actor import ActorContext


class ImageProposalService:
    def __init__(self, repository: ImageProposalRepository, *, model: str) -> None:
        self._repository, self._model = repository, model

    async def propose(
        self,
        *,
        actor: ActorContext,
        client_request_id: UUID,
        trace_id: UUID,
        input: ImageJobInput,
        source_run_id: UUID | None = None,
    ) -> ImageProposal:
        return await self._repository.propose(
            _scope(actor),
            client_request_id,
            trace_id,
            input,
            self._model,
            source_run_id=source_run_id,
        )

    async def get(self, *, actor: ActorContext, proposal_id: UUID) -> ImageProposal:
        return await self._repository.get(_scope(actor), proposal_id)

    async def list(self, *, actor: ActorContext) -> tuple[ImageProposal, ...]:
        return await self._repository.list(_scope(actor))

    async def confirm(
        self, *, actor: ActorContext, proposal_id: UUID, digest: str
    ) -> ImageProposal:
        return await self._repository.confirm(_scope(actor), proposal_id, digest, self._model)

    async def reject(self, *, actor: ActorContext, proposal_id: UUID) -> ImageProposal:
        return await self._repository.reject(_scope(actor), proposal_id)
