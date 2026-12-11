from __future__ import annotations

import hashlib
import html
import json
import re
import string
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from config import FILTER_AUDIT_LOG_PATH, SENT_DEDUPE_KEYS_PATH


_KEYWORDS_PATH = Path(__file__).resolve().parent / "config" / "keywords.yml"
_KEYWORDS_LOCAL_PATH = Path(__file__).resolve().parent / "config" / "keywords.local.yml"
_RELOAD_INTERVAL_SECONDS = 60


class KeywordConfig:
    """从 config/keywords.yml 读取关键词，每 60 秒按文件修改时间自动重载。"""

    def __init__(self) -> None:
        self._data: dict = {}
        self._checked_at: float = 0.0
        self._file_mtime: float = 0.0
        self._load()

    def _get_mtime(self) -> float:
        t = 0.0
        for path in (_KEYWORDS_PATH, _KEYWORDS_LOCAL_PATH):
            try:
                t = max(t, path.stat().st_mtime)
            except FileNotFoundError:
                pass
        return t

    def _load(self) -> None:
        data: dict = {}
        if _KEYWORDS_PATH.exists():
            try:
                data = yaml.safe_load(_KEYWORDS_PATH.read_text(encoding="utf-8")) or {}
            except Exception as exc:
                print(f"[KEYWORDS] failed to load {_KEYWORDS_PATH}: {exc}", flush=True)
        if _KEYWORDS_LOCAL_PATH.exists():
            try:
                override = yaml.safe_load(_KEYWORDS_LOCAL_PATH.read_text(encoding="utf-8")) or {}
                if isinstance(override, dict):
                    data.update(override)
            except Exception as exc:
                print(f"[KEYWORDS] failed to load local override: {exc}", flush=True)
        self._data = data
        self._file_mtime = self._get_mtime()
        self._checked_at = time.monotonic()

    def _maybe_reload(self) -> None:
        now = time.monotonic()
        if now - self._checked_at < _RELOAD_INTERVAL_SECONDS:
            return
        mtime = self._get_mtime()
        self._checked_at = now
        if mtime > self._file_mtime:
            self._load()
            print(f"[KEYWORDS] reloaded from {_KEYWORDS_PATH}", flush=True)

    def terms(self, key: str) -> tuple[str, ...]:
        self._maybe_reload()
        value = self._data.get(key)
        if isinstance(value, list):
            return tuple(str(v) for v in value)
        return ()

    def score_group_keywords(self, group_name: str) -> tuple[str, ...]:
        self._maybe_reload()
        groups = self._data.get("score_groups", {})
        group = groups.get(group_name, {})
        kws = group.get("keywords", [])
        return tuple(str(k) for k in kws) if isinstance(kws, list) else ()

    def score_group_points(self, group_name: str) -> int:
        self._maybe_reload()
        groups = self._data.get("score_groups", {})
        return int(groups.get(group_name, {}).get("points", 0))


KEYWORD_CONFIG = KeywordConfig()


PUSH_THRESHOLD = 6

QUALITY_SKIP_TYPES = {"vip", "ad", "promotion", "notice"}
QUALITY_SKIP_TERMS = KEYWORD_CONFIG.terms("quality_skip_terms")
LOW_VALUE_SKIP_TERMS = KEYWORD_CONFIG.terms("low_value_skip_terms")

US_MACRO_CONTEXT_TERMS = KEYWORD_CONFIG.terms("us_macro_context_terms")
US_SPECIFIC_MACRO_TERMS = KEYWORD_CONFIG.terms("us_specific_macro_terms")
MIDDLE_EAST_CONTEXT_TERMS = KEYWORD_CONFIG.terms("middle_east_context_terms")
MIDDLE_EAST_CORE_TERMS = KEYWORD_CONFIG.terms("middle_east_core_terms")
MIDDLE_EAST_EVENT_TERMS = KEYWORD_CONFIG.terms("middle_east_event_terms")
MIDDLE_EAST_REGION_TERMS = KEYWORD_CONFIG.terms("middle_east_region_terms")
SANCTION_CONTEXT_TERMS = KEYWORD_CONFIG.terms("sanction_context_terms")
FOREIGN_MACRO_EXCLUSION_TERMS = KEYWORD_CONFIG.terms("foreign_macro_exclusion_terms")
FOREIGN_MACRO_STRICT_EXCLUSION_TERMS = KEYWORD_CONFIG.terms("foreign_macro_strict_exclusion_terms")
MARKET_TRANSMISSION_TERMS = KEYWORD_CONFIG.terms("market_transmission_terms")
LOCAL_MIDDLE_EAST_REPORT_TERMS = KEYWORD_CONFIG.terms("local_middle_east_report_terms")
LOCAL_MIDDLE_EAST_EVENT_TERMS = KEYWORD_CONFIG.terms("local_middle_east_event_terms")
COMMODITY_COMMENTARY_SOURCE_TERMS = KEYWORD_CONFIG.terms("commodity_commentary_source_terms")
COMMODITY_COMMENTARY_TERMS = KEYWORD_CONFIG.terms("commodity_commentary_terms")
HOUSING_CREDIT_TERMS = KEYWORD_CONFIG.terms("housing_credit_terms")
HOUSING_CREDIT_SOURCE_TERMS = KEYWORD_CONFIG.terms("housing_credit_source_terms")
HOUSING_CREDIT_DIRECT_MARKET_TERMS = KEYWORD_CONFIG.terms("housing_credit_direct_market_terms")
COMPANY_SPECIFIC_TERMS = KEYWORD_CONFIG.terms("company_specific_terms")
COMPANY_SPECIFIC_STRONG_TERMS = KEYWORD_CONFIG.terms("company_specific_strong_terms")
COMPANY_MARKET_RELEVANT_TERMS = KEYWORD_CONFIG.terms("company_market_relevant_terms")
FED_LOW_INFORMATION_TERMS = KEYWORD_CONFIG.terms("fed_low_information_terms")
FED_STRONG_TERMS = KEYWORD_CONFIG.terms("fed_strong_terms")


def _us_macro_context_terms() -> tuple[str, ...]:
    """每次调用时从 KEYWORD_CONFIG 读取，支持热加载。"""
    return KEYWORD_CONFIG.terms("us_macro_context_terms")


def _us_specific_macro_terms() -> tuple[str, ...]:
    """每次调用时从 KEYWORD_CONFIG 读取，支持热加载。"""
    return KEYWORD_CONFIG.terms("us_specific_macro_terms")


def _market_transmission_terms() -> tuple[str, ...]:
    """每次调用时从 KEYWORD_CONFIG 读取，支持热加载。"""
    return KEYWORD_CONFIG.terms("market_transmission_terms")


def _local_middle_east_report_terms() -> tuple[str, ...]:
    """每次调用时从 KEYWORD_CONFIG 读取，支持热加载。"""
    return KEYWORD_CONFIG.terms("local_middle_east_report_terms")


def _trump_market_or_policy_terms() -> tuple[str, ...]:
    return _market_transmission_terms() + KEYWORD_CONFIG.terms("trump_market_or_policy_extra_terms")


def _build_score_groups() -> tuple[tuple[str, int, tuple[str, ...]], ...]:
    """每次调用时从 KEYWORD_CONFIG 读取，支持热加载。"""
    group_names = [
        ("crypto_direct", "crypto_direct"),
        ("crypto_policy", "crypto_policy"),
        ("trump", "trump"),
        ("middle_east_risk", "middle_east_risk"),
        ("us_macro", "us_macro"),
        ("market_proxy", "market_proxy"),
    ]
    return tuple(
        (name, KEYWORD_CONFIG.score_group_points(key), KEYWORD_CONFIG.score_group_keywords(key))
        for name, key in group_names
    )


TRUMP_MARKET_OR_POLICY_TERMS = _trump_market_or_policy_terms()
TRUMP_LOW_VALUE_TERMS = KEYWORD_CONFIG.terms("trump_low_value_terms")
TRUMP_LOW_VALUE_RUSSIA_TERMS = KEYWORD_CONFIG.terms("trump_low_value_russia_terms")
TRUMP_LOW_VALUE_CONTACT_TERMS = KEYWORD_CONFIG.terms("trump_low_value_contact_terms")

IGNORED_TEXT_KEYS = {
    "id",
    "time",
    "timestamp",
    "create_time",
    "update_time",
    "action",
    "type",
    "m_type",
    "event",
    "url",
    "link",
    "href",
    "image",
    "pic",
    "avatar",
    "source_link",
    "voices",
    "voice",
    "audio",
    "audios",
    "yunlong",
    "yunyang",
    "xiaochen",
    "xiaotong",
}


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


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def parse_raw_json(raw: str | dict[str, Any]) -> dict[str, Any] | None:
    if isinstance(raw, dict):
        return raw
    try:
        value = json.loads(raw)
    except Exception:
        return None
    return value if isinstance(value, dict) else None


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


def clean_news_text(text: str) -> str:
    unescaped = html.unescape(text)
    without_tags = re.sub(r"<[^>]+>", " ", unescaped)
    return " ".join(without_tags.split())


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


def _ascii_keyword_in_text(text: str, keyword: str) -> bool:
    return bool(re.search(rf"(?<![A-Za-z0-9]){re.escape(keyword)}(?![A-Za-z0-9])", text, re.IGNORECASE))


def keyword_in_text(text: str, keyword: str) -> bool:
    if re.fullmatch(r"[A-Za-z0-9 ]+", keyword):
        return _ascii_keyword_in_text(text, keyword)
    return keyword.lower() in text.lower()


def find_hits(text: str, keywords: tuple[str, ...] | list[str]) -> list[str]:
    return [keyword for keyword in keywords if keyword_in_text(text, keyword)]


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


def low_value_score_skip_reason(text: str, reasons: list[str]) -> str:
    labels = [reason.split(":", 1)[0] for reason in reasons]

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
        if find_hits(text, ("中东",)) and not find_hits(text, _market_transmission_terms() + _local_middle_east_report_terms()):
            return "low_value_middle_east_background"

    return ""


def is_local_middle_east_report(text: str) -> bool:
    return bool(find_hits(text, _local_middle_east_report_terms()) and find_hits(text, LOCAL_MIDDLE_EAST_EVENT_TERMS))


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


def is_low_value_trump_only(text: str, labels: list[str]) -> bool:
    if "trump" not in labels:
        return False
    if any(label in labels for label in ("crypto_direct", "middle_east_risk", "us_macro", "market_proxy")):
        return False
    return bool(find_hits(text, TRUMP_LOW_VALUE_TERMS) or not find_hits(text, _trump_market_or_policy_terms()))


def is_company_keyword_false_positive(text: str, labels: list[str]) -> bool:
    if not find_hits(text, COMPANY_SPECIFIC_TERMS):
        return False
    if not find_hits(text, COMPANY_SPECIFIC_STRONG_TERMS):
        return False
    if "crypto_direct" in labels:
        return False
    if find_hits(text, ("重大经营影响", "重大不利影响")) and not find_hits(text, ("未带来重大", "未造成重大", "不产生重大")):
        return False
    if find_hits(text, COMPANY_MARKET_RELEVANT_TERMS) and not find_hits(
        text,
        ("未带来重大经营影响", "尚未对公司经营产生不利影响", "占整体比重较小", "不涉及"),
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


def normalize_for_dedupe(text: str) -> str:
    normalized = text.lower()
    normalized = re.sub(r"<[^>]+>", "", normalized)
    normalized = re.sub(r"\s+", "", normalized)
    punctuation = string.punctuation + "，。！？；：、“”‘’（）《》【】…—·￥"
    normalized = re.sub("[" + re.escape(punctuation) + "]", "", normalized)
    normalized = re.sub(r"[^\w\u4e00-\u9fff]", "", normalized)
    return normalized[:200]


def build_dedupe_key(text: str) -> str:
    normalized = normalize_for_dedupe(text)
    return hashlib.md5(normalized.encode("utf-8")).hexdigest()


def should_count_us_macro(text: str, hits: list[str]) -> bool:
    if any(hit in _us_specific_macro_terms() for hit in hits):
        return True
    if not find_hits(text, _us_macro_context_terms()):
        return False
    if find_hits(text, FOREIGN_MACRO_EXCLUSION_TERMS) and not find_hits(text, ("美国", "美联储", "FOMC", "沃勒", "Waller")):
        return False
    return True


def should_count_trump(text: str) -> bool:
    if find_hits(text, TRUMP_LOW_VALUE_RUSSIA_TERMS) and find_hits(text, TRUMP_LOW_VALUE_CONTACT_TERMS):
        return bool(find_hits(text, _trump_market_or_policy_terms()))
    return True


def should_count_middle_east(text: str, hits: list[str]) -> bool:
    if not hits:
        return False
    if hits == ["制裁"]:
        return bool(find_hits(text, SANCTION_CONTEXT_TERMS))
    if hits == ["中东"]:
        return bool(find_hits(text, MIDDLE_EAST_CONTEXT_TERMS))
    if hits == ["以色列"]:
        return bool(find_hits(text, MIDDLE_EAST_CONTEXT_TERMS) or is_local_middle_east_report(text))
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
    for label, points, keywords in _build_score_groups():
        hits = find_hits(text, keywords)
        if hits:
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


def evaluate_optimized_news(msg: dict[str, Any], timestamp: str | None = None) -> dict[str, Any]:
    timestamp = timestamp or now_iso()
    text = extract_news_text(msg)
    kind = message_kind(msg)
    dedupe_key = build_dedupe_key(text)
    metadata = extract_metadata(msg)

    skip_reason = quality_skip_reason(msg, text)
    if skip_reason:
        return OptimizedEvaluation(
            timestamp=timestamp,
            kind=kind,
            text=text,
            score=0,
            reasons=[],
            decision="skip",
            skip_reason=skip_reason,
            dedupe_key=dedupe_key,
            matched_keywords=[],
            metadata=metadata,
        ).as_dict()

    score, reasons, matched_keywords = score_text(text)
    skip_reason = low_value_score_skip_reason(text, reasons)
    if skip_reason:
        return OptimizedEvaluation(
            timestamp=timestamp,
            kind=kind,
            text=text,
            score=score,
            reasons=reasons,
            decision="skip",
            skip_reason=skip_reason,
            dedupe_key=dedupe_key,
            matched_keywords=matched_keywords,
            metadata=metadata,
        ).as_dict()

    decision = "push" if score >= PUSH_THRESHOLD else "skip"
    skip_reason = "" if decision == "push" else "score_below_threshold"
    return OptimizedEvaluation(
        timestamp=timestamp,
        kind=kind,
        text=text,
        score=score,
        reasons=reasons,
        decision=decision,
        skip_reason=skip_reason,
        dedupe_key=dedupe_key,
        matched_keywords=matched_keywords,
        metadata=metadata,
    ).as_dict()


def build_optimized_push_text(msg: dict[str, Any], receive_time: str, evaluation: dict[str, Any]) -> str:
    news_time = msg.get("time") or receive_time
    text = str(evaluation.get("text") or extract_news_text(msg))
    compact = clean_news_text(text)
    if len(compact) > 800:
        compact = compact[:799] + "..."
    return "\n".join(["金十快讯", "", f"时间：{news_time}", f"内容：{compact}"])


def load_sent_dedupe_keys(path: Path = SENT_DEDUPE_KEYS_PATH) -> set[str]:
    if not path.exists():
        return set()
    return {line.strip() for line in path.read_text(encoding="utf-8").splitlines() if line.strip()}


def mark_sent_dedupe_key(dedupe_key: str, path: Path = SENT_DEDUPE_KEYS_PATH) -> None:
    if not dedupe_key:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as file:
        file.write(dedupe_key + "\n")
        file.flush()


def append_filter_audit(evaluation: dict[str, Any], path: Path = FILTER_AUDIT_LOG_PATH) -> None:
    payload = {
        "timestamp": evaluation.get("timestamp") or now_iso(),
        "kind": evaluation.get("kind") or "",
        "text": evaluation.get("text") or "",
        "score": evaluation.get("score") or 0,
        "reasons": evaluation.get("reasons") or [],
        "decision": evaluation.get("decision") or "",
        "skip_reason": evaluation.get("skip_reason") or "",
        "dedupe_key": evaluation.get("dedupe_key") or "",
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as file:
        file.write(json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n")
        file.flush()
