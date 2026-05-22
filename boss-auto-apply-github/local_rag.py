"""Lightweight local RAG for BOSS AI replies.

No external vector DB is required. The goal is to add a few high-signal
resume/interview knowledge chunks into each LLM prompt.
"""
from __future__ import annotations

import os
import re
from functools import lru_cache
from pathlib import Path


BASE_DIR = Path(__file__).parent
DOCS_DIR = BASE_DIR / "docs"
MAX_DOC_CHARS = int(os.environ.get("BOSS_RAG_MAX_DOC_CHARS", "240000") or "240000")

STATIC_CHUNKS = [
    (
        "profile:positioning",
        "定位：你的姓名，3-5年产品经验，深圳求职。主方向是产品经理（移动端/Web/B端系统）、用户增长、数据分析。"
        "重点能讲C端/B端产品全链路、用户增长体系、数据分析驱动决策。",
    ),
    (
        "project:main",
        "某互联网公司（2021-2025，产品经理）：从0-1搭建了ToC小程序和Web端产品，同时负责ToB系统设计。"
        "主导用户增长，熟悉信息流广告、媒介投放、私域运营。"
        "搭建数据分析平台，提升核心转化指标。",
    ),
    (
        "project:previous",
        "之前工作经历（2020，产品策划）：参与平台产品迭代，"
        "负责Web端页面优化、数据看板、需求推进。",
    ),
    (
        "rag:talking_points",
        "核心竞争力：产品规划/PRD/原型设计、用户增长体系（AARRR）、数据分析驱动决策、跨部门协作与团队管理经验。\n"
        "请根据你自己的实际情况补充。",
    ),
]


def _tokenize(text: str) -> set[str]:
    lowered = (text or "").lower()
    latin = re.findall(r"[a-z0-9+#.]{2,}", lowered)
    chinese_terms = re.findall(
        r"产品|增长|用户|投放|裂变|转化|留存|变现|ROI|私域|社群|KOL|KOC|媒介|数据分析|AARRR|"
        r"B端|C端|PRD|需求分析|竞品|原型|项目管理|团队管理|运营|营销|广告|SEM|信息流|搜索|"
        r"AB测试|漏斗|DAU|MAU|GMV|获客|激活|复购|推荐算法|商业化",
        lowered,
    )
    chars = re.findall(r"[\u4e00-\u9fff]{2,4}", text or "")
    return set(latin + chinese_terms + chars)


def _split_markdown(path: Path, text: str) -> list[tuple[str, str]]:
    chunks: list[tuple[str, str]] = []
    current_title = path.name
    current: list[str] = []

    def flush() -> None:
        if not current:
            return
        body = "\n".join(current).strip()
        if len(body) >= 80:
            chunks.append((f"{path.name}:{current_title}", body[:1200]))

    for raw_line in text.splitlines():
        line = raw_line.rstrip()
        if line.startswith("#"):
            flush()
            current = []
            current_title = line.strip("# ").strip() or path.name
            continue
        current.append(line)
        if sum(len(x) for x in current) > 1100:
            flush()
            current = []
    flush()
    return chunks


@lru_cache(maxsize=1)
def _load_chunks() -> list[tuple[str, str, set[str]]]:
    chunks: list[tuple[str, str]] = list(STATIC_CHUNKS)
    if DOCS_DIR.exists():
        for path in sorted(DOCS_DIR.glob("*.md")):
            try:
                text = path.read_text(encoding="utf-8", errors="ignore")[:MAX_DOC_CHARS]
            except Exception:
                continue
            chunks.extend(_split_markdown(path, text))
    return [(source, body, _tokenize(f"{source}\n{body}")) for source, body in chunks]


def retrieve_context(intent: str, messages: Optional[list], job_info: Optional[dict], limit: int = 5) -> str:
    """Return compact RAG context for the LLM prompt."""
    if os.environ.get("BOSS_RAG_ENABLE", "1") != "1":
        return ""

    job_info = job_info or {}
    query_parts = [
        intent or "",
        str(job_info.get("title", "")),
        str(job_info.get("company", "")),
        str(job_info.get("salary", "")),
        " ".join(job_info.get("tags", []) or []),
        str(job_info.get("jd", ""))[:1200],
    ]
    for msg in (messages or [])[-8:]:
        query_parts.append(str(msg.get("text", "")))
    query = "\n".join(query_parts)
    query_tokens = _tokenize(query)
    if not query_tokens:
        return ""

    ranked = []
    for source, body, tokens in _load_chunks():
        overlap = query_tokens & tokens
        if not overlap:
            continue
        score = len(overlap)
        if intent == "greeting" and source.startswith(("project:", "profile:")):
            score += 2
        if any(word in query.lower() for word in ("增长", "投放", "用户", "产品", "数据", "裂变", "转化")) and "growth" in source.lower():
            score += 4
        ranked.append((score, source, body))

    ranked.sort(key=lambda item: item[0], reverse=True)
    selected = ranked[:limit]
    if not selected:
        selected = [(1, source, body) for source, body, _ in _load_chunks()[:3]]

    lines = []
    for _, source, body in selected:
        compact = re.sub(r"\n{3,}", "\n\n", body).strip()
        lines.append(f"- 来源 {source}:\n{compact[:700]}")
    return "\n".join(lines)

