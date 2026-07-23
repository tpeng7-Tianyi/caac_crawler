from caac_tender_crawler.matcher import clean_display_text, match_payload, normalize_for_match
from caac_tender_crawler.models import KeywordRule


def test_html_cleanup_and_normalization() -> None:
    assert clean_display_text("<p>机场&nbsp;<b>大屏</b></p>") == "机场 大屏"
    assert normalize_for_match("ＡＤＳ－Ｂ") == "adsb"


def test_aliases_and_overlapping_keywords_all_match() -> None:
    rules = [
        KeywordRule("ADSB", ("ADSB",)),
        KeywordRule("ACDM", ("ACDM",)),
        KeywordRule("FIDS智慧航显", ("FIDS", "智慧航显", "航班信息显示系统")),
        KeywordRule("机场", ("机场",)),
        KeywordRule("机场集成", ("机场集成",)),
        KeywordRule("集成", ("集成",)),
    ]
    payload = {
        "title": "机场集成项目",
        "content": "建设 ADS-B、A CDM 与航班信息显示系统。",
    }
    hits = match_payload(payload, rules)
    labels = list(dict.fromkeys(hit.keyword for hit in hits))
    assert labels == ["ADSB", "ACDM", "FIDS智慧航显", "机场", "机场集成", "集成"]
    assert any("ADS-B" in hit.snippet for hit in hits if hit.keyword == "ADSB")


def test_occurrences_are_limited_per_keyword() -> None:
    rule = KeywordRule("机场", ("机场",))
    hits = match_payload({"a": "机场", "b": "机场", "c": "机场", "d": "机场"}, [rule])
    assert len(hits) == 3


def test_preferred_fields_are_kept_before_occurrence_limit() -> None:
    rule = KeywordRule("视频监控", ("视频监控",))
    hits = match_payload(
        {
            "approval": "视频监控",
            "media": "视频监控",
            "contact": "视频监控",
            "body": "视频监控系统建设",
        },
        [rule],
        preferred_field_patterns=("body",),
    )

    assert len(hits) == 3
    assert hits[0].field == "body"
