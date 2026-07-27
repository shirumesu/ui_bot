import hashlib
import json
import re
import time
import unicodedata
from datetime import datetime, timedelta, timezone
from html import unescape
from json import JSONDecodeError
from pathlib import PurePath
from typing import Any
from urllib.parse import urlencode, urlsplit

from httpx import AsyncClient, HTTPError
from typing_extensions import Self

from .config import Config
from .extractor import discover_resources
from .models import (
    Comment,
    ContentBlock,
    DownloadDecision,
    DownloadedMedia,
    ParsedResource,
    ResourceKind,
    ResourceRef,
)

API_VIEW = "https://api.bilibili.com/x/web-interface/view"
API_PLAY_URL = "https://api.bilibili.com/x/player/playurl"
API_ARTICLE_INFO = "https://api.bilibili.com/x/article/viewinfo"
API_REPLY_MAIN = "https://api.bilibili.com/x/v2/reply/main"
API_NAV = "https://api.bilibili.com/x/web-interface/nav"
API_SEARCH_TYPE = "https://api.bilibili.com/x/web-interface/wbi/search/type"
API_LIVE_ROOM = "https://api.live.bilibili.com/room/v1/Room/get_info"
API_LIVE_ANCHOR = (
    "https://api.live.bilibili.com/live_user/v1/UserInfo/get_anchor_in_room"
)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/125.0.0.0 Safari/537.36"
    ),
    "Referer": "https://www.bilibili.com/",
}
_CHINA_TZ = timezone(timedelta(hours=8))
_YI = 100_000_000
_WAN = 10_000
_KIB = 1024
_DYNAMIC_TITLE_LENGTH = 42
_WBI_MIXIN_KEY_TABLE = (
    46,
    47,
    18,
    2,
    53,
    8,
    23,
    32,
    15,
    50,
    10,
    31,
    58,
    3,
    45,
    35,
    27,
    43,
    5,
    49,
    33,
    9,
    42,
    19,
    29,
    28,
    14,
    39,
    12,
    38,
    41,
    13,
    37,
    48,
    7,
    16,
    24,
    55,
    40,
    61,
    26,
    17,
    0,
    1,
    60,
    51,
    30,
    4,
    22,
    25,
    54,
    21,
    56,
    59,
    6,
    63,
    57,
    62,
    11,
    36,
    20,
    34,
    44,
    52,
)


class BilibiliError(RuntimeError):
    pass


def normalize_url(url: str) -> str:
    if url.startswith("//"):
        return f"https:{url}"
    if url.startswith("http://"):
        return f"https://{url[7:]}"
    return url


def format_number(value: Any) -> str:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return "0"
    if number >= _YI:
        return f"{number / _YI:.1f}亿"
    if number >= _WAN:
        return f"{number / _WAN:.1f}万"
    return str(number)


def format_size(size: int) -> str:
    if size >= _KIB * _KIB:
        return f"{size / _KIB / _KIB:.1f} MB"
    if size >= _KIB:
        return f"{size / _KIB:.1f} KB"
    return f"{size} B"


def format_duration(seconds: int) -> str:
    minutes, second = divmod(max(seconds, 0), 60)
    hours, minute = divmod(minutes, 60)
    if hours:
        return f"{hours}:{minute:02d}:{second:02d}"
    return f"{minute}:{second:02d}"


def _timestamp_text(value: Any) -> str:
    try:
        timestamp = int(value)
    except (TypeError, ValueError):
        return ""
    return datetime.fromtimestamp(timestamp, _CHINA_TZ).strftime("%Y-%m-%d %H:%M")


def _clean_html(value: str) -> str:
    value = re.sub(r"<br\s*/?>", "\n", value, flags=re.IGNORECASE)
    value = re.sub(r"<[^>]+>", "", value)
    return unescape(value).strip()


def _file_stem_from_url(url: str) -> str:
    return urlsplit(url).path.rsplit("/", 1)[-1].split(".", 1)[0]


def sign_wbi_params(
    params: dict[str, Any],
    img_key: str,
    sub_key: str,
    wts: int,
) -> dict[str, Any]:
    source = img_key + sub_key
    try:
        mixin_key = "".join(source[index] for index in _WBI_MIXIN_KEY_TABLE)[:32]
    except IndexError as error:
        raise BilibiliError("B站 WBI 密钥格式异常") from error  # noqa: TRY003
    signed = {
        key: "".join(char for char in str(value) if char not in "!'()*")
        for key, value in params.items()
    }
    signed["wts"] = str(wts)
    query = urlencode(sorted(signed.items()))
    signed["w_rid"] = hashlib.md5(
        f"{query}{mixin_key}".encode(),
    ).hexdigest()
    return signed


def normalize_title(value: str) -> str:
    clean = _clean_html(value)
    return "".join(unicodedata.normalize("NFKC", clean).casefold().split())


def _unique_urls(urls: list[str]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for raw_url in urls:
        if not raw_url:
            continue
        url = normalize_url(raw_url)
        if url not in seen:
            seen.add(url)
            result.append(url)
    return result


def _trim_text(value: str, limit: int) -> str:
    value = value.strip()
    if len(value) <= limit:
        return value
    return f"{value[:limit].rstrip()}…"


def parse_hot_comments(
    data: dict[str, Any],
    max_comments: int,
    max_replies: int,
) -> list[Comment]:
    comments: list[Comment] = []
    for item in (data.get("replies") or [])[: max(max_comments, 0)]:
        if not isinstance(item, dict):
            continue
        member = item.get("member") or {}
        content = item.get("content") or {}
        message = _trim_text(str(content.get("message") or ""), 400)
        if not message:
            continue
        replies: list[Comment] = []
        for reply in (item.get("replies") or [])[: max(max_replies, 0)]:
            if not isinstance(reply, dict):
                continue
            reply_member = reply.get("member") or {}
            reply_content = reply.get("content") or {}
            reply_message = _trim_text(
                str(reply_content.get("message") or ""),
                220,
            )
            if reply_message:
                replies.append(
                    Comment(
                        author=str(reply_member.get("uname") or "未知用户"),
                        message=reply_message,
                        likes=int(reply.get("like") or 0),
                    )
                )
        comments.append(
            Comment(
                author=str(member.get("uname") or "未知用户"),
                message=message,
                likes=int(item.get("like") or 0),
                replies=replies,
            )
        )
    return comments


def _module_value(modules: list[dict[str, Any]], key: str) -> dict[str, Any]:
    for module in modules:
        value = module.get(key)
        if isinstance(value, dict):
            return value
    return {}


def _node_text(node: Any) -> str:
    if not isinstance(node, dict):
        return ""
    for parent, key in (
        ("word", "words"),
        ("rich", "text"),
        ("rich", "orig_text"),
        ("formula", "latex"),
        ("user", "name"),
        ("emoji", "text"),
    ):
        value = node.get(parent)
        if isinstance(value, dict) and value.get(key):
            return str(value[key])
    return ""


def _nodes_text(value: Any) -> str:
    if isinstance(value, list):
        return "".join(_nodes_text(child) for child in value)
    if not isinstance(value, dict):
        return ""
    direct = _node_text(value)
    if direct:
        return direct
    if isinstance(value.get("nodes"), list):
        return "".join(_node_text(node) for node in value["nodes"])
    return "".join(
        _nodes_text(child)
        for key, child in value.items()
        if key not in {"format", "style", "color", "dark_color"}
    )


def _content_from_paragraphs(  # noqa: C901 - paragraph variants are data-driven
    paragraphs: list[dict[str, Any]],
) -> tuple[list[ContentBlock], list[str]]:
    blocks: list[ContentBlock] = []
    images: list[str] = []
    for paragraph in paragraphs:
        pic = paragraph.get("pic")
        if isinstance(pic, dict):
            for item in pic.get("pics") or []:
                if isinstance(item, dict) and item.get("url"):
                    url = normalize_url(str(item["url"]))
                    images.append(url)
                    blocks.append(ContentBlock("image", url))
            continue

        heading = paragraph.get("heading")
        if isinstance(heading, dict):
            text = _nodes_text(heading).strip()
            if text:
                blocks.append(ContentBlock("heading", text))
            continue

        code = paragraph.get("code")
        if isinstance(code, dict):
            text = str(code.get("content") or code.get("code") or "").strip()
            if text:
                blocks.append(ContentBlock("code", text))
            continue

        text = _nodes_text(paragraph.get("text")).strip()
        if not text:
            text = _nodes_text(paragraph.get("blockquote")).strip()
        if not text:
            text = _nodes_text(paragraph.get("list")).strip()
        if text:
            blocks.append(ContentBlock("text", text))
    return blocks, images


def extract_initial_state(page: str) -> dict[str, Any]:
    marker = "__INITIAL_STATE__="
    start = page.find(marker)
    if start < 0:
        raise BilibiliError("页面中没有可解析的初始数据")
    try:
        value, _ = json.JSONDecoder().raw_decode(page[start + len(marker) :].lstrip())
    except JSONDecodeError as error:
        raise BilibiliError("B站页面数据格式已变化") from error
    if not isinstance(value, dict):
        raise BilibiliError("B站页面数据不是对象")
    return value


class BilibiliClient:
    def __init__(self, config: Config) -> None:
        self.config = config
        self._client = AsyncClient(
            headers=HEADERS,
            follow_redirects=True,
            timeout=20,
        )
        self._page_cache: dict[str, str] = {}
        self._wbi_keys: tuple[str, str] | None = None

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_args: object) -> None:
        await self._client.aclose()

    async def _get_json(
        self,
        url: str,
        *,
        params: dict[str, Any],
        referer: str | None = None,
        allowed_codes: set[int] | None = None,
    ) -> dict[str, Any]:
        headers = {"Referer": referer} if referer else None
        try:
            response = await self._client.get(url, params=params, headers=headers)
            response.raise_for_status()
            payload = response.json()
        except (HTTPError, JSONDecodeError, ValueError) as error:
            raise BilibiliError("请求 B站接口失败") from error  # noqa: TRY003
        if payload.get("code") not in (allowed_codes or {0}):
            message = payload.get("message") or "未知错误"
            raise BilibiliError(f"B站接口返回错误：{message}")
        data = payload.get("data")
        if not isinstance(data, dict):
            raise BilibiliError("B站接口没有返回内容")
        return data

    async def _get_page(self, url: str) -> tuple[str, str]:
        if url in self._page_cache:
            return url, self._page_cache[url]
        try:
            response = await self._client.get(url)
            response.raise_for_status()
        except HTTPError as error:
            raise BilibiliError("B站页面访问失败") from error
        final_url = str(response.url)
        self._page_cache[url] = response.text
        self._page_cache[final_url] = response.text
        return final_url, response.text

    async def resolve(self, ref: ResourceRef) -> ResourceRef:
        if ref.kind is ResourceKind.CARD:
            return await self._search_card_by_title(ref.resource_id)
        if ref.kind not in {ResourceKind.SHORT, ResourceKind.ARTICLE}:
            return ref
        final_url, _ = await self._get_page(ref.url)
        resolved = discover_resources(final_url)
        if resolved:
            return resolved[0]
        if ref.kind is ResourceKind.ARTICLE:
            return ref
        raise BilibiliError("短链接没有指向支持的 B站内容")  # noqa: TRY003

    async def _get_wbi_keys(self) -> tuple[str, str]:
        if self._wbi_keys:
            return self._wbi_keys
        data = await self._get_json(
            API_NAV,
            params={},
            referer="https://www.bilibili.com/",
            allowed_codes={-101, 0},
        )
        wbi_img = data.get("wbi_img") or {}
        img_key = _file_stem_from_url(str(wbi_img.get("img_url") or ""))
        sub_key = _file_stem_from_url(str(wbi_img.get("sub_url") or ""))
        if not img_key or not sub_key:
            raise BilibiliError("未获取到 B站搜索密钥")  # noqa: TRY003
        self._wbi_keys = img_key, sub_key
        return self._wbi_keys

    async def _search_card_by_title(self, title: str) -> ResourceRef:
        img_key, sub_key = await self._get_wbi_keys()
        expected = normalize_title(title)
        for search_type, kind in (
            ("video", ResourceKind.VIDEO),
            ("article", ResourceKind.ARTICLE),
            ("live_room", ResourceKind.LIVE),
        ):
            params = sign_wbi_params(
                {
                    "search_type": search_type,
                    "keyword": title,
                    "page": 1,
                    "page_size": 10,
                },
                img_key,
                sub_key,
                int(time.time()),
            )
            try:
                data = await self._get_json(
                    API_SEARCH_TYPE,
                    params=params,
                    referer="https://search.bilibili.com/",
                )
            except BilibiliError:
                continue
            for item in data.get("result") or []:
                if not isinstance(item, dict):
                    continue
                if normalize_title(str(item.get("title") or "")) != expected:
                    continue
                if ref := self._search_result_ref(item, kind):
                    return ref
        raise BilibiliError(  # noqa: TRY003
            "未找到与卡片标题完全匹配的 B站内容"
        )

    @staticmethod
    def _search_result_ref(
        item: dict[str, Any],
        kind: ResourceKind,
    ) -> ResourceRef | None:
        if kind is ResourceKind.VIDEO:
            bvid = str(item.get("bvid") or "")
            if bvid:
                return ResourceRef(
                    kind,
                    bvid,
                    f"https://www.bilibili.com/video/{bvid}",
                )
        elif kind is ResourceKind.ARTICLE:
            article_id = str(item.get("id") or "")
            if article_id:
                return ResourceRef(
                    kind,
                    article_id,
                    f"https://www.bilibili.com/read/cv{article_id}",
                )
        elif kind is ResourceKind.LIVE:
            room_id = str(item.get("roomid") or item.get("id") or "")
            if room_id:
                return ResourceRef(
                    kind,
                    room_id,
                    f"https://live.bilibili.com/{room_id}",
                )
        return None

    async def fetch(self, ref: ResourceRef) -> ParsedResource:
        if ref.kind is ResourceKind.VIDEO:
            return await self._fetch_video(ref)
        if ref.kind is ResourceKind.LIVE:
            return await self._fetch_live(ref)
        if ref.kind is ResourceKind.DYNAMIC:
            return await self._fetch_opus(ref)
        if ref.kind is ResourceKind.ARTICLE:
            return await self._fetch_article(ref)
        raise BilibiliError("不支持该 B站内容")  # noqa: TRY003

    async def _fetch_hot_comments(
        self,
        comment_type: int,
        oid: str | int,
        referer: str,
    ) -> list[Comment]:
        if not comment_type or not oid:
            return []
        try:
            data = await self._get_json(
                API_REPLY_MAIN,
                params={
                    "type": comment_type,
                    "oid": oid,
                    "mode": 3,
                    "next": 0,
                    "ps": max(self.config.bilibili_parser_hot_comments, 1),
                },
                referer=referer,
            )
        except BilibiliError:
            return []
        return parse_hot_comments(
            data,
            self.config.bilibili_parser_hot_comments,
            self.config.bilibili_parser_comment_replies,
        )

    async def _fetch_video(self, ref: ResourceRef) -> ParsedResource:
        key = "bvid" if ref.resource_id.lower().startswith("bv") else "aid"
        value = (
            ref.resource_id
            if key == "bvid"
            else ref.resource_id.lower().removeprefix("av")
        )
        video = await self._get_json(
            API_VIEW,
            params={key: value},
            referer=ref.url,
        )
        owner = video.get("owner") or {}
        stat = video.get("stat") or {}
        pages = video.get("pages") or []
        stats = [
            ("播放", format_number(stat.get("view"))),
            ("点赞", format_number(stat.get("like"))),
            ("投币", format_number(stat.get("coin"))),
            ("收藏", format_number(stat.get("favorite"))),
            ("弹幕", format_number(stat.get("danmaku"))),
        ]
        if len(pages) > 1:
            stats.append(("分P", str(len(pages))))
        description = str(video.get("desc") or "").strip()
        bvid = str(video.get("bvid") or ref.resource_id)
        canonical_ref = ResourceRef(
            ResourceKind.VIDEO,
            bvid,
            f"https://www.bilibili.com/video/{bvid}",
        )
        comments = await self._fetch_hot_comments(
            1,
            int(video.get("aid") or 0),
            canonical_ref.url,
        )
        return ParsedResource(
            ref=canonical_ref,
            title=str(video.get("title") or "未命名视频"),
            author=str(owner.get("name") or ""),
            published_at=_timestamp_text(video.get("pubdate")),
            description=description,
            cover_url=normalize_url(str(video.get("pic") or "")),
            stats=stats,
            blocks=[ContentBlock("text", description)] if description else [],
            image_urls=[normalize_url(str(video.get("pic") or ""))],
            comments=comments,
            duration_seconds=int(video.get("duration") or 0),
            video_cid=int(video.get("cid") or 0) or None,
        )

    async def _fetch_live(self, ref: ResourceRef) -> ParsedResource:
        room = await self._get_json(
            API_LIVE_ROOM,
            params={"id": ref.resource_id},
            referer=ref.url,
        )
        anchor_name = ""
        try:
            anchor = await self._get_json(
                API_LIVE_ANCHOR,
                params={"roomid": ref.resource_id},
                referer=ref.url,
            )
            anchor_name = str((anchor.get("info") or {}).get("uname") or "")
        except BilibiliError:
            pass

        room_id = str(room.get("room_id") or ref.resource_id)
        status = {0: "未开播", 1: "直播中", 2: "轮播中"}.get(
            int(room.get("live_status") or 0),
            "状态未知",
        )
        area = " · ".join(
            part
            for part in (
                str(room.get("parent_area_name") or ""),
                str(room.get("area_name") or ""),
            )
            if part
        )
        description = _clean_html(str(room.get("description") or ""))
        cover = normalize_url(str(room.get("keyframe") or room.get("user_cover") or ""))
        return ParsedResource(
            ref=ResourceRef(
                ResourceKind.LIVE,
                room_id,
                f"https://live.bilibili.com/{room_id}",
            ),
            title=str(room.get("title") or "未命名直播间"),
            author=anchor_name,
            description=description,
            cover_url=cover,
            stats=[
                ("状态", status),
                ("人气", format_number(room.get("online"))),
                ("分区", area or "未知"),
                ("房间号", room_id),
            ],
            blocks=[ContentBlock("text", description)] if description else [],
            image_urls=[cover] if cover else [],
        )

    async def _fetch_opus(  # noqa: C901, PLR0915 - handles Bilibili module shapes
        self,
        ref: ResourceRef,
    ) -> ParsedResource:
        _, page = await self._get_page(ref.url)
        state = extract_initial_state(page)
        detail = state.get("detail")
        if not isinstance(detail, dict):
            raise BilibiliError("动态内容不存在或不可见")
        raw_modules = detail.get("modules") or []
        modules = (
            [item for item in raw_modules if isinstance(item, dict)]
            if isinstance(raw_modules, list)
            else [raw_modules]
        )

        title_module = _module_value(modules, "module_title")
        author_module = _module_value(modules, "module_author")
        stat_module = _module_value(modules, "module_stat")
        content_module = _module_value(modules, "module_content")
        top_module = _module_value(modules, "module_top")

        title = str(title_module.get("text") or "").strip()
        basic = detail.get("basic") or {}
        if not title:
            title = str(basic.get("title") or "").removesuffix(" - 哔哩哔哩").strip()

        blocks: list[ContentBlock] = []
        images: list[str] = []
        paragraphs = content_module.get("paragraphs") or []
        if isinstance(paragraphs, list):
            blocks, images = _content_from_paragraphs(
                [item for item in paragraphs if isinstance(item, dict)]
            )

        top_display = top_module.get("display") or {}
        top_album = top_display.get("album") or {}
        top_pics = [
            normalize_url(str(item.get("url") or ""))
            for item in top_album.get("pics") or []
            if isinstance(item, dict) and item.get("url")
        ]

        for module in modules:
            dynamic = module.get("module_dynamic")
            if not isinstance(dynamic, dict):
                continue
            desc = dynamic.get("desc") or {}
            desc_text = str(desc.get("text") or "").strip()
            if desc_text and not blocks:
                blocks.append(ContentBlock("text", desc_text))
            major = dynamic.get("major") or {}
            draw = major.get("draw") or {}
            for item in draw.get("items") or []:
                if isinstance(item, dict) and item.get("src"):
                    url = normalize_url(str(item["src"]))
                    images.append(url)
                    blocks.append(ContentBlock("image", url))

        if not title:
            first_text = next(
                (block.value for block in blocks if block.kind in {"heading", "text"}),
                "B站动态",
            )
            title = first_text[:_DYNAMIC_TITLE_LENGTH] + (
                "…" if len(first_text) > _DYNAMIC_TITLE_LENGTH else ""
            )

        stats: list[tuple[str, str]] = []
        for key, label in (
            ("like", "点赞"),
            ("comment", "评论"),
            ("forward", "转发"),
            ("favorite", "收藏"),
        ):
            item = stat_module.get(key)
            if isinstance(item, dict):
                stats.append((label, format_number(item.get("count"))))

        is_article = bool(title_module) or bool(basic.get("article_type"))
        kind = ResourceKind.ARTICLE if is_article else ResourceKind.DYNAMIC
        detail_id = str(detail.get("id_str") or ref.resource_id)
        image_urls = _unique_urls([*top_pics, *images])
        description = "\n".join(
            block.value for block in blocks if block.kind in {"heading", "text"}
        )
        comment_type = int(basic.get("comment_type") or 0)
        comment_oid = str(
            basic.get("comment_id_str") or basic.get("rid_str") or detail_id
        )
        comments = await self._fetch_hot_comments(
            comment_type,
            comment_oid,
            f"https://www.bilibili.com/opus/{detail_id}",
        )
        return ParsedResource(
            ref=ResourceRef(
                kind,
                detail_id,
                f"https://www.bilibili.com/opus/{detail_id}",
            ),
            title=title,
            author=str(author_module.get("name") or ""),
            published_at=str(
                author_module.get("pub_time")
                or _timestamp_text(author_module.get("pub_ts"))
            ),
            description=description,
            cover_url=top_pics[0] if top_pics else (images[0] if images else ""),
            stats=stats,
            blocks=blocks,
            image_urls=image_urls,
            comments=comments,
        )

    async def _fetch_article(self, ref: ResourceRef) -> ParsedResource:
        try:
            _, page = await self._get_page(ref.url)
            if "__INITIAL_STATE__=" in page:
                return await self._fetch_opus(ref)
        except BilibiliError:
            page = ""

        info = await self._get_json(
            API_ARTICLE_INFO,
            params={"id": ref.resource_id},
            referer=ref.url,
        )
        images = _unique_urls(
            [
                *[str(url) for url in info.get("origin_image_urls") or []],
                *[str(url) for url in info.get("image_urls") or []],
            ]
        )
        description = ""
        if page:
            match = re.search(
                r'<meta[^>]+(?:name|property)="(?:description|og:description)"'
                r'[^>]+content="([^"]*)"',
                page,
                flags=re.IGNORECASE,
            )
            if match:
                description = unescape(match.group(1)).strip()
        stats_data = info.get("stats") or {}
        comments = await self._fetch_hot_comments(12, ref.resource_id, ref.url)
        return ParsedResource(
            ref=ref,
            title=str(info.get("title") or f"专栏 cv{ref.resource_id}"),
            author=str(info.get("author_name") or ""),
            published_at=_timestamp_text(info.get("publish_time")),
            description=description,
            cover_url=images[0] if images else "",
            stats=[
                ("阅读", format_number(stats_data.get("view"))),
                ("点赞", format_number(stats_data.get("like"))),
                ("收藏", format_number(stats_data.get("favorite"))),
                ("评论", format_number(stats_data.get("reply"))),
            ],
            blocks=[ContentBlock("text", description)] if description else [],
            image_urls=images,
            comments=comments,
        )

    async def download_image(
        self,
        url: str,
        max_bytes: int,
    ) -> tuple[bytes, str] | None:
        if not url:
            return None
        try:
            async with self._client.stream(
                "GET",
                normalize_url(url),
                headers={"Referer": "https://www.bilibili.com/"},
            ) as response:
                response.raise_for_status()
                advertised = int(response.headers.get("content-length") or 0)
                if advertised > max_bytes:
                    return None
                data = bytearray()
                async for chunk in response.aiter_bytes():
                    data.extend(chunk)
                    if len(data) > max_bytes:
                        return None
                content_type = response.headers.get("content-type", "image/jpeg")
                return bytes(data), content_type.split(";", 1)[0]
        except (HTTPError, ValueError):
            return None

    async def download_video(  # noqa: C901, PLR0911 - each return is a user notice
        self,
        resource: ParsedResource,
    ) -> DownloadDecision:
        duration = resource.duration_seconds or 0
        duration_limit = self.config.bilibili_parser_video_max_duration
        size_limit = self.config.bilibili_parser_video_max_bytes
        if duration > duration_limit:
            return DownloadDecision(
                notice=(
                    f"视频时长 {format_duration(duration)}，超过 "
                    f"{format_duration(duration_limit)} 的下载阈值，已跳过上传"
                )
            )
        if not resource.video_cid:
            return DownloadDecision(notice="未获取到视频分P信息，已跳过上传")

        key = "bvid" if resource.ref.resource_id.lower().startswith("bv") else "avid"
        value = resource.ref.resource_id
        if key == "avid":
            value = value.lower().removeprefix("av")
        play = await self._get_json(
            API_PLAY_URL,
            params={
                key: value,
                "cid": resource.video_cid,
                "qn": 64,
                "fnval": 1,
                "fourk": 0,
            },
            referer=resource.canonical_url,
        )
        segments = play.get("durl") or []
        if len(segments) != 1 or not isinstance(segments[0], dict):
            return DownloadDecision(notice="该视频需要分段或音视频合流，已跳过上传")
        segment = segments[0]
        advertised = int(segment.get("size") or 0)
        if advertised > size_limit:
            return DownloadDecision(
                notice=(
                    f"视频文件约 {format_size(advertised)}，超过 "
                    f"{format_size(size_limit)} 的下载大小阈值，已中断"
                )
            )

        url = str(segment.get("url") or "")
        if not url:
            return DownloadDecision(notice="未获取到可下载的视频地址")
        try:
            async with self._client.stream(
                "GET",
                url,
                headers={"Referer": resource.canonical_url},
            ) as response:
                response.raise_for_status()
                response_size = int(response.headers.get("content-length") or 0)
                if response_size > size_limit:
                    return DownloadDecision(
                        notice=(
                            f"视频文件约 {format_size(response_size)}，超过 "
                            f"{format_size(size_limit)} 的下载大小阈值，已中断"
                        )
                    )
                data = bytearray()
                async for chunk in response.aiter_bytes():
                    data.extend(chunk)
                    if len(data) > size_limit:
                        return DownloadDecision(
                            notice=(
                                f"视频下载超过 {format_size(size_limit)}，"
                                "已达到大小阈值并中断"
                            )
                        )
        except (HTTPError, ValueError) as error:
            raise BilibiliError("视频下载失败") from error

        safe_title = re.sub(r'[\\/:*?"<>|\r\n]+', "_", resource.title).strip(" ._")
        suffix = PurePath(urlsplit(url).path).suffix.lower()
        if suffix not in {".mp4", ".mov", ".flv"}:
            suffix = ".mp4"
        file_name = f"{safe_title[:50] or resource.ref.resource_id}{suffix}"
        return DownloadDecision(
            media=DownloadedMedia(bytes(data), file_name),
        )
