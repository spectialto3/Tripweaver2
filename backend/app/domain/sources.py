"""Authority is a program policy, never a search ranking or model decision."""
import hashlib
import ipaddress
import re
from urllib.parse import parse_qsl, urlsplit, urlunsplit


def public_https_url(raw):
    if not isinstance(raw, str) or len(raw) > 2048 or any(ord(c) < 33 or ord(c) == 127 for c in raw):
        return None
    try:
        parsed = urlsplit(raw.strip())
        host = (parsed.hostname or "").encode("idna").decode("ascii").lower().rstrip(".")
        if (parsed.scheme != "https" or not host or parsed.username or parsed.password
                or parsed.port not in (None, 443) or "." not in host or "\\" in raw
                or host.endswith((".localhost", ".local", ".internal", ".test", ".invalid"))):
            return None
        try:
            ipaddress.ip_address(host)
            return None
        except ValueError:
            pass
        if not re.fullmatch(r"[a-z0-9.-]+", host) or not re.fullmatch(r"[a-z][a-z0-9-]{1,62}", host.split(".")[-1]):
            return None
        credential_names = {"apikey", "xapikey", "accesskey", "accesstoken", "authtoken", "key", "token", "password", "secret", "authorization", "signature"}
        if any(re.sub(r"[-_]", "", key).lower() in credential_names
               or re.search(r"(?:^|_)(?:key|token|password|secret|authorization|signature)(?:$|_)", key, re.I)
               for key, _ in parse_qsl(parsed.query)):
            return None
        return urlunsplit(("https", host, parsed.path or "/", parsed.query, ""))
    except (ValueError, UnicodeError):
        return None


def authority(raw, settings):
    url = public_https_url(raw)
    if not url:
        return {"trusted": False, "reason": "INVALID_PUBLIC_HTTPS", "url": None}
    host = urlsplit(url).hostname
    allowed = [d.strip().lower().rstrip(".") for d in settings.verified_source_domains.split(",") if d.strip()]
    if any(host == domain or host.endswith("." + domain) for domain in allowed):
        return {"trusted": True, "reason": "CONFIGURED_OFFICIAL_DOMAIN", "url": url}
    if getattr(settings, "auto_trust_government_sources", True) and host.endswith(".gov.cn"):
        return {"trusted": True, "reason": "GOVERNMENT_CN_DOMAIN", "url": url}
    return {"trusted": False, "reason": "SOURCE_REQUIRES_APPROVAL", "url": url}


def source_id(url):
    return "web-" + hashlib.sha256(url.encode()).hexdigest()[:24]


def entity_aliases(place):
    names = [place.name]
    # Provider-issued full scenic names commonly prefix an independently named
    # park. Do not strip to generic short names such as a hall or entrance.
    suffix = re.split(r"[-—·]", place.name)[-1].strip()
    if len(suffix) >= 4 and suffix != place.name:
        names.append(suffix)
    return names


_ENTITY_FAMILIES = (
    (("博物馆", "博物院", "纪念馆", "美术馆", "科技馆", "展览馆", "艺术馆"),
     ("博物馆", "博物院", "本馆", "该馆", "该博物馆", "馆方")),
    (("酒店", "宾馆", "旅馆"), ("酒店", "宾馆", "本酒店", "该酒店", "本店", "该店")),
    (("餐厅", "餐馆", "饭店"), ("餐厅", "餐馆", "本店", "该店", "本餐厅", "该餐厅")),
    (("公园", "景区", "风景区", "园区", "植物园", "动物园"),
     ("公园", "景区", "园区", "本园", "该园", "本景区", "该景区")),
)
_ALL_ENTITY_TYPES = tuple(dict.fromkeys(kind for kinds, _ in _ENTITY_FAMILIES for kind in kinds))
_TOPIC_SWITCH = r"同名|另一(?:家|座|个|处)|其他(?:博物馆|景区|公园|酒店|餐厅)|隔壁|旁边的|下面介绍|接下来介绍|转而|转向|相比之下|分馆|分园|分店|另址"
_GENERIC_PREFIX = r"^(?:(?:开馆初期|开馆以来|开馆之后|据了解|记者了解到|他表示|她表示|目前|如今|其中|这里的|当地的|建成后的|投入使用的)|(?:本|该|此|这座|这家|这个|在|为|对|向|和|与|的|及|来到|参观))*$"


def _normalized_positions(text):
    characters, positions = [], []
    for index, char in enumerate(text):
        if char.isspace():
            if characters and characters[-1] != " ":
                characters.append(" ")
                positions.append(index)
        else:
            characters.append(char)
            positions.append(index)
    if characters and characters[-1] == " ":
        characters.pop()
        positions.pop()
    return "".join(characters), positions


def _binding_family(place):
    description = place.name + " " + place.category
    for kinds, references in _ENTITY_FAMILIES:
        if any(kind in description for kind in kinds):
            return kinds, references
    if "住宿" in place.category:
        return _ENTITY_FAMILIES[1]
    if "餐饮" in place.category:
        return _ENTITY_FAMILIES[2]
    if "风景" in place.category:
        return _ENTITY_FAMILIES[3]
    return None


def _enclosing_area_matches(text, aliases):
    """Parent scenic areas explicitly stated in text to include this target."""
    types = "|".join(sorted(map(re.escape, _ALL_ENTITY_TYPES), key=len, reverse=True))
    pattern = rf"(?P<parent>[\u4e00-\u9fffA-Za-z0-9·]{{2,25}}(?:{types}))\s*[（(]\s*(?:含|包括|包含|内含|下辖)\s*(?P<members>[^）)]{{1,100}})[）)]"
    parents, member_spans = [], []
    for match in re.finditer(pattern, text):
        members = match.group("members")
        if any(alias in members for alias in aliases):
            parent = match.group("parent")
            if parent not in parents:
                parents.append(parent)
            member_spans.append(match.span("members"))
    return parents, member_spans


def _enclosing_parent_aliases(parents):
    aliases = []
    types = sorted(_ALL_ENTITY_TYPES, key=len, reverse=True)
    for parent in parents:
        if parent not in aliases:
            aliases.append(parent)
        kind = next((t for t in types if parent.endswith(t)), None)
        if kind:
            stem = parent[:-len(kind)]
            for cut in range(1, max(1, len(stem) - 2)):
                if len(stem[cut:]) >= 3:
                    short = stem[cut:] + kind
                    if short not in aliases:
                        aliases.append(short)
    return aliases


def _other_named_place(text, aliases, *, enclosing_parents=(), member_spans=()):
    types = "|".join(sorted(map(re.escape, _ALL_ENTITY_TYPES), key=len, reverse=True))
    pattern = rf"(?P<prefix>[\u4e00-\u9fffA-Za-z0-9·]{{2,35}}?)(?P<kind>{types})"
    allowed = (*aliases, *_enclosing_parent_aliases(enclosing_parents))
    for match in re.finditer(pattern, text):
        candidate = match.group(0)
        if any(candidate.endswith(name) for name in allowed):
            continue
        if any(start <= match.start() and match.end() <= end for start, end in member_spans):
            continue
        if not re.fullmatch(_GENERIC_PREFIX, match.group("prefix")):
            return True
    return False


def mentions_other_entity(place, text):
    """A target name used as a landmark does not make another venue its fact."""
    aliases = entity_aliases(place)
    family = _binding_family(place)
    if family:
        kinds = family[0]
    else:
        # AMap may return a short scenic name ('西湖') with only an application
        # role. Its ordinary '西湖景区' form is the same identity; '西湖酒店'
        # remains another venue and cannot be whitelisted by a generic suffix.
        kinds = {"activity": ("景区", "风景区", "公园"), "hotel": ("酒店", "宾馆", "旅馆"),
                 "meal": ("餐厅", "餐馆", "饭店")}.get(place.category, ())
    expanded = [*aliases, *(name + kind for name in aliases for kind in kinds if not name.endswith(kind))]
    parents, member_spans = _enclosing_area_matches(text, expanded)
    return _other_named_place(text, expanded, enclosing_parents=parents, member_spans=member_spans)


def limited_opening_heading(place, text, quote):
    """Return a local temporal heading that an isolated hours quote omitted.

    Only the current section, within 1000 characters, participates. A heading
    for another named venue starts a different section, rather than imposing
    its winter/temporary arrangements on this venue elsewhere in the page.
    """
    if not isinstance(text, str) or not isinstance(quote, str):
        return None
    normalized, positions = _normalized_positions(text)
    excerpt = re.sub(r"\s+", " ", quote).strip()
    if not excerpt:
        return None
    temporal = r"冬季|夏季|春季|秋季|旺季|淡季|寒假|暑期|夏令|冬令|临时|活动期间|节假日|春节|国庆|假期|\d{4}年\d{1,2}月|\d{4}-\d{1,2}-\d{1,2}"
    opening = r"开放|营业|开园|开馆|参观|游览|入馆|入园|通知|须知|公告|安排|时段"
    for match in re.finditer(re.escape(excerpt), normalized):
        start = positions[match.start()]
        line_start = text.rfind("\n", 0, start) + 1
        preceding = text[max(0, line_start - 1000):line_start]
        for line in reversed(preceding.splitlines()):
            candidate = line.strip()
            if not candidate:
                continue
            is_heading = (len(candidate) <= 100 and not re.search(r"[。！？!?；;]", candidate)
                          and (re.search(opening, candidate) or re.match(r"#{1,6}\s|<h[1-6]\b", candidate)))
            if not is_heading:
                continue
            if mentions_other_entity(place, candidate):
                break
            if re.search(temporal, candidate) and re.search(opening, candidate):
                return candidate
            # A fresh named venue heading resets a preceding section's scope.
            if any(name in candidate for name in entity_aliases(place)):
                break
    return None


def _binding_heading(text):
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        if (re.match(r"#{1,6}\s|<h[1-6]\b|第[一二三四五六七八九十\d]+[章节]|[一二三四五六七八九十\d]+[、．.]", line)
                or 2 <= len(line) <= 24 and not re.search(r"[。！？!?；;，,]", line)):
            return True
    return False


def bind_entity_excerpt(place, text, quote, field, *, max_distance=1000):
    """Bind an anaphoric excerpt to a nearby unique named entity, or return None.

    This proves only entity reference. It never proves field values or source
    authority. All excerpts and offsets refer to unchanged original page text;
    callers must retain the supplied quote and store this record separately.
    """
    if field not in ("opening_hours", "reservation") or not isinstance(text, str) or not isinstance(quote, str):
        return None
    family = _binding_family(place)
    if not family:
        return None
    kinds, references = family
    aliases = [re.sub(r"\s+", " ", name).strip() for name in entity_aliases(place)]
    qualified = []
    for name in aliases:
        if len(name) == 3 and name not in _ALL_ENTITY_TYPES:
            # A provider scenic short name is not an unrestricted substring
            # anchor. Require the official text to name its explicit POI type.
            suffixes = ("景区", "风景区") if "风景" in place.category else tuple(kind for kind in kinds if kind in place.category)
            qualified.extend(name + kind for kind in suffixes if not name.endswith(kind))
    aliases = [name for name in aliases if len(name) >= 4 and name not in _ALL_ENTITY_TYPES]
    aliases = list(dict.fromkeys([*aliases, *qualified]))
    normalized, positions = _normalized_positions(text)
    excerpt = re.sub(r"\s+", " ", quote).strip()
    if not excerpt or any(name in excerpt for name in aliases):
        return None  # Direct-name claims use the ordinary verification path.
    occurrences = list(re.finditer(re.escape(excerpt), normalized))
    if not occurrences or len(occurrences) > 8:
        return None
    proofs = [_bind_occurrence(place, text, normalized, positions, match.start(), match.end(), aliases,
                               kinds, references, max_distance) for match in occurrences]
    if any(proof is None for proof in proofs):
        return None
    # Responsive pages commonly repeat a table and a plain-text article. Every
    # occurrence must independently bind, with the same anchor-to-quote scope.
    if len({proof["_scope"] for proof in proofs}) != 1:
        return None
    if len(proofs) == 1 and proofs[0]["_other_before_anchor"]:
        return None
    for proof in proofs:
        proof.pop("_scope")
        proof.pop("_other_before_anchor")
    result = dict(proofs[0])
    result["occurrence_witnesses"] = proofs
    return result


def _bind_occurrence(place, text, normalized, positions, start, end, aliases, kinds, references, max_distance):
    excerpt = normalized[start:end]
    anchors = [(m.start(), m.end(), alias) for alias in aliases
               for m in re.finditer(re.escape(alias), normalized[:start])]
    if not anchors:
        return None
    anchor_start, anchor_end, alias = max(anchors, key=lambda item: item[0])
    if start - anchor_end > min(1000, max(0, max_distance)):
        return None
    raw_anchor_start, raw_anchor_end = positions[anchor_start], positions[anchor_end - 1] + 1
    raw_start, raw_end = positions[start], positions[end - 1] + 1
    between = text[raw_anchor_end:raw_start]
    window = normalized[max(0, start - 1000):end]
    scope = normalized[anchor_start:end]
    if (_binding_heading(between) or re.search(_TOPIC_SWITCH, window)
            or _other_named_place(scope, aliases)):
        return None
    types = "|".join(map(re.escape, kinds))
    if re.search(rf"(?:各类|所有|其他|这类|此类|同类|大部分|许多|全市|全省|全国|国内)\s*(?:{types})|(?:{types})\s*(?:通常|一般|普遍)", window):
        return None
    if any(kind in excerpt for kind in _ALL_ENTITY_TYPES if kind not in kinds):
        return None
    local_start = max(anchor_end, start - 300)
    referents = [(m.start() + local_start, m.end() + local_start, reference)
                 for reference in references for m in re.finditer(re.escape(reference), normalized[local_start:end])]
    if not referents:
        return None
    ref_start, _, reference = max(referents, key=lambda item: item[0])
    raw_reference = positions[ref_start]
    context_start = max(raw_anchor_end, text.rfind("\n", 0, raw_reference) + 1)
    context = text[context_start:raw_end]
    return {"method": "NEAREST_NAMED_ENTITY_WITH_LOCAL_REFERENCE", "entity_id": place.id,
            "canonical_name": place.name, "anchor": text[raw_anchor_start:raw_anchor_end],
            "anchor_start": raw_anchor_start, "anchor_end": raw_anchor_end,
            "quote": text[raw_start:raw_end], "quote_start": raw_start, "quote_end": raw_end,
            "reference": reference, "validation_context": context, "context_start": context_start,
            "context_end": raw_end, "distance_characters": start - anchor_end,
            "_scope": scope, "_other_before_anchor": _other_named_place(window, aliases)}
