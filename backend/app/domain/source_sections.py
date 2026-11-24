"""Original-text section witnesses for field-specific official-page checks."""
from datetime import date
import re

from .sources import _normalized_positions


_ORDINALS = {word: index for index, word in enumerate(("一", "二", "三", "四", "五", "六", "七", "八", "九", "十"), 1)}
_HEADING = re.compile(r"(?<![\w\u4e00-\u9fff])(?P<number>[一二三四五六七八九十]+)、\s*(?P<title>[^\s\d:：，,。；;（()|]+)")
_OPENING_TITLE = re.compile(r"(?:景区|景点|园区|公园|本园|本馆|本店|餐厅|酒店)?(?:开放|营业|开馆|开园|参观|接待)时间")


def opening_section_contexts(text, quote):
    """Return complete, reliably closed peer sections with unchanged offsets.

    No sentence is cut out merely because it contains a limitation. Responsive
    table/plain-text copies must all yield the same complete section.
    """
    normalized, positions = _normalized_positions(text)
    excerpt = re.sub(r"\s+", " ", quote).strip()
    occurrences = list(re.finditer(re.escape(excerpt), normalized)) if excerpt else []
    if not occurrences or len(occurrences) > 8:
        return None
    headings = list(_HEADING.finditer(normalized))
    witnesses = []
    for occurrence in occurrences:
        candidates = [(index, heading) for index, heading in enumerate(headings) if heading.start() <= occurrence.start()]
        if not candidates:
            return None
        index, heading = candidates[-1]
        if index + 1 >= len(headings) or not _OPENING_TITLE.fullmatch(heading["title"]):
            return None
        following = headings[index + 1]
        number = _ORDINALS.get(heading["number"])
        if number is None or _ORDINALS.get(following["number"]) != number + 1 or occurrence.end() > following.start():
            return None
        start, end = positions[heading.start()], positions[following.start()]
        quote_start, quote_end = positions[occurrence.start()], positions[occurrence.end() - 1] + 1
        witnesses.append({"method": "COMPLETE_NUMBERED_PEER_SECTION", "heading": heading["title"],
                          "start": start, "end": end, "quote_start": quote_start, "quote_end": quote_end,
                          "content": text[start:end], "quote": text[quote_start:quote_end]})
    if len({re.sub(r"\s+", " ", witness["content"]).strip() for witness in witnesses}) != 1:
        return None
    return witnesses


def document_effective_date_witnesses(text):
    """Find explicit whole-notice effective dates, never publication metadata."""
    pattern = (r"(?:本须知|本通知|本规定|本公告|本通告)[^。！？\n]{0,80}?"
               r"自\s*(?P<year>\d{4})年\s*(?P<month>\d{1,2})月\s*(?P<day>\d{1,2})日\s*起(?:实行|施行|执行|生效)")
    result = []
    for match in re.finditer(pattern, text):
        effective = date(int(match["year"]), int(match["month"]), int(match["day"]))
        result.append({"date": effective.isoformat(), "start": match.start(), "end": match.end(),
                       "quote": text[match.start():match.end()]})
    if len({witness["date"] for witness in result}) > 1:
        raise ValueError("同页公告生效日期存在歧义")
    return result
