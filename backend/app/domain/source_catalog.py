"""Program-owned source hints. Discovery hints never grant page authority."""
from urllib.parse import urlsplit
import re

from .sources import authority


# These bootstrap domains are backed by verified official-host receipts.
# Do not derive a government hostname from a city spelling or a model response.
# New destinations can use administrator-approved domains until catalogued.
GOVERNMENT_SOURCE_CATALOG = {"杭州": ("wgly.hangzhou.gov.cn", "westlake.hangzhou.gov.cn")}


def operating_topic_relevance(title, content, *, scope="search_title_snippet"):
    """A discovery hint about visible text, never authority or fact proof."""
    text = str(title or "") + "\n" + str(content or "")
    heading = str(title or "").strip() or str(content or "")[:300]
    if re.search(r"(?:行政|规范性).*文件", heading) and re.search(r"清理|目录|废止|失效|清单", heading):
        status, message = "UNRELATED_ADMIN_CATALOG", "当前内容为行政文件清理或目录线索，不宜用于营业、预约等字段核验。"
    elif re.search(r"营业|开放时间|开放时段|开馆|闭馆|入馆|入场|预约|预订|票价|门票|收费|免费|[0-2]?\d[:：][0-5]\d", text):
        status, message = "FIELD_CLUES_PRESENT", "当前内容出现经营字段线索，具体实体、适用范围和原文仍需逐项认证。"
    else:
        status, message = "NO_FIELD_CLUES", "当前可见内容未出现营业或预约等字段线索，不能据此断言整个页面没有相关信息。"
    return {"status": status, "scope": scope, "message": message, "evidence_status": "UNKNOWN"}


def official_domain_hints(destination, settings):
    configured = [d.strip().lower().rstrip(".") for d in settings.verified_source_domains.split(",") if d.strip()]
    automatic = []
    if getattr(settings, "auto_trust_government_sources", True):
        text = (destination or "").strip()
        for name, domains in GOVERNMENT_SOURCE_CATALOG.items():
            if text in {name, name + "市", "浙江" + name, "浙江省" + name, "浙江省" + name + "市"}:
                automatic.extend(domains)
    result = []
    for domain in [*automatic, *configured]:
        if "/" in domain or ":" in domain:
            continue
        policy = authority("https://" + domain, settings)
        if policy["trusted"] and urlsplit(policy["url"]).hostname == domain and domain not in result:
            result.append(domain)
    return result[:10]
