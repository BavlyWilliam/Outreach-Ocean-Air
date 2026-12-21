"""Two fixes found in the 2026-12-21 check of the real data:
- OpenStreetMap names UAE cities in Arabic, so "Dubai" found nothing; the English name now counts too.
- Gemini answers with 36 destinations, 8 languages, "UAE" or a null field were thrown away; now trimmed."""
from app import discovery
from app.research import CompanyProfile


def test_osm_query_matches_the_english_city_name_too():
    q = discovery.build_overpass_query("travel_agency", "Dubai", 25)
    assert 'area["name"="Dubai"]["boundary"="administrative"];' in q
    assert 'area["name:en"="Dubai"]["boundary"="administrative"];' in q
    assert q.count("->.a;") == 1 and "(area.a)" in q


def test_osm_query_still_strips_quotes_from_the_city():
    q = discovery.build_overpass_query("travel_agency", 'Ro"ma', 25)
    assert '"Roma"' in q and 'Ro"ma' not in q


def test_a_long_gemini_answer_is_trimmed_not_thrown_away():
    p = CompanyProfile.model_validate({
        "is_travel_business": True, "business_type": "travel_agency",
        "summary": "s" * 900, "target_customers": None,
        "destinations_sold": [f"Place {i}" for i in range(69)],
        "languages": ["es", "en", "fr", "de", "it", "pt", "ca", "eu"],
        "ocean_air_regions": ["UAE", "Egypt", "United Arab Emirates", "Morocco", "Japan"],
        "evidence": [{"claim": "c" * 250, "quote": "q" * 350, "url": "https://x.example"},
                     {"claim": "no url", "quote": "q"}] + [{"claim": "c", "quote": "q", "url": "u"}] * 9})
    assert len(p.summary) == 800 and p.target_customers == ""
    assert len(p.destinations_sold) == 30 and len(p.languages) == 6
    assert p.ocean_air_regions == ["uae", "egypt", "morocco"]
    assert len(p.evidence) == 8 and len(p.evidence[0].claim) == 200 and len(p.evidence[0].quote) == 300


def test_a_normal_answer_is_unchanged():
    raw = {"is_travel_business": True, "business_type": "tour_operator", "summary": "Madrid operator.",
           "destinations_sold": ["Egipto"], "ocean_air_regions": ["egypt"], "languages": ["es"],
           "evidence": [{"claim": "Sells Egypt", "quote": "circuitos por Egipto", "url": "https://v.example"}]}
    p = CompanyProfile.model_validate(raw)
    assert p.destinations_sold == ["Egipto"] and p.ocean_air_regions == ["egypt"] and p.languages == ["es"]
    assert p.evidence[0].quote == "circuitos por Egipto"
