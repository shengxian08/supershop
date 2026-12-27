"""Scoped image tasks survive HTTP requests; claimed calls never automatically retry."""

import asyncio
import hashlib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from uuid import UUID

from ecommerce_agent.commerce.assets import _scope
from ecommerce_agent.media.assets import AssetError, BlobStore
from ecommerce_agent.media.contracts import (
    ImageEditRequest,
    ImageGenerateRequest,
    ImageProvider,
    ImageResult,
    RasterImage,
)
from ecommerce_agent.media.errors import ImageProviderError
from ecommerce_agent.media.jobs import (
    ImageJobClaim,
    ImageJobInput,
    ImageJobRepository,
    ImageJobView,
    ImageResultVerifier,
)
from ecommerce_agent.observability.background import managed_workers
from ecommerce_agent.observability.telemetry import BackgroundWorker, Telemetry
from ecommerce_agent.security.actor import ActorContext


class ImageJobService:
    def __init__(
        self,
        repository: ImageJobRepository,
        blobs: BlobStore,
        provider: ImageProvider,
        verifier: ImageResultVerifier,
        *,
        model: str,
    ) -> None:
        self._repository, self._blobs, self._provider = repository, blobs, provider
        self._verifier, self._model = verifier, model

    async def submit(
        self, *, actor: ActorContext, client_request_id: UUID, trace_id: UUID, input: ImageJobInput
    ) -> ImageJobView:
        return await self._repository.submit(
            _scope(actor), client_request_id, trace_id, input, self._model
        )

    async def get(self, *, actor: ActorContext, job_id: UUID) -> ImageJobView:
        return await self._repository.get(_scope(actor), job_id)

    async def list(self, *, actor: ActorContext) -> tuple[ImageJobView, ...]:
        return await self._repository.list(_scope(actor))

    async def cancel(self, *, actor: ActorContext, job_id: UUID) -> ImageJobView:
        return await self._repository.cancel(_scope(actor), job_id)

    async def _execute(self, claim: ImageJobClaim) -> None:
        result: ImageResult | None = None
        try:
            async with asyncio.timeout(210):
                options = claim.job.input.model_dump(exclude={"operation", "input_asset_ids"})
                if claim.job.input.operation == "generate":
                    result = await self._provider.generate(
                        ImageGenerateRequest.model_validate(options)
                    )
                else:
                    images = tuple(
                        [
                            RasterImage(
                                data=await self._blobs.get(
                                    ticket.blob, ticket.asset.byte_size, ticket.asset.sha256
                                ),
                                media_type=ticket.asset.media_type,
                            )
                            for ticket in claim.input_assets
                        ]
                    )
                    result = await self._provider.edit(ImageEditRequest(**options, images=images))
                result = ImageResult.model_validate(result.model_dump())
                await self._verifier.verify(result, claim.job.input)
                if not await self._repository.running(claim):
                    await self._repository.fail(
                        claim, "cancelled", result.provider_request_id, result.usage
                    )
                    return
                await self._blobs.put(
                    claim.output, result.image.data, hashlib.sha256(result.image.data).hexdigest()
                )
                await self._repository.finish(claim, result)
        except asyncio.CancelledError:
            with suppress(AssetError):
                await self._repository.fail(
                    claim,
                    "interrupted",
                    result.provider_request_id if result else None,
                    result.usage if result else None,
                )
            raise
        except ImageProviderError as error:
            await self._repository.fail(claim, error.category.value, error.provider_request_id)
        except TimeoutError:
            await self._repository.fail(
                claim,
                "timeout",
                result.provider_request_id if result else None,
                result.usage if result else None,
            )
        except AssetError as error:
            await self._repository.fail(
                claim,
                "permission_revoked" if error.code == "ASSET_FORBIDDEN" else "storage_unavailable",
                result.provider_request_id if result else None,
                result.usage if result else None,
            )
        except Exception:
            await self._repository.fail(
                claim,
                "invalid_response",
                result.provider_request_id if result else None,
                result.usage if result else None,
            )

    async def process_one(self) -> bool:
        claim = await self._repository.claim(self._model)
        if claim is None:
            return False
        task = asyncio.create_task(self._execute(claim))
        try:
            while True:
                done, _ = await asyncio.wait({task}, timeout=0.5)
                if done:
                    await task
                    return True
                if not await self._repository.running(claim):
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                    return True
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    @asynccontextmanager
    async def workers(self, telemetry: Telemetry | None = None) -> AsyncIterator[None]:
        async def cycle() -> bool:
            await self._repository.expire()
            return await self.process_one()

        async with managed_workers(
            BackgroundWorker.IMAGE, cycle, telemetry=telemetry, interval=1,
            burst=20, concurrency=2,
        ):
            yield
