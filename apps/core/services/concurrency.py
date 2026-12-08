"""Bounded concurrency for the Orthanc calls a single request makes for many studies or series."""

import asyncio
from collections.abc import Awaitable, Callable, Iterable

# Orthanc calls in flight at once for one request: much faster than one after the other on a large album, without
# flooding Orthanc.
ORTHANC_CONCURRENCY = 8


async def gather_bounded[T, R](fetch: Callable[[T], Awaitable[R]], items: Iterable[T], limit: int = ORTHANC_CONCURRENCY) -> list[R]:
    """``fetch`` of each of ``items``, in their order, at most ``limit`` at once. The first error is raised."""
    semaphore = asyncio.Semaphore(limit)

    async def bounded(item: T) -> R:
        async with semaphore:
            return await fetch(item)

    return await asyncio.gather(*(bounded(item) for item in items))
