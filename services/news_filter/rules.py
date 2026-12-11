"""新闻过滤规则函数：quality 检查、评分、低价值判定。

依赖 keywords.py，不依赖 config 和 IO。
"""
from __future__ import annotations

import hashlib
import html
import re
import string
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from services.news_filter.keywords import (
    COMMODITY_COMMENTARY_SOURCE_TERMS,
    COMMODITY_COMMENTARY_TERMS,
    COMPANY_MARKET_RELEVANT_TERMS,
    COMPANY_SPECIFIC_STRONG_TERMS,
    COMPANY_SPECIFIC_TERMS,
    FED_LOW_INFORMATION_TERMS,
    FED_STRONG_TERMS,
    FOREIGN_MACRO_EXCLUSION_TERMS,
    FOREIGN_MACRO_STRICT_EXCLUSION_TERMS,
    HOUSING_CREDIT_DIRECT_MARKET_TERMS,
    HOUSING_CREDIT_SOURCE_TERMS,
    HOUSING_CREDIT_TERMS,
    IGNORED_TEXT_KEYS,
    LOCAL_MIDDLE_EAST_EVENT_TERMS,
    LOCAL_MIDDLE_EAST_REPORT_TERMS,
    LOW_VALUE_SKIP_TERMS,
    MARKET_TRANSMISSION_TERMS,
    MIDDLE_EAST_CONTEXT_TERMS,
    MIDDLE_EAST_CORE_TERMS,
    MIDDLE_EAST_EVENT_TERMS,
    MIDDLE_EAST_REGION_TERMS,
    PUSH_THRESHOLD,
    QUALITY_SKIP_TERMS,
    QUALITY_SKIP_TYPES,
    SANCTION_CONTEXT_TERMS,
    SCORE_GROUPS,
    TRUMP_LOW_VALUE_CONTACT_TERMS,
    TRUMP_LOW_VALUE_RUSSIA_TERMS,
    TRUMP_LOW_VALUE_TERMS,
    TRUMP_MARKET_OR_POLICY_TERMS,
    US_MACRO_CONTEXT_TERMS,
    US_SPECIFIC_MACRO_TERMS,
)


@dataclass(frozen=True)
class OptimizedEvaluation:
    timestamp: str
    kind: str
    text: str
    score: int
    reasons: list[str]
    decision: str
    skip_reason: str
    dedupe_key: str
    matched_keywords: list[str]
    metadata: dict[str, Any]

    def as_dict(self) -> dict[str, Any]:
        return {
            "timestamp": self.timestamp,
            "kind": self.kind,
            "text": self.text,
            "score": self.score,
            "final_score": self.score,
            "reasons": self.reasons,
            "decision": self.decision,
            "skip_reason": self.skip_reason,
            "dedupe_key": self.dedupe_key,
            "matched_keywords": self.matched_keywords,
            "hit_type": "optimized_filter_hit" if self.decision == "push" else "pure_noise",
            "reason_type": "optimized_filter_hit" if self.decision == "push" else "pure_noise",
            "metadata": self.metadata,
            "fields": {"body": self.text, "title": "", "meta": self.kind},
        }


# ---------------------------------------------------------------------------
# 文本工具
# ---------------------------------------------------------------------------

def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def clean_news_text(text: str) -> str:
    unescaped = html.unescape(text)
    without_tags = re.sub(r"<[^>]+>", " ", unescaped)
    return " ".join(without_tags.split())


def dedupe_parts(parts: list[str]) -> list[str]:
    seen: set[str] = set()
    output: list[str] = []
    for part in parts:
        compact = " ".join(part.split())
        if not compact or compact in seen:
            continue
        seen.add(compact)
        output.append(compact)
    return output


def iter_string_fields(value: Any) -> list[str]:
    strings: list[str] = []
    if isinstance(value, str):
        text = value.strip()
        if text:
            strings.append(text)
    elif isinstance(value, dict):
        for key, item in value.items():
            if str(key) in IGNORED_TEXT_KEYS:
                continue
            strings.extend(iter_string_fields(item))
    elif isinstance(value, list):
        for item in value:
            strings.extend(iter_string_fields(item))
    return strings


def extract_news_text(msg: dict[str, Any]) -> str:
    data = msg.get("data")
    preferred: list[str] = []
    for key in ("title", "content", "vip_title", "vip_desc"):
        value = msg.get(key)
        if isinstance(value, str) and value.strip():
            preferred.append(value.strip())
    if isinstance(data, dict):
        for key in ("title", "content", "vip_title", "vip_desc"):
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                preferred.append(value.strip())
    if preferred:
        return clean_news_text(" ".join(dedupe_parts(preferred)))
    return clean_news_text(" ".join(dedupe_parts(iter_string_fields(msg))))


def extract_metadata(msg: dict[str, Any]) -> dict[str, Any]:
    data = msg.get("data") if isinstance(msg.get("data"), dict) else {}
    return {
        "type": msg.get("type"),
        "channel": msg.get("channel"),
        "category": msg.get("category") or data.get("category"),
        "source": msg.get("source") or data.get("source"),
        "event": msg.get("event"),
        "action": msg.get("action"),
        "important": msg.get("important"),
        "id": msg.get("id"),
        "time": msg.get("time"),
    }


def message_kind(msg: dict[str, Any]) -> str:
    metadata = extract_metadata(msg)
    parts = [
        str(metadata.get("event") or ""),
        str(metadata.get("type") or ""),
        str(metadata.get("category") or ""),
        str(metadata.get("source") or ""),
    ]
    return "|".join(part for part in parts if part) or "unknown"


# ---------------------------------------------------------------------------
# 关键词匹配
# ---------------------------------------------------------------------------

def _ascii_keyword_in_text(text: str, keyword: str) -> bool:
    return bool(re.search(rf"(?<![A-Za-z0-9]){re.escape(keyword)}(?![A-Za-z0-9])", text, re.IGNORECASE))


def keyword_in_text(text: str, keyword: str) -> bool:
    if re.fullmatch(r"[A-Za-z0-9 ]+", keyword):
        return _ascii_keyword_in_text(text, keyword)
    return keyword.lower() in text.lower()


def find_hits(text: str, keywords: tuple[str, ...] | list[str]) -> list[str]:
    return [kw for kw in keywords if keyword_in_text(text, kw)]


# ---------------------------------------------------------------------------
# 去重 key
# ---------------------------------------------------------------------------

def normalize_for_dedupe(text: str) -> str:
    normalized = text.lower()
    normalized = re.sub(r"<[^>]+>", "", normalized)
    normalized = re.sub(r"\s+", "", normalized)
    punctuation = string.punctuation + "，。！？；：、""''（）《》【】…—·￥"
    normalized = re.sub("[" + re.escape(punctuation) + "]", "", normalized)
    normalized = re.sub(r"[^\w一-鿿]", "", normalized)
    return normalized[:200]


def build_dedupe_key(text: str) -> str:
    return hashlib.md5(normalize_for_dedupe(text).encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# Quality 过滤
# ---------------------------------------------------------------------------

def quality_skip_reason(msg: dict[str, Any], text: str) -> str:
    metadata = extract_metadata(msg)
    for key in ("type", "category", "source", "event"):
        value = str(metadata.get(key) or "").strip().lower()
        if value in QUALITY_SKIP_TYPES:
            return f"quality_{key}_{value}"
    if str(metadata.get("event") or "").strip().lower() == "flash-hot-changed":
        return "low_value_event_flash_hot_changed"
    data = msg.get("data")
    if str(metadata.get("type") or "").strip().lower() == "flash" and isinstance(data, list):
        return "low_value_flash_list"
    extras = msg.get("extras")
    if isinstance(extras, dict) and extras.get("ad") is True:
        return "quality_extras_ad"
    if isinstance(data, dict) and data.get("lock") is True:
        return "quality_member_wall"
    hit_terms = find_hits(text, QUALITY_SKIP_TERMS)
    if hit_terms:
        return "quality_text_" + hit_terms[0]
    low_value_terms = find_hits(text, LOW_VALUE_SKIP_TERMS)
    if low_value_terms:
        return "low_value_text_" + low_value_terms[0]
    if is_low_value_commodity_commentary(text):
        return "low_value_commodity_commentary"
    if is_low_value_housing_credit(text):
        return "low_value_housing_credit"
    return ""


def is_low_value_commodity_commentary(text: str) -> bool:
    if not find_hits(text, ("黄金", "原油", "油价", "能源")):
        return False
    return bool(find_hits(text, COMMODITY_COMMENTARY_SOURCE_TERMS) and find_hits(text, COMMODITY_COMMENTARY_TERMS))


def is_low_value_housing_credit(text: str) -> bool:
    if not find_hits(text, HOUSING_CREDIT_TERMS):
        return False
    if find_hits(text, HOUSING_CREDIT_SOURCE_TERMS):
        return True
    if find_hits(text, ("卖家", "买家", "库存", "房产经纪人", "销售旺季", "购房者", "住房贷款利率")):
        return True
    return not find_hits(text, HOUSING_CREDIT_DIRECT_MARKET_TERMS)


# ---------------------------------------------------------------------------
# 评分
# ---------------------------------------------------------------------------

def should_count_trump(text: str) -> bool:
    if find_hits(text, TRUMP_LOW_VALUE_RUSSIA_TERMS) and find_hits(text, TRUMP_LOW_VALUE_CONTACT_TERMS):
        return bool(find_hits(text, TRUMP_MARKET_OR_POLICY_TERMS))
    return True


def should_count_us_macro(text: str, hits: list[str]) -> bool:
    if any(hit in US_SPECIFIC_MACRO_TERMS for hit in hits):
        return True
    if not find_hits(text, US_MACRO_CONTEXT_TERMS):
        return False
    if find_hits(text, FOREIGN_MACRO_EXCLUSION_TERMS) and not find_hits(text, ("美国", "美联储", "FOMC", "鲍威尔")):
        return False
    return True


def is_local_middle_east_report(text: str) -> bool:
    return bool(find_hits(text, LOCAL_MIDDLE_EAST_REPORT_TERMS) and find_hits(text, LOCAL_MIDDLE_EAST_EVENT_TERMS))


def should_count_middle_east(text: str, hits: list[str]) -> bool:
    if not hits:
        return False
    if hits == ["制裁"]:
        return bool(find_hits(text, SANCTION_CONTEXT_TERMS))
    if hits == ["中东"]:
        return bool(find_hits(text, MIDDLE_EAST_CONTEXT_TERMS))
    if any(hit in MIDDLE_EAST_CORE_TERMS for hit in hits):
        return True
    if is_local_middle_east_report(text):
        return True
    if any(hit in MIDDLE_EAST_EVENT_TERMS for hit in hits):
        return bool(find_hits(text, MIDDLE_EAST_REGION_TERMS))
    return False


def score_text(text: str) -> tuple[int, list[str], list[str]]:
    score = 0
    reasons: list[str] = []
    matched_keywords: list[str] = []
    for label, points, keywords in SCORE_GROUPS:
        hits = find_hits(text, keywords)
        if not hits:
            continue
        if label == "trump" and not should_count_trump(text):
            continue
        if label == "us_macro" and not should_count_us_macro(text, hits):
            continue
        if label == "middle_east_risk" and not should_count_middle_east(text, hits):
            continue
        score += points
        reasons.append(f"{label}:+{points}({','.join(hits)})")
        matched_keywords.extend(hits)
    return score, reasons, dedupe_parts(matched_keywords)


# ---------------------------------------------------------------------------
# 低价值后过滤
# ---------------------------------------------------------------------------

def low_value_score_skip_reason(text: str, reasons: list[str]) -> str:
    labels = [r.split(":", 1)[0] for r in reasons]

    if is_low_value_trump_only(text, labels):
        return "low_value_trump_context"
    if is_company_keyword_false_positive(text, labels):
        return "low_value_company_keyword_context"
    if is_low_information_fed_quote(text, labels):
        return "low_value_fed_quote"

    if "middle_east_risk" in labels and "trump" not in labels:
        if (
            find_hits(text, FOREIGN_MACRO_STRICT_EXCLUSION_TERMS)
            and not find_hits(text, MARKET_TRANSMISSION_TERMS)
            and not is_local_middle_east_report(text)
        ):
            return "low_value_foreign_macro_context"
        if find_hits(text, ("中东",)) and not find_hits(
            text, MARKET_TRANSMISSION_TERMS + LOCAL_MIDDLE_EAST_REPORT_TERMS
        ):
            return "low_value_middle_east_background"

    return ""


def is_low_value_trump_only(text: str, labels: list[str]) -> bool:
    if "trump" not in labels:
        return False
    if any(label in labels for label in ("crypto_direct", "middle_east_risk", "us_macro", "market_proxy")):
        return False
    return bool(find_hits(text, TRUMP_LOW_VALUE_TERMS) or not find_hits(text, TRUMP_MARKET_OR_POLICY_TERMS))


def is_company_keyword_false_positive(text: str, labels: list[str]) -> bool:
    if not find_hits(text, COMPANY_SPECIFIC_TERMS):
        return False
    if not find_hits(text, COMPANY_SPECIFIC_STRONG_TERMS):
        return False
    if "crypto_direct" in labels:
        return False
    if find_hits(text, ("重大经营影响", "重大不利影响")) and not find_hits(
        text, ("未带来重大", "未造成重大", "不产生重大")
    ):
        return False
    if find_hits(text, COMPANY_MARKET_RELEVANT_TERMS) and not find_hits(
        text, ("未带来重大经营影响", "尚未对公司经营产生不利影响", "占整体比重较小", "不涉及")
    ):
        return False
    return bool(set(labels) & {"trump", "middle_east_risk", "market_proxy", "us_macro"})


def is_low_information_fed_quote(text: str, labels: list[str]) -> bool:
    if "us_macro" not in labels or len(labels) != 1:
        return False
    if not find_hits(text, ("美联储",)):
        return False
    if len(text) > 120:
        return False
    if find_hits(text, FED_STRONG_TERMS) and not find_hits(text, FED_LOW_INFORMATION_TERMS):
        return False
    return bool(find_hits(text, FED_LOW_INFORMATION_TERMS))


# ---------------------------------------------------------------------------
# 主评估入口
# ---------------------------------------------------------------------------

def evaluate_optimized_news(msg: dict[str, Any], timestamp: str | None = None) -> dict[str, Any]:
    timestamp = timestamp or now_iso()
    text = extract_news_text(msg)
    kind = message_kind(msg)
    dedupe_key = build_dedupe_key(text)
    metadata = extract_metadata(msg)

    skip_reason = quality_skip_reason(msg, text)
    if skip_reason:
        return OptimizedEvaluation(
            timestamp=timestamp, kind=kind, text=text, score=0, reasons=[],
            decision="skip", skip_reason=skip_reason,
            dedupe_key=dedupe_key, matched_keywords=[], metadata=metadata,
        ).as_dict()

    score, reasons, matched_keywords = score_text(text)
    skip_reason = low_value_score_skip_reason(text, reasons)
    if skip_reason:
        return OptimizedEvaluation(
            timestamp=timestamp, kind=kind, text=text, score=score, reasons=reasons,
            decision="skip", skip_reason=skip_reason,
            dedupe_key=dedupe_key, matched_keywords=matched_keywords, metadata=metadata,
        ).as_dict()

    decision = "push" if score >= PUSH_THRESHOLD else "skip"
    skip_reason = "" if decision == "push" else "score_below_threshold"
    return OptimizedEvaluation(
        timestamp=timestamp, kind=kind, text=text, score=score, reasons=reasons,
        decision=decision, skip_reason=skip_reason,
        dedupe_key=dedupe_key, matched_keywords=matched_keywords, metadata=metadata,
    ).as_dict()
