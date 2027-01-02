import re
from datetime import datetime, timedelta, timezone
from typing import Any
from tg_common import DATA_DIR, load_json, save_json

CANDIDATE_HISTORY_PATH = DATA_DIR / "candidate_history.json"

def _dedup_tokens(text: str) -> list[str]:
    text = (text or "").split("⚠️ВНИМАНИЕ")[0].lower().replace("ё", "е")
    text = re.sub(r"https?://\S+", " ", text)
    text = re.sub(r"(?<!\w)#[\w]+", " ", text)
    text = re.split(r"💰\s*бюджет", text)[0]
    return re.findall(r"[a-zа-я0-9]+", text)

def _dedup_shingles(tokens: list[str]) -> set:
    return {tuple(tokens[i:i + 3]) for i in range(len(tokens) - 2)}

def mark_duplicate_candidates(output: dict[str, Any], persist: bool = True) -> None:
    history = load_json(CANDIDATE_HISTORY_PATH, []) or []
    if not isinstance(history, list):
        history = []
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(days=14)
    kept = []
    for h in history:
        try:
            seen = datetime.fromisoformat(h.get("seen_at", now.isoformat()))
            if seen < cutoff:
                continue
        except (ValueError, TypeError, AttributeError):
            continue
        kept.append(h)
    history = kept
    index = []
    for h in history:
        tokens = _dedup_tokens(h.get("text", ""))
        index.append((h.get("message_link"), tokens, _dedup_shingles(tokens)))

    for c in output.get("candidates", []) or []:
        if not isinstance(c, dict):
            continue
        tokens = _dedup_tokens(c.get("text", ""))
        sh = _dedup_shingles(tokens)
        link = c.get("message_link")
        duplicate = None
        if len(tokens) >= 10:
            for old_link, old_tokens, old_sh in index:
                if old_link == link or tokens == old_tokens:
                    duplicate = old_link
                    break
                if len(old_tokens) < 10:
                    continue
                common = len(sh & old_sh)
                smaller = min(len(sh), len(old_sh))
                if common >= 8 and smaller and common / smaller >= 0.7:
                    duplicate = old_link
                    break
        if duplicate:
            c["duplicate_of"] = duplicate
            continue
        text = c.get("text", "") or ""
        text = re.sub(r"(?:\+7|8|7)[\s(\-]*\d{3}[\s)\-]*\d{3}[\s\-]*\d{2}[\s\-]*\d{2}", "[phone]", text)
        history.append({"message_link": link, "text": text[:3000], "seen_at": now.isoformat()})
        index.append((link, tokens, sh))
    if persist:
        save_json(CANDIDATE_HISTORY_PATH, history[-3000:])
