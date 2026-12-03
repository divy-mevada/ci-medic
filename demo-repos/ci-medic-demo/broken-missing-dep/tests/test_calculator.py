import pytest
from src.calculator import add, divide, paginate, parse_yaml_config


def test_add():
    assert add(2, 3) == 5


def test_divide():
    assert divide(10, 2) == 5.0


def test_paginate():
    items = list(range(1, 11))
    assert paginate(items, page=1, page_size=4) == [1, 2, 3, 4]


def test_parse_yaml_config():
    config = parse_yaml_config("name: test\nenabled: true")
    assert config["name"] == "test"
    assert config["enabled"] is True
