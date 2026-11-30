import asyncio
import random
from collections.abc import Awaitable, Callable
from typing import TypeVar

T = TypeVar("T")


async def with_retry(
    fn: Callable[[], Awaitable[T]],
    *,
    retries: int = 3,
    base_delay: float = 1.0,
    is_retryable: Callable[[Exception], bool] | None = None,
) -> T:
    """Exponential backoff with jitter, so a provider rate limit turns into a
    retry instead of failing the whole pipeline."""
    last_err: Exception | None = None
    for attempt in range(retries + 1):
        try:
            return await fn()
        except Exception as err:
            last_err = err
            retryable = is_retryable(err) if is_retryable else True
            if not retryable or attempt == retries:
                break
            await asyncio.sleep(base_delay * 2**attempt + random.random() * 0.25)
    assert last_err is not None
    raise last_err
