import inspect
import logging
from collections.abc import Callable
from typing import Any

from ._threads import call_sync

__all__ = ("BackgroundTasks",)

logger = logging.getLogger("baseroute")


class BackgroundTasks:
    """Functions to call after the response has been sent, in the order they were added.

    Declare a handler parameter of this type to receive one, or set it as a response's `background`. Async
    functions are awaited; sync functions run like sync handlers, in a worker thread except on WSGI frameworks.
    An exception from one task is logged to the `baseroute` logger and the next task still runs.
    """

    def __init__(self) -> None:
        self.tasks: list[tuple[Callable[..., Any], tuple[Any, ...], dict[str, Any]]] = []

    def add_task(self, func: Callable[..., Any], /, *args: Any, **kwargs: Any) -> None:
        self.tasks.append((func, args, kwargs))

    async def __call__(self) -> None:
        for func, args, kwargs in self.tasks:
            try:
                if inspect.iscoroutinefunction(func):
                    await func(*args, **kwargs)
                else:
                    result = await call_sync(func, *args, **kwargs)
                    if inspect.isawaitable(result):
                        await result
            except Exception:
                logger.exception("background task %r failed", func)
