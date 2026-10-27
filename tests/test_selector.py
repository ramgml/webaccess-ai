"""Tests for candidate ordering (balanced round-robin without state)."""

from app.db.models import Provider
from app.routing.selector import order_candidates


def make(provider_id: int, quota: int | None, weight: int = 1) -> Provider:
    return Provider(
        id=provider_id,
        type=f"p{provider_id}",
        name=f"P{provider_id}",
        monthly_quota=quota,
        weight=weight,
        reset_day=1,
        categories=["general"],
        enabled=True,
    )


def test_least_used_paid_goes_first() -> None:
    a = make(1, 1000)
    b = make(2, 1000)
    unlimited = make(3, None)

    ordered = order_candidates([a, b, unlimited], {1: 10, 2: 5})

    assert ordered == [b, a, unlimited]


def test_unused_provider_gets_priority() -> None:
    a = make(1, 1000)
    b = make(2, 1000)

    assert order_candidates([a, b], {1: 5}) == [b, a]


def test_weight_prioritizes_heavier_provider() -> None:
    light = make(1, 1000, weight=1)
    heavy = make(2, 1000, weight=2)

    assert order_candidates([light, heavy], {1: 5, 2: 5}) == [heavy, light]


def test_unlimited_providers_always_last() -> None:
    paid_a = make(1, 1000)
    paid_b = make(2, 1000)
    searxng = make(3, None)

    assert order_candidates([searxng, paid_b, paid_a], {1: 900, 2: 950}) == [
        paid_a,
        paid_b,
        searxng,
    ]


def test_fully_used_paid_loses_to_fresher_paid() -> None:
    exhausted = make(1, 10)
    fresh = make(2, 1000)

    assert order_candidates([exhausted, fresh], {1: 10, 2: 900}) == [fresh, exhausted]
