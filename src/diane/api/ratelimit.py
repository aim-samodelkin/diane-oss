"""Лимит запросов на токен: скользящее окно в памяти процесса `api` (он один)."""

from collections import defaultdict, deque


class RateLimiter:
    def __init__(self, per_window: int, window: float = 60.0) -> None:
        self._max = per_window
        self._window = window
        self._hits: defaultdict[int, deque[float]] = defaultdict(deque)

    def hit(self, key: int, now: float) -> float | None:
        """None — запрос можно; иначе через сколько секунд освободится окно.
        Отклонённый запрос в окно не входит."""
        q = self._hits[key]
        while q and q[0] <= now - self._window:
            q.popleft()
        if len(q) >= self._max:
            return q[0] + self._window - now
        q.append(now)
        return None
