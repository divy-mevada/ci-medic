import pytest
from src.calculator import add, divide, paginate, calculate_summary


def test_add():
    assert add(2, 3) == 5
    assert add(-1, 1) == 0


def test_divide():
    assert divide(10, 2) == 5.0
    with pytest.raises(ValueError, match="Cannot divide by zero"):
        divide(10, 0)


def test_paginate():
    items = list(range(1, 11))
    page_1 = paginate(items, page=1, page_size=4)
    assert page_1 == [1, 2, 3, 4]

    page_2 = paginate(items, page=2, page_size=4)
    assert page_2 == [5, 6, 7, 8]

    page_3 = paginate(items, page=3, page_size=4)
    assert page_3 == [9, 10]


def test_calculate_summary():
    stats = calculate_summary([1.0, 2.0, 3.0, 4.0])
    assert stats["count"] == 4
    assert stats["sum"] == 10.0
    assert stats["mean"] == 2.5
