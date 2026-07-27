from dataclasses import dataclass, field
from enum import Enum


class ResourceKind(str, Enum):
    VIDEO = "video"
    ARTICLE = "article"
    DYNAMIC = "dynamic"
    LIVE = "live"
    SHORT = "short"
    CARD = "card"

    @property
    def label(self) -> str:
        return {
            ResourceKind.VIDEO: "视频",
            ResourceKind.ARTICLE: "专栏",
            ResourceKind.DYNAMIC: "动态",
            ResourceKind.LIVE: "直播",
            ResourceKind.SHORT: "短链接",
            ResourceKind.CARD: "卡片",
        }[self]


@dataclass(frozen=True, slots=True)
class ResourceRef:
    kind: ResourceKind
    resource_id: str
    url: str

    @property
    def identity(self) -> tuple[ResourceKind, str]:
        return self.kind, self.resource_id


@dataclass(frozen=True, slots=True)
class ContentBlock:
    kind: str
    value: str


@dataclass(frozen=True, slots=True)
class Comment:
    author: str
    message: str
    likes: int = 0
    replies: list["Comment"] = field(default_factory=list)


@dataclass(slots=True)
class ParsedResource:
    ref: ResourceRef
    title: str
    author: str = ""
    published_at: str = ""
    description: str = ""
    cover_url: str = ""
    stats: list[tuple[str, str]] = field(default_factory=list)
    blocks: list[ContentBlock] = field(default_factory=list)
    image_urls: list[str] = field(default_factory=list)
    comments: list[Comment] = field(default_factory=list)
    duration_seconds: int | None = None
    video_cid: int | None = None

    @property
    def canonical_url(self) -> str:
        return self.ref.url


@dataclass(frozen=True, slots=True)
class DownloadedMedia:
    data: bytes
    file_name: str


@dataclass(frozen=True, slots=True)
class DownloadDecision:
    media: DownloadedMedia | None = None
    notice: str = ""
