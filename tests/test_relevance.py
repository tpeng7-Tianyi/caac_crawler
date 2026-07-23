from pathlib import Path

from caac_tender_crawler.config import load_relevance_rules
from caac_tender_crawler.relevance import evaluate_relevance


ROOT = Path(__file__).resolve().parents[1]
RULES = load_relevance_rules(ROOT / "config" / "relevance.toml")


def test_strong_aviation_organization_signal_is_accepted() -> None:
    decision = evaluate_relevance(
        {"title": "首都机场集团视频监控系统采购公告"}, RULES
    )
    assert decision.accepted
    assert any("机场集团" in reason for reason in decision.reasons)


def test_organization_field_allows_broader_signal() -> None:
    decision = evaluate_relevance(
        {"title": "视频监控采购", "purchaser": "某国际机场有限公司"}, RULES
    )
    assert decision.accepted
    assert any(reason.startswith("机构字段") for reason in decision.reasons)


def test_airport_road_and_unrelated_school_are_rejected() -> None:
    decision = evaluate_relevance(
        {"title": "机场路学校视频监控采购", "purchaser": "某实验学校"}, RULES
    )
    assert not decision.accepted
    assert decision.rejection_reason == "无民航机构信号"

    aviation_school = evaluate_relevance(
        {"title": "视频监控采购", "purchaser": "某航空职业学院"}, RULES
    )
    assert not aviation_school.accepted
