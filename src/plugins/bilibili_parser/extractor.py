import html
import re
from collections.abc import Iterable
from typing import Any
from urllib.parse import unquote, urlsplit

from nonebot.adapters import Event

from .models import ResourceKind, ResourceRef

_BV_PATTERN = re.compile(r"(?<![0-9A-Za-z])BV[0-9A-Za-z]{10}", re.IGNORECASE)
_AV_PATTERN = re.compile(r"(?<![0-9A-Za-z])av(\d{1,12})", re.IGNORECASE)
_CV_PATTERN = re.compile(r"(?<![0-9A-Za-z])cv(\d{3,12})", re.IGNORECASE)
_LIVE_ID_PATTERN = re.compile(r"(?:直播间|房间号)\s*[:：#]?\s*(\d{1,12})")
_DYNAMIC_ID_PATTERN = re.compile(r"(?:动态ID|动态号)\s*[:：#]?\s*(\d{8,20})")
_CARD_TITLE_PATTERN = re.compile(r"^title\s*:\s*(.+)$", re.IGNORECASE | re.MULTILINE)
_BILIBILI_CARD_PATTERN = re.compile(
    r"^\[卡片消息\]\s*小程序\b.*?^source\s*:\s*哔哩哔哩\s*$",
    re.IGNORECASE | re.MULTILINE | re.DOTALL,
)
_URL_PATTERN = re.compile(
    r"(?<![0-9A-Za-z.-])(?:https?://)?(?:www\.|m\.)?(?:"
    r"b23\.tv|bilibili\.com|live\.bilibili\.com|t\.bilibili\.com"
    r")/[^\s<>'\"\]\[{}]+",
    re.IGNORECASE,
)
_TRAILING_PUNCTUATION = ".,!?;:，。！？；：、）)]}》】"


def _flatten(value: Any) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for child in value.values():
            yield from _flatten(child)
    elif isinstance(value, (list, tuple)):
        for child in value:
            yield from _flatten(child)


def collect_event_payload(event: Event) -> str:
    """Collect text from ordinary messages and JSON/XML-style share segments."""
    parts = [event.get_plaintext()]
    try:
        for segment in event.get_message():
            parts.extend(_flatten(segment.data))
    except (AttributeError, TypeError):
        pass
    payload = "\n".join(part for part in parts if part)
    normalized = html.unescape(payload).replace("\\/", "/")
    normalized = re.sub(r"\\u002[fF]", "/", normalized)
    normalized = re.sub(r"\\u003[aA]", ":", normalized)
    normalized = re.sub(r"\\u0026", "&", normalized)
    return unquote(normalized)


def _ref_from_url(  # noqa: C901, PLR0911 - URL families have distinct exits
    raw_url: str,
) -> ResourceRef | None:
    url = unquote(raw_url).rstrip(_TRAILING_PUNCTUATION)
    if "://" not in url:
        url = f"https://{url}"
    parsed = urlsplit(url)
    host = parsed.netloc.lower().removeprefix("www.").removeprefix("m.")
    path = parsed.path.rstrip("/")

    if host == "b23.tv":
        short_id = path.strip("/").split("/", 1)[0]
        if short_id:
            return ResourceRef(ResourceKind.SHORT, short_id, url)
        return None

    if host == "live.bilibili.com":
        match = re.search(r"/(?:h5/)?(\d+)", path)
        if match:
            room_id = match.group(1)
            return ResourceRef(
                ResourceKind.LIVE,
                room_id,
                f"https://live.bilibili.com/{room_id}",
            )
        return None

    if host == "t.bilibili.com":
        match = re.search(r"/(\d+)", path)
        if match:
            dynamic_id = match.group(1)
            return ResourceRef(
                ResourceKind.DYNAMIC,
                dynamic_id,
                f"https://www.bilibili.com/opus/{dynamic_id}",
            )
        return None

    if host != "bilibili.com":
        return None

    match = re.search(r"/video/(BV[0-9A-Za-z]{10}|av\d+)", path, re.IGNORECASE)
    if match:
        video_id = match.group(1)
        video_id = (
            f"BV{video_id[2:]}"
            if video_id.lower().startswith("bv")
            else video_id.lower()
        )
        return ResourceRef(
            ResourceKind.VIDEO,
            video_id,
            f"https://www.bilibili.com/video/{video_id}",
        )

    match = re.search(r"/read/(?:mobile/)?cv(\d+)", path, re.IGNORECASE)
    if match:
        article_id = match.group(1)
        return ResourceRef(
            ResourceKind.ARTICLE,
            article_id,
            f"https://www.bilibili.com/read/cv{article_id}",
        )

    match = re.search(r"/(?:opus|dynamic)/(\d+)", path, re.IGNORECASE)
    if match:
        dynamic_id = match.group(1)
        return ResourceRef(
            ResourceKind.DYNAMIC,
            dynamic_id,
            f"https://www.bilibili.com/opus/{dynamic_id}",
        )
    return None


def discover_resources(  # noqa: C901, PLR0912 - distinct ID and card patterns
    payload: str,
) -> list[ResourceRef]:
    found: list[ResourceRef] = []
    occupied: list[tuple[int, int]] = []

    for match in _URL_PATTERN.finditer(payload):
        ref = _ref_from_url(match.group(0))
        if ref:
            found.append(ref)
            occupied.append(match.span())

    def outside_url(match: re.Match[str]) -> bool:
        return not any(start <= match.start() < end for start, end in occupied)

    for match in _BV_PATTERN.finditer(payload):
        if outside_url(match):
            bvid = f"BV{match.group(0)[2:]}"
            found.append(
                ResourceRef(
                    ResourceKind.VIDEO,
                    bvid,
                    f"https://www.bilibili.com/video/{bvid}",
                )
            )

    for match in _AV_PATTERN.finditer(payload):
        if outside_url(match):
            aid = match.group(1)
            found.append(
                ResourceRef(
                    ResourceKind.VIDEO,
                    f"av{aid}",
                    f"https://www.bilibili.com/video/av{aid}",
                )
            )

    for match in _CV_PATTERN.finditer(payload):
        if outside_url(match):
            article_id = match.group(1)
            found.append(
                ResourceRef(
                    ResourceKind.ARTICLE,
                    article_id,
                    f"https://www.bilibili.com/read/cv{article_id}",
                )
            )

    for match in _LIVE_ID_PATTERN.finditer(payload):
        room_id = match.group(1)
        found.append(
            ResourceRef(
                ResourceKind.LIVE,
                room_id,
                f"https://live.bilibili.com/{room_id}",
            )
        )

    for match in _DYNAMIC_ID_PATTERN.finditer(payload):
        dynamic_id = match.group(1)
        found.append(
            ResourceRef(
                ResourceKind.DYNAMIC,
                dynamic_id,
                f"https://www.bilibili.com/opus/{dynamic_id}",
            )
        )

    if not found and _BILIBILI_CARD_PATTERN.search(payload):
        title_match = _CARD_TITLE_PATTERN.search(payload)
        if title_match:
            title = " ".join(title_match.group(1).split())[:200]
            if title:
                found.append(
                    ResourceRef(
                        ResourceKind.CARD,
                        title,
                        "qq-card",
                    )
                )

    unique: list[ResourceRef] = []
    seen: set[tuple[ResourceKind, str]] = set()
    for ref in found:
        if ref.identity not in seen:
            seen.add(ref.identity)
            unique.append(ref)
    return unique
