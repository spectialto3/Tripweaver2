"""Anaphoric source text can bind identity without changing the quoted words."""
import re

import pytest

from app.contracts.trips import Place
from app.domain.sources import bind_entity_excerpt


NAME = "杭州亚运会博物馆"
HOURS = "博物馆开放时间为每周二至周日的上午9点至下午5点，每周一闭馆，法定节假日除外。"
RESERVATION = "开馆初期博物馆限制每日参观人数，市民和游客需要提前预约。"
CHANNEL = "大家可通过官方公众号进行预约。"
PAGE = (f"{NAME}正式开馆，展现亚运文化。\n"
        f"参观{NAME}，可以了解亚运与未来。\n\n"
        f"{HOURS}\n{RESERVATION}\n{CHANNEL}")


@pytest.fixture
def museum():
    return Place(id="museum", name=NAME, address="浙江省杭州市", longitude=120.1, latitude=30.2,
                 category="博物馆", evidence_ids=["poi-proof"])


@pytest.mark.parametrize("field,quote", [("opening_hours", HOURS), ("reservation", RESERVATION), ("reservation", CHANNEL)])
def test_same_entity_news_paragraphs_can_bind_without_rewriting_quote(museum, field, quote):
    proof = bind_entity_excerpt(museum, PAGE, quote, field)
    assert proof is not None
    assert proof["entity_id"] == museum.id and proof["anchor"] == NAME
    assert proof["method"] == "NEAREST_NAMED_ENTITY_WITH_LOCAL_REFERENCE"
    assert PAGE[proof["anchor_start"]:proof["anchor_end"]] == proof["anchor"]
    assert PAGE[proof["quote_start"]:proof["quote_end"]] == quote
    assert PAGE[proof["context_start"]:proof["context_end"]] == proof["validation_context"]
    assert proof["reference"] in proof["validation_context"]
    assert proof["quote"] == quote and NAME not in proof["quote"]
    assert proof["distance_characters"] <= 1000


def test_normalized_whitespace_retains_original_offsets(museum):
    raw_quote = "博物馆开放时间为\n  每周二至周日的上午9点至下午5点。"
    page = NAME + "正式开馆。\n" + raw_quote
    quote = re.sub(r"\s+", " ", raw_quote)
    proof = bind_entity_excerpt(museum, page, quote, "opening_hours")
    assert proof is not None
    assert page[proof["quote_start"]:proof["quote_end"]] == raw_quote
    assert proof["quote"] == raw_quote


@pytest.mark.parametrize("page,quote,field", [
    (PAGE + "\n" + HOURS, HOURS, "opening_hours"),
    (PAGE, HOURS.replace("上午9点", "上午8点"), "opening_hours"),
    ("博物馆需要预约。\n" + NAME + "正式开馆。", "博物馆需要预约。", "reservation"),
    (NAME + "正式开馆。\n" + "资料说明。" * 250 + HOURS, HOURS, "opening_hours"),
    (PAGE, HOURS, "cost"),
    (NAME + "正式开馆。\n市民和游客需要提前预约。", "市民和游客需要提前预约。", "reservation"),
    (NAME + "正式开馆。\n这里可通过预约平台办理。", "这里可通过预约平台办理。", "reservation"),
    (NAME + "正式开馆。\n## 另一展馆\n" + HOURS, HOURS, "opening_hours"),
    (NAME + "正式开馆。\n预约方式\n" + RESERVATION, RESERVATION, "reservation"),
    (NAME + "正式开馆。\n接下来介绍另一座展馆。\n" + HOURS, HOURS, "opening_hours"),
    (NAME + "正式开馆。\n浙江省博物馆坐落于杭州。\n" + HOURS, HOURS, "opening_hours"),
    ("浙江省博物馆也将开放。\n" + PAGE, HOURS, "opening_hours"),
    (NAME + "正式开馆。\n该地另有同名博物馆。\n" + HOURS, HOURS, "opening_hours"),
    (NAME + "正式开馆。\n所有博物馆通常需要预约。", "所有博物馆通常需要预约。", "reservation"),
    (NAME + "正式开馆。\n博物馆一般周二开放。", "博物馆一般周二开放。", "opening_hours"),
    (NAME + "正式开馆。\n博物馆设有餐饮空间。\n餐厅需要提前预约。", "餐厅需要提前预约。", "reservation"),
])
def test_ambiguous_or_unbound_paragraphs_stay_unknown(museum, page, quote, field):
    assert bind_entity_excerpt(museum, page, quote, field) is None


def test_generic_entity_name_cannot_be_used_as_anchor(museum):
    museum.name = "博物馆"
    assert bind_entity_excerpt(museum, "博物馆已开馆。\n" + HOURS, HOURS, "opening_hours") is None
