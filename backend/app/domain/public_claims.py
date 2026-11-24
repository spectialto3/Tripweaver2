"""Conservative support checks; excerpt presence alone does not prove a claim."""
import re


def affirmative_excerpt(quote: str, place_name: str, field: str, value: str, *, entity_bound=False) -> bool:
    if not entity_bound and place_name not in quote:
        return False
    if re.search(r"未|并非|没有|不提供|不支持|不设|不具备|不适合|不保证|不能|不开放|不营业|不实|否认|辟谣|无法|取消|暂停|停止|停业|关闭|禁止|可能|仅限|如需|如果|除外|须预约|需预约|但|不过|据说|网传|计划|预计|[?？]", quote):
        return False
    if field in ("accessibility", "dietary"):
        if not value.strip() or len(value) > 80:
            return False
        # Require an affirmative statement about this entity, not a keyword
        # anywhere in a page, another POI, navigation menu or policy warning.
        sentence = re.escape(place_name) + r"\s*(?:景区|景点|餐厅|酒店)?\s*(?:已)?(?:提供|设有|配备|支持)\s*" + re.escape(value)
        return bool(re.fullmatch(sentence + r"(?:设施|服务|餐食|通道|设备|菜单|选项)?[。！.!！\s]*", quote))
    return True
