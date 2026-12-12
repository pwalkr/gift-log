from datetime import date

from app.search import parse_query

TODAY = date(2026, 12, 11)


def p(q):
    return parse_query(q, TODAY)


def test_plain_item():
    pq = p("lego")
    assert pq.terms == ["lego"]
    assert not (pq.years or pq.events or pq.from_phrases or pq.to_phrases)


def test_empty():
    assert p("").is_empty()
    assert p("   ").is_empty()


def test_person_and_year():
    pq = p("Nana 2025")
    assert pq.terms == ["nana"]
    assert pq.years == [2025]


def test_from_last_year():
    pq = p("from mom last year")
    assert pq.from_phrases == [["mom"]]
    assert pq.years == [2025]
    assert pq.terms == []


def test_this_year():
    assert p("this year").years == [2026]


def test_event_and_year():
    pq = p("christmas 2024")
    assert pq.events == ["Christmas"]
    assert pq.years == [2024]


def test_event_synonyms():
    assert p("xmas").events == ["Christmas"]
    assert p("bday").events == ["Birthday"]
    assert p("birthdays").events == ["Birthday"]


def test_last_christmas():
    pq = p("last christmas")
    assert pq.events == ["Christmas"]
    assert pq.years == [2025]


def test_to_and_for():
    assert p("to emma").to_phrases == [["emma"]]
    assert p("for emma").to_phrases == [["emma"]]


def test_from_multiword_stops_at_filters():
    pq = p("from aunt bee 2024 birthday")
    assert pq.from_phrases == [["aunt", "bee"]]
    assert pq.years == [2024]
    assert pq.events == ["Birthday"]


def test_from_and_to_together():
    pq = p("from nana to emma xmas")
    assert pq.from_phrases == [["nana"]]
    assert pq.to_phrases == [["emma"]]
    assert pq.events == ["Christmas"]


def test_possessive_and_stopwords():
    pq = p("Emma's gifts from the Nana")
    assert pq.terms == ["emma"]
    assert pq.from_phrases == [["nana"]]


def test_dangling_keyword_ignored():
    pq = p("lego from")
    assert pq.terms == ["lego"]
    assert pq.from_phrases == []


def test_multiple_years_dedup():
    assert p("2024 2025 2024").years == [2024, 2025]


def test_non_year_numbers_are_terms():
    assert p("lego 42").terms == ["lego", "42"]
    assert p("3000").years == []


def test_punctuation():
    pq = p("dino, lego!")
    assert pq.terms == ["dino", "lego"]
