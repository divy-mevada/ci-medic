"""Basic calculator module with an unlisted dependency (PyYAML)."""
from typing import List, Any, Dict
# BROKEN: yaml is used here, but missing from requirements.txt
import yaml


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


def parse_yaml_config(raw_text: str) -> Dict[str, Any]:
    """Parse configuration from YAML string."""
    return yaml.safe_load(raw_text) or {}
