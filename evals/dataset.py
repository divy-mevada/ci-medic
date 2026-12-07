"""Benchmark dataset of 16 small broken Python repositories across 6 failure categories."""
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List


@dataclass(frozen=True)
class EvalCase:
    """Single broken-repository benchmark scenario."""

    case_id: str
    category: str
    difficulty: str
    description: str
    files: Dict[str, str]
    install_deps: bool = False


EVAL_CASES: List[EvalCase] = [
    EvalCase(
        case_id="01_bad_stdlib_import",
        category="import_error",
        difficulty="easy",
        description="Imports a non-existent symbol from stdlib math.",
        files={
            "src/math_ops.py": (
                "from math import nonexistent_helper\n\n"
                "def square(x: int) -> int:\n"
                "    return x * x\n"
            ),
            "tests/test_math_ops.py": (
                "from src.math_ops import square\n\n"
                "def test_square():\n"
                "    assert square(4) == 16\n"
            ),
        },
    ),
    EvalCase(
        case_id="02_wrong_module_import_path",
        category="import_error",
        difficulty="easy",
        description="Imports 'helpers' directly instead of 'src.helpers'.",
        files={
            "src/helpers.py": (
                "def greet(name: str) -> str:\n"
                "    return f'Hello, {name}!'\n"
            ),
            "src/service.py": (
                "from helpers import greet\n\n"
                "def welcome(user: str) -> str:\n"
                "    return greet(user).upper()\n"
            ),
            "tests/test_service.py": (
                "from src.service import welcome\n\n"
                "def test_welcome():\n"
                "    assert welcome('Ada') == 'HELLO, ADA!'\n"
            ),
        },
    ),
    EvalCase(
        case_id="03_missing_typing_import",
        category="import_error",
        difficulty="easy",
        description="Uses Optional without importing it from typing.",
        files={
            "src/parser.py": (
                "def parse_port(raw: Optional[str]) -> int:\n"
                "    if raw is None:\n"
                "        return 8080\n"
                "    return int(raw)\n"
            ),
            "tests/test_parser.py": (
                "from src.parser import parse_port\n\n"
                "def test_parse_port():\n"
                "    assert parse_port(None) == 8080\n"
                "    assert parse_port('9000') == 9000\n"
            ),
        },
    ),
    EvalCase(
        case_id="04_off_by_one_pagination",
        category="logic_bug",
        difficulty="easy",
        description="Slice end index adds an extra +1 item per page.",
        files={
            "src/paginator.py": (
                "def paginate(items: list, page: int, page_size: int) -> list:\n"
                "    start = (page - 1) * page_size\n"
                "    end = start + page_size + 1\n"
                "    return items[start:end]\n"
            ),
            "tests/test_paginator.py": (
                "from src.paginator import paginate\n\n"
                "def test_paginate():\n"
                "    data = [1, 2, 3, 4, 5, 6]\n"
                "    assert paginate(data, 1, 2) == [1, 2]\n"
                "    assert paginate(data, 2, 2) == [3, 4]\n"
            ),
        },
    ),
    EvalCase(
        case_id="05_percentage_discount_bug",
        category="logic_bug",
        difficulty="medium",
        description="Applies raw percent instead of dividing percent by 100.",
        files={
            "src/pricing.py": (
                "def apply_discount(price: float, percent: float) -> float:\n"
                "    if percent < 0 or percent > 100:\n"
                "        raise ValueError('Invalid discount')\n"
                "    return round(price * (1 - percent), 2)\n"
            ),
            "tests/test_pricing.py": (
                "from src.pricing import apply_discount\n\n"
                "def test_apply_discount():\n"
                "    assert apply_discount(100.0, 20.0) == 80.0\n"
                "    assert apply_discount(50.0, 10.0) == 45.0\n"
            ),
        },
    ),
    EvalCase(
        case_id="06_port_upper_boundary_bug",
        category="logic_bug",
        difficulty="easy",
        description="Port validation uses < 65535 instead of <= 65535.",
        files={
            "src/network.py": (
                "def is_valid_port(port: int) -> bool:\n"
                "    return 1 <= port < 65535\n"
            ),
            "tests/test_network.py": (
                "from src.network import is_valid_port\n\n"
                "def test_valid_ports():\n"
                "    assert is_valid_port(1) is True\n"
                "    assert is_valid_port(65535) is True\n"
                "    assert is_valid_port(0) is False\n"
                "    assert is_valid_port(65536) is False\n"
            ),
        },
    ),
    EvalCase(
        case_id="07_slugify_formatting_bug",
        category="logic_bug",
        difficulty="medium",
        description="Slugify uses underscores instead of hyphens and keeps uppercase.",
        files={
            "src/text_utils.py": (
                "def slugify(title: str) -> str:\n"
                "    return title.strip().replace(' ', '_')\n"
            ),
            "tests/test_text_utils.py": (
                "from src.text_utils import slugify\n\n"
                "def test_slugify():\n"
                "    assert slugify('  CI Medic Launch  ') == 'ci-medic-launch'\n"
            ),
        },
    ),
    EvalCase(
        case_id="08_empty_list_zero_division",
        category="edge_case",
        difficulty="easy",
        description="Average crashes with ZeroDivisionError on empty input.",
        files={
            "src/stats.py": (
                "def average(nums: list[float]) -> float:\n"
                "    return sum(nums) / len(nums)\n"
            ),
            "tests/test_stats.py": (
                "from src.stats import average\n\n"
                "def test_average():\n"
                "    assert average([2.0, 4.0]) == 3.0\n"
                "    assert average([]) == 0.0\n"
            ),
        },
    ),
    EvalCase(
        case_id="09_missing_dict_key_error",
        category="edge_case",
        difficulty="easy",
        description="Accesses optional dict key directly causing KeyError.",
        files={
            "src/profile.py": (
                "def get_display_email(user: dict) -> str:\n"
                "    return user['email'].strip().lower()\n"
            ),
            "tests/test_profile.py": (
                "from src.profile import get_display_email\n\n"
                "def test_get_display_email():\n"
                "    assert get_display_email({'email': ' ADA@Example.com '}) == 'ada@example.com'\n"
                "    assert get_display_email({'name': 'Ada'}) == ''\n"
            ),
        },
    ),
    EvalCase(
        case_id="10_none_input_attribute_error",
        category="edge_case",
        difficulty="easy",
        description="Calls .strip() on None instead of returning empty string.",
        files={
            "src/sanitizer.py": (
                "def clean_label(label: str | None) -> str:\n"
                "    return label.strip()\n"
            ),
            "tests/test_sanitizer.py": (
                "from src.sanitizer import clean_label\n\n"
                "def test_clean_label():\n"
                "    assert clean_label('  ok  ') == 'ok'\n"
                "    assert clean_label(None) == ''\n"
            ),
        },
    ),
    EvalCase(
        case_id="11_str_int_concat_type_error",
        category="type_error",
        difficulty="easy",
        description="Concatenates str and int directly causing TypeError.",
        files={
            "src/formatter.py": (
                "def format_attempt(attempt: int) -> str:\n"
                "    return 'Attempt #' + attempt\n"
            ),
            "tests/test_formatter.py": (
                "from src.formatter import format_attempt\n\n"
                "def test_format_attempt():\n"
                "    assert format_attempt(3) == 'Attempt #3'\n"
            ),
        },
    ),
    EvalCase(
        case_id="12_mutable_default_argument",
        category="type_error",
        difficulty="medium",
        description="Mutable default list leaks tags across function calls.",
        files={
            "src/tags.py": (
                "def add_tag(tag: str, existing: list[str] = []) -> list[str]:\n"
                "    existing.append(tag)\n"
                "    return existing\n"
            ),
            "tests/test_tags.py": (
                "from src.tags import add_tag\n\n"
                "def test_add_tag_isolation():\n"
                "    first = add_tag('ci')\n"
                "    second = add_tag('docker')\n"
                "    assert first == ['ci']\n"
                "    assert second == ['docker']\n"
            ),
        },
    ),
    EvalCase(
        case_id="13_lexicographic_age_sort",
        category="type_error",
        difficulty="medium",
        description="Sorts numeric ages as strings causing '10' to sort before '2'.",
        files={
            "src/sorting.py": (
                "def sort_by_age(records: list[dict]) -> list[dict]:\n"
                "    return sorted(records, key=lambda r: str(r['age']))\n"
            ),
            "tests/test_sorting.py": (
                "from src.sorting import sort_by_age\n\n"
                "def test_sort_by_age():\n"
                "    items = [{'name': 'B', 'age': 10}, {'name': 'A', 'age': 2}, {'name': 'C', 'age': 25}]\n"
                "    ordered = [u['name'] for u in sort_by_age(items)]\n"
                "    assert ordered == ['A', 'B', 'C']\n"
            ),
        },
    ),
    EvalCase(
        case_id="14_missing_colon_syntax_error",
        category="syntax_error",
        difficulty="easy",
        description="Missing colon on if statement causes SyntaxError.",
        files={
            "src/validator.py": (
                "def is_positive(n: int) -> bool:\n"
                "    if n > 0\n"
                "        return True\n"
                "    return False\n"
            ),
            "tests/test_validator.py": (
                "from src.validator import is_positive\n\n"
                "def test_is_positive():\n"
                "    assert is_positive(5) is True\n"
                "    assert is_positive(0) is False\n"
            ),
        },
    ),
    EvalCase(
        case_id="15_missing_return_statement",
        category="syntax_error",
        difficulty="easy",
        description="Computes clamped value but forgets return statement.",
        files={
            "src/math_clamp.py": (
                "def clamp(val: int, low: int, high: int) -> int:\n"
                "    result = max(low, min(val, high))\n"
            ),
            "tests/test_math_clamp.py": (
                "from src.math_clamp import clamp\n\n"
                "def test_clamp():\n"
                "    assert clamp(15, 0, 10) == 10\n"
                "    assert clamp(-5, 0, 10) == 0\n"
                "    assert clamp(4, 0, 10) == 4\n"
            ),
        },
    ),
    EvalCase(
        case_id="16_missing_pyyaml_dependency",
        category="dependency_error",
        difficulty="medium",
        description="Imports yaml without listing PyYAML in requirements.txt.",
        install_deps=True,
        files={
            "requirements.txt": "pytest>=8.0.0\n",
            "src/config_loader.py": (
                "import yaml\n\n"
                "def load_yaml(raw: str) -> dict:\n"
                "    return yaml.safe_load(raw) or {}\n"
            ),
            "tests/test_config_loader.py": (
                "from src.config_loader import load_yaml\n\n"
                "def test_load_yaml():\n"
                "    data = load_yaml('service: ci-medic\\nport: 8000')\n"
                "    assert data['service'] == 'ci-medic'\n"
                "    assert data['port'] == 8000\n"
            ),
        },
    ),
]


def materialize_case(case: EvalCase, dest_dir: Path) -> Path:
    """Write all files of an EvalCase into `dest_dir`."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    for rel_path, content in case.files.items():
        target = dest_dir / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    return dest_dir
