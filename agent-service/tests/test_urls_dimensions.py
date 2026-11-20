import pytest

from app.tools.dimensions import parse_length, parse_number, unit_in_label
from app.tools.urls import canonical_url, domain_of


@pytest.mark.parametrize("url, expected", [
    ("https://WWW.Shop.GE/Product/Table-120?utm_source=fb&color=oak&fbclid=abc#reviews",
     "https://www.shop.ge/Product/Table-120?color=oak"),
    ("HTTP://shop.ge:80/p?gclid=1&UTM_Campaign=x", "http://shop.ge/p"),
    ("https://shop.ge:8443/p", "https://shop.ge:8443/p"),
    ("https://shop.ge", "https://shop.ge/"),
    ("https://shop.ge/p?b=2&a=1", "https://shop.ge/p?b=2&a=1"),
])
def test_canonical_url(url, expected):
    assert canonical_url(url) == expected


def test_domain_of():
    assert domain_of("https://WWW.Shop.GE/p") == "shop.ge"


@pytest.mark.parametrize("text, expected", [
    ("120", 120), ("1 200", 1200), ("1,200", 1200), ("1,2", 1.2), ("0,750", 0.75),
    ("12,50", 12.5), ("1.200,5", 1200.5), ("1,200.5", 1200.5), ("abc", None),
])
def test_parse_number(text, expected):
    assert parse_number(text) == expected


@pytest.mark.parametrize("text, default, expected", [
    ("120 cm", None, 1200), ("120cm", None, 1200), ("1,2 м", None, 1200), ("75 სმ", None, 750),
    ("47.24 in", None, 1199.896), ('30"', None, 762), ("2.5 m", None, 2500), ("450 mm", None, 450),
    ("120", "cm", 1200), ("120", "CMT", 1200), ("120", None, None), ("120 x 60 cm", None, None),
    ("120 parsecs", None, None),
])
def test_parse_length(text, default, expected):
    assert parse_length(text, default) == expected


@pytest.mark.parametrize("label, unit", [
    ("Ширина, см", "см"), ("Width (cm)", "cm"), ("სიმაღლე (სმ)", "სმ"), ("Width", None), ("Item", None),
])
def test_unit_in_label(label, unit):
    assert unit_in_label(label) == unit
