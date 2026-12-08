"""Worker helper also available on packaged Python 3.8."""
import asyncio
import functools

async def to_thread(func, *args, **kwargs):
    return await asyncio.get_running_loop().run_in_executor(None, functools.partial(func, *args, **kwargs))
