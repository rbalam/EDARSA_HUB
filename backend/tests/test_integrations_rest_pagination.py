import pytest
from modules.integrations_runtime.rest_pagination import collect_pages

def test_pages():
    pages = {None: {"items": [{"id": 1}], "next_cursor": "a"}, "a": {"items": [{"id": 2}], "next_cursor": None}}
    assert collect_pages(pages.__getitem__, max_pages=2) == [{"id": 1}, {"id": 2}]

def test_cycle():
    with pytest.raises(ValueError):
        collect_pages(lambda _: {"items": [], "next_cursor": "a"}, max_pages=3)

def test_missing_state():
    with pytest.raises(ValueError):
        collect_pages(lambda _: {"items": []}, max_pages=1)

def test_limit():
    with pytest.raises(ValueError):
        collect_pages(lambda _: {"items": [], "next_cursor": "a"}, max_pages=1)
