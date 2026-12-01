import asyncio
import json
from contextlib import aclosing

import anyio


async def sse(source):
    """One producer; pings never cancel a pending upstream read. Disconnect cancels and joins it."""
    queue = asyncio.Queue(maxsize=1)

    async def produce():
        try:
            async with aclosing(source):
                async for event, data in source:
                    await queue.put((event, data))
        finally:
            # Avoid a blocking put during cancellation with an already full queue.
            if not asyncio.current_task().cancelling():
                await queue.put(None)

    task = asyncio.create_task(produce())
    try:
        while True:
            try:
                item = await asyncio.wait_for(queue.get(), 15)
            except TimeoutError:
                if task.done():
                    await task
                    return
                yield ": ping\n\n"
                continue
            if item is None:
                await task
                return
            event, data = item
            yield f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
    finally:
        task.cancel()
        with anyio.CancelScope(shield=True):
            await asyncio.gather(task, return_exceptions=True)
