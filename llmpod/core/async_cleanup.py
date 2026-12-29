"""Cancellation-safe teardown for async resources."""

import asyncio
from collections.abc import Coroutine
from typing import Any, TypeVar

import anyio


T = TypeVar("T")


async def finish_cleanup(cleanup: Coroutine[Any, Any, T]) -> T:
    """Finish one cleanup before propagating cancellation, even on repeated disconnects."""
    task = asyncio.create_task(cleanup)
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        # AnyIO may cancel on every checkpoint. Native Task.cancel() can also
        # arrive again while we wait, independently of the AnyIO scope.
        with anyio.CancelScope(shield=True):
            while not task.done():
                try:
                    await asyncio.shield(task)
                except asyncio.CancelledError:
                    continue
            task.result()
        raise
