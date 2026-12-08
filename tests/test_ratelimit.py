from diane.api.ratelimit import RateLimiter


def test_limit_per_window() -> None:
    lim = RateLimiter(60)
    assert all(lim.hit(1, 100.0 + i * 0.1) is None for i in range(60))
    wait = lim.hit(1, 106.0)
    assert wait is not None and 0 < wait <= 60
    assert lim.hit(1, 160.0) is None  # первый запрос окна ушёл


def test_keys_independent() -> None:
    lim = RateLimiter(1)
    assert lim.hit(1, 0.0) is None
    assert lim.hit(1, 1.0) is not None
    assert lim.hit(2, 1.0) is None


def test_rejected_hit_not_counted() -> None:
    lim = RateLimiter(1)
    assert lim.hit(1, 0.0) is None
    for t in range(1, 30):
        assert lim.hit(1, float(t)) is not None
    assert lim.hit(1, 60.0) is None
