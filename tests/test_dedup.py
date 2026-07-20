"""Dedup unit tests — pure logic, no infra."""

from china_today import dedup


def test_exact_hash_ignores_formatting():
    a = "Пекин объявил новые санкции!!!"
    b = "пекин  объявил   новые санкции"
    assert dedup.content_hash(a) == dedup.content_hash(b)


def test_exact_hash_differs_on_content():
    assert dedup.content_hash("Пекин санкции") != dedup.content_hash("Токио санкции")


def test_simhash_near_for_rewrites():
    a = "Китай ввёл новые ограничения на экспорт редкоземельных металлов"
    b = "Китай ввёл новые ограничения на экспорт редкоземельных металлов сегодня"
    assert dedup.is_near_duplicate(dedup.simhash(a), dedup.simhash(b))


def test_simhash_far_for_different_news():
    a = "Китай ввёл ограничения на экспорт металлов"
    b = "Погода в Москве завтра дождь и ветер весь день"
    assert not dedup.is_near_duplicate(dedup.simhash(a), dedup.simhash(b))


def test_signed64_roundtrip():
    for text in ("test", "Пекин", "a b c d e f"):
        h = dedup.simhash(text)
        assert dedup.from_signed64(dedup.to_signed64(h)) == h


def test_signed64_in_bigint_range():
    h = dedup.simhash("любой текст для проверки диапазона")
    signed = dedup.to_signed64(h)
    assert -(2**63) <= signed <= 2**63 - 1
