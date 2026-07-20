"""L1 filter unit tests — pure logic, no infra."""

from china_today.config import FiltersConfig
from china_today.filters.l1 import L1Filter
from china_today.models import Priority


def _filter() -> L1Filter:
    return L1Filter(
        FiltersConfig(
            blacklist=["реклама", "дтп"],
            whitelist=["пекин", "брикс"],
            min_words=5,
            min_words_with_media=0,
        )
    )


def test_blacklist_rejects():
    d = _filter().evaluate("Купите рекламу у нас дёшево прямо сейчас", has_media=False)
    assert not d.passed
    assert d.reason.startswith("blacklist")


def test_too_short_rejected_without_media():
    d = _filter().evaluate("Пекин санкции", has_media=False)
    assert not d.passed
    assert d.reason.startswith("too_short")


def test_short_allowed_with_media():
    d = _filter().evaluate("Пекин фото", has_media=True)
    assert d.passed  # min_words_with_media=0


def test_whitelist_sets_high_priority():
    d = _filter().evaluate("Сегодня Пекин объявил важное решение по торговле", has_media=False)
    assert d.passed
    assert d.priority is Priority.HIGH
    assert d.reason.startswith("whitelist")


def test_default_pass_normal_priority():
    d = _filter().evaluate("Обычная новость про экономику региона без ключевых слов", has_media=False)
    assert d.passed
    assert d.priority is Priority.NORMAL


def test_stem_matches_russian_inflections():
    # Prefix/stem matching is intentional: "реклама" catches "рекламу"/"рекламе".
    for word in ("рекламу", "рекламе", "рекламой"):
        d = _filter().evaluate(f"Купите {word} у нас дёшево прямо сейчас", has_media=False)
        assert not d.passed
        assert d.reason.startswith("blacklist")


def test_left_boundary_prevents_infix_match():
    # Anchored on the left: "пекин" should not match inside "запекинский".
    d = _filter().evaluate("Это был запекинский эксперимент над тестовой выборкой данных", has_media=False)
    assert d.priority is Priority.NORMAL  # no spurious whitelist HIGH
