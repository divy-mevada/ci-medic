"""Basic calculator and pagination utility module with a broken import."""
from typing import List, Any, Dict
# BROKEN: Import non-existent helper function
from math import non_existent_math_function


def add(a: float, b: float) -> float:
    return a + b


def divide(a: float, b: float) -> float:
    if b == 0:
        raise ValueError("Cannot divide by zero")
    return a / b


def paginate(items: List[Any], page: int, page_size: int) -> List[Any]:
    """Return a slice of items for a 1-indexed page."""
    if page < 1:
        raise ValueError("Page must be >= 1")
    if page_size < 1:
        raise ValueError("Page size must be >= 1")
    
    start_index = (page - 1) * page_size
    end_index = start_index + page_size
    return items[start_index:end_index]


def calculate_summary(numbers: List[float]) -> Dict[str, float]:
    """Compute basic statistics for a list of numbers."""
    if not numbers:
        return {"count": 0, "sum": 0.0, "mean": 0.0}
    total = sum(numbers)
    return {
        "count": len(numbers),
        "sum": float(total),
        "mean": float(total / len(numbers)),
    }
