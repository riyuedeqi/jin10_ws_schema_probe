from __future__ import annotations

import os
from pathlib import Path

try:
    from dotenv import load_dotenv
except ImportError:
    def load_dotenv(*args: object, **kwargs: object) -> bool:
        return False


BASE_DIR = Path(__file__).resolve().parent
TRUE_VALUES = {"1", "true", "yes", "on"}

load_dotenv(BASE_DIR / ".env")
load_dotenv(BASE_DIR / ".env.local", override=True)


def env_str(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def env_bool(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in TRUE_VALUES


def env_int(name: str, default: int) -> int:
    return int(env_str(name, str(default)))


def env_float(name: str, default: float) -> float:
    return float(env_str(name, str(default)))


LOG_DIR = BASE_DIR / "logs"
DATA_DIR = BASE_DIR / "data"

RAW_LOG_PATH = LOG_DIR / "raw.jsonl"
AUDIT_LOG_PATH = LOG_DIR / "audit.jsonl"
PUSH_LOG_PATH = LOG_DIR / "push.jsonl"
ERROR_LOG_PATH = LOG_DIR / "errors.jsonl"
SENT_DEDUPE_KEYS_PATH = DATA_DIR / "sent_dedupe_keys.txt"
SENT_NEWS_IDS_PATH = DATA_DIR / "sent_news_ids.txt"

# 金十快讯 WebSocket
JIN10_WS_URL = env_str("JIN10_WS_URL")

# QQ OneBot
QQ_BOT_API_URL = env_str("QQ_BOT_API_URL", "http://127.0.0.1:3000/send_group_msg")
QQ_GROUP_ID = env_str("QQ_GROUP_ID")
QQ_ACCESS_TOKEN = env_str("QQ_ACCESS_TOKEN")
QQ_ACCESS_TOKEN_MODE = env_str("QQ_ACCESS_TOKEN_MODE", "none").lower()
QQ_PUSH_ENABLED = env_bool("QQ_PUSH_ENABLED", True)

# 日志开关
RAW_LOG_ENABLED = env_bool("RAW_LOG_ENABLED", True)
AUDIT_LOG_ENABLED = env_bool("AUDIT_LOG_ENABLED", True)

# 新闻影响分类器（DeepSeek）
NEWS_IMPACT_CLASSIFIER_ENABLED = env_bool("NEWS_IMPACT_CLASSIFIER_ENABLED", True)
NEWS_IMPACT_CLASSIFIER_PROVIDER = env_str("NEWS_IMPACT_CLASSIFIER_PROVIDER", "deepseek").lower()
NEWS_IMPACT_CLASSIFIER_MAX_CONTENT_CHARS = env_int("NEWS_IMPACT_CLASSIFIER_MAX_CONTENT_CHARS", 1200)
NEWS_IMPACT_LOG_PATH = LOG_DIR / "news_impact_classifier.jsonl"
DEEPSEEK_API_KEY = env_str("DEEPSEEK_API_KEY")
DEEPSEEK_MODEL = env_str("DEEPSEEK_MODEL", "deepseek-chat")
DEEPSEEK_BASE_URL = env_str("DEEPSEEK_BASE_URL", "https://api.deepseek.com").rstrip("/")
DEEPSEEK_TIMEOUT_SECONDS = env_float("DEEPSEEK_TIMEOUT_SECONDS", 10)
DEEPSEEK_MAX_TOKENS = env_int("DEEPSEEK_MAX_TOKENS", 120)

# Telegram 频道监控
TELEGRAM_CHANNEL = env_str("TELEGRAM_CHANNEL")
TELEGRAM_DISPLAY_NAME = env_str("TELEGRAM_DISPLAY_NAME", "熬鹰实盘")
TELEGRAM_PROXY_URL = env_str("TELEGRAM_PROXY_URL", "http://127.0.0.1:7890")
TELEGRAM_POLL_INTERVAL = env_float("TELEGRAM_POLL_INTERVAL", 10)
TELEGRAM_HTTP_TIMEOUT = env_float("TELEGRAM_HTTP_TIMEOUT", 15)
TELEGRAM_MAX_BACKLOG = env_float("TELEGRAM_MAX_BACKLOG", 1800)
TELEGRAM_ALERT_AFTER_FAILURES = env_int("TELEGRAM_ALERT_AFTER_FAILURES", 5)
TELEGRAM_ALERT_COOLDOWN = env_float("TELEGRAM_ALERT_COOLDOWN", 300)
TELEGRAM_STATE_PATH = DATA_DIR / "telegram_state.json"
TELEGRAM_EVENT_LOG_PATH = LOG_DIR / "telegram_events.jsonl"

# mihomo 代理控制器（telegram_monitor 换节点用）
MIHOMO_CONTROLLER_URL = env_str("MIHOMO_CONTROLLER_URL", "http://127.0.0.1:9090").rstrip("/")
MIHOMO_SECRET = env_str("MIHOMO_SECRET")
MIHOMO_GROUP = env_str("MIHOMO_GROUP", "GLOBAL")
MIHOMO_ROTATE_AFTER = env_int("MIHOMO_ROTATE_AFTER", 3)
