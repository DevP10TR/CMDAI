"""Persistent daily usage ledger (app/usage_stats.json), one-time migration, and /usage renderers."""

import calendar
import datetime
import json
import os
import threading
from typing import Any, Dict, List, Optional, Tuple

from rich.text import Text

from .capabilities import clean_model_name
from .resource_limits import estimate_token_count

_LEDGER_LOCK = threading.Lock()


def format_compact_tokens(n: int) -> str:
    """Format integer token count concisely (e.g. 4.2K, 11.3M, 1.4B)."""
    val = max(0, int(n or 0))
    if val >= 1_000_000_000:
        return f"{val / 1_000_000_000:.1f}B"
    if val >= 1_000_000:
        return f"{val / 1_000_000:.1f}M"
    if val >= 1_000:
        return f"{val / 1_000:.1f}K"
    return str(val)


def format_duration(seconds: float) -> str:
    """Format duration in seconds into human-readable compact text (e.g. 2h 18m, 45s)."""
    secs = max(0, int(round(float(seconds or 0.0))))
    if secs < 60:
        return f"{secs}s"
    mins, rem_s = divmod(secs, 60)
    hours, rem_m = divmod(mins, 60)
    days, rem_h = divmod(hours, 24)
    if days > 0:
        return f"{days}d {rem_h}h"
    if hours > 0:
        return f"{hours}h {rem_m}m"
    return f"{mins}m {rem_s}s" if mins < 10 and rem_s > 0 else f"{mins}m"


def _parse_ts(val: Any) -> float:
    if isinstance(val, (int, float)) and val > 0:
        return float(val)
    if isinstance(val, str) and val.strip():
        s = val.strip().split(".")[0]
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%d"):
            try:
                return datetime.datetime.strptime(s, fmt).timestamp()
            except Exception:
                pass
    return 0.0


def _resolve_model_label(model_id: str, provider_id: str, settings: Any = None) -> str:
    mid = str(model_id or "").strip()
    pid = str(provider_id or "").strip()
    if (pid == "orchestrator" or mid.startswith("orch_")) and settings is not None:
        try:
            preset = settings.get_orchestrator_preset(mid)
            if preset and str(preset.get("name") or "").strip():
                return str(preset["name"]).strip()
        except Exception:
            pass
    if pid == "orchestrator" or mid.startswith("orch_"):
        return "Orchestrator"
    if not mid:
        return "Unknown model"
    return clean_model_name(mid)


def default_stats_path(sessions_dir: str) -> str:
    """Resolve app/usage_stats.json beside app/sessions/."""
    if sessions_dir:
        return os.path.join(os.path.dirname(os.path.abspath(sessions_dir)), "usage_stats.json")
    here = os.path.dirname(os.path.abspath(__file__))
    repo_root = os.path.dirname(os.path.dirname(os.path.dirname(here)))
    return os.path.join(repo_root, "app", "usage_stats.json")


def _empty_ledger() -> Dict[str, Any]:
    return {
        "version": 1,
        "migrated_from_sessions": False,
        "migrated_session_ids": [],
        "days": {},
        "top_sessions": [],
    }


def _load_ledger(path: str) -> Dict[str, Any]:
    if path and os.path.isfile(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                d = json.load(f)
            if isinstance(d, dict) and isinstance(d.get("days"), dict):
                d.setdefault("version", 1)
                d.setdefault("migrated_from_sessions", False)
                d.setdefault("migrated_session_ids", [])
                d.setdefault("top_sessions", [])
                return d
        except Exception:
            pass
    return _empty_ledger()


def _save_ledger_atomic(path: str, ledger: Dict[str, Any]) -> None:
    if not path:
        return
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp_path = f"{path}.{os.getpid()}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(ledger, f, indent=2, ensure_ascii=False)
    os.replace(tmp_path, path)


def _new_day_bucket() -> Dict[str, Any]:
    return {
        "tokens_in": 0,
        "tokens_out": 0,
        "tokens_cached": 0,
        "tokens_reasoning": 0,
        "sessions": 0,
        "session_ids": [],
        "messages": 0,
        "tools_run": 0,
        "longest_session_secs": 0.0,
        "speed_sum": 0.0,
        "speed_count": 0,
        "models": {},
    }


def _new_model_bucket(provider_id: str, model_id: str) -> Dict[str, Any]:
    return {
        "provider_id": str(provider_id or ""),
        "model_id": str(model_id or ""),
        "tokens_in": 0,
        "tokens_out": 0,
        "tokens_cached": 0,
        "tokens_reasoning": 0,
        "sessions": 0,
        "session_ids": [],
        "tools_run": 0,
        "speed_sum": 0.0,
        "speed_count": 0,
    }


def _upsert_top_session(
    ledger: Dict[str, Any],
    session_id: str,
    day_str: str,
    title: str,
    provider_id: str,
    model_id: str,
    delta_tokens: int,
    duration_secs: float,
) -> None:
    top_list = ledger.setdefault("top_sessions", [])
    existing = None
    for item in top_list:
        if isinstance(item, dict) and str(item.get("session_id") or "") == str(session_id):
            existing = item
            break
    if existing is not None:
        existing["total_tokens"] = int(existing.get("total_tokens") or 0) + max(0, int(delta_tokens))
        existing["duration_secs"] = max(float(existing.get("duration_secs") or 0.0), float(duration_secs or 0.0))
        existing["day"] = day_str
        if title:
            existing["title"] = title
        if model_id:
            existing["model_id"] = model_id
            existing["provider_id"] = provider_id
    else:
        top_list.append({
            "session_id": str(session_id),
            "day": day_str,
            "title": str(title or session_id),
            "provider_id": str(provider_id or ""),
            "model_id": str(model_id or ""),
            "total_tokens": max(0, int(delta_tokens)),
            "duration_secs": float(duration_secs or 0.0),
        })
    # Keep top 50 sessions per year overall sorted descending
    top_list.sort(key=lambda x: (-int(x.get("total_tokens") or 0), -float(x.get("duration_secs") or 0.0)))
    if len(top_list) > 100:
        del top_list[100:]


def _extract_historical_session(fpath: str) -> Optional[Dict[str, Any]]:
    try:
        st = os.stat(fpath)
    except OSError:
        return None
    try:
        with open(fpath, "r", encoding="utf-8", errors="replace") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return None
    except Exception:
        return None

    sid = str(data.get("id") or os.path.splitext(os.path.basename(fpath))[0])
    created_ts = _parse_ts(data.get("created_at"))
    updated_ts = float(data.get("updated_ts") or 0.0) or _parse_ts(data.get("updated_at")) or float(st.st_mtime)
    if created_ts <= 0:
        created_ts = updated_ts
    activity_ts = updated_ts or created_ts or float(st.st_mtime)
    day_str = datetime.date.fromtimestamp(activity_ts).strftime("%Y-%m-%d")

    stats = data.get("stats") if isinstance(data.get("stats"), dict) else {}
    t_in = int(stats.get("tokens_in") or 0)
    t_out = int(stats.get("tokens_out") or 0)
    t_cached = int(stats.get("tokens_cached") or 0)
    t_reas = int(stats.get("tokens_reasoning") or 0)
    tools_run = int(stats.get("tools_run") or 0)
    tok_s = float(stats.get("tok_per_sec") or 0.0)

    transcript = data.get("transcript") if isinstance(data.get("transcript"), list) else []
    turn_elapsed_sum = 0.0
    tr_in = 0
    tr_out = 0
    tr_tot = 0
    tr_tok_s_vals: List[float] = []
    think_chars = 0
    assistant_turns = 0
    for item in transcript:
        if not isinstance(item, dict):
            continue
        kind = item.get("kind")
        if kind == "turn_done":
            assistant_turns += 1
            turn_elapsed_sum += float(item.get("elapsed") or 0.0)
            tr_in += int(item.get("tokens_in") or 0)
            tr_out += int(item.get("tokens_out") or 0)
            tr_tot += int(item.get("tokens") or 0)
            ts_val = float(item.get("tok_s") or 0.0)
            if ts_val > 0:
                tr_tok_s_vals.append(ts_val)
        elif kind == "thinking":
            think_chars += len(str(item.get("text") or ""))

    if t_in <= 0 and tr_in > 0:
        t_in = tr_in
    if t_out <= 0 and (tr_out > 0 or tr_tot > 0):
        t_out = tr_out or tr_tot
    if t_in <= 0 and t_out <= 0:
        top_raw_tok = data.get("tokens")
        if isinstance(top_raw_tok, dict):
            t_in = int(top_raw_tok.get("in") or top_raw_tok.get("tokens_in") or top_raw_tok.get("prompt") or 0)
            t_out = int(top_raw_tok.get("out") or top_raw_tok.get("tokens_out") or top_raw_tok.get("completion") or 0)
        elif isinstance(top_raw_tok, (int, float, str)) and str(top_raw_tok).strip():
            try:
                t_out = int(float(top_raw_tok))
            except Exception:
                pass

    if t_reas <= 0 and think_chars > 0:
        t_reas = max(1, think_chars // 4)

    msgs = data.get("messages") if isinstance(data.get("messages"), list) else []
    msgs_count = len(msgs)
    if msgs:
        clean_ctx_est = estimate_token_count(msgs)
        has_img = any(
            isinstance(m, dict) and (
                bool(m.get("images"))
                or "data:image/" in str(m.get("content") or "")
                or "[image " in str(m.get("content") or "")
            )
            for m in msgs
        )
        asst_steps = max(1, assistant_turns or sum(1 for m in msgs if isinstance(m, dict) and m.get("role") == "assistant"))
        realistic_ceiling = max(48_000, clean_ctx_est * min(asst_steps + 1, 16) * 2)
        if has_img and t_in > realistic_ceiling:
            # Repair historical base64-string bug inflation using fixed multimodal estimator
            t_in = clean_ctx_est * max(1, min(asst_steps, 8))

    if tok_s <= 0 and tr_tok_s_vals:
        tok_s = sum(tr_tok_s_vals) / len(tr_tok_s_vals)

    wall_span = max(0.0, updated_ts - created_ts)
    if 0 < wall_span <= 86400:
        duration_secs = max(wall_span, turn_elapsed_sum)
    elif turn_elapsed_sum > 0:
        duration_secs = turn_elapsed_sum
    else:
        duration_secs = min(wall_span, 86400.0)

    raw_title = str(data.get("title") or "").strip()
    if not raw_title:
        for m in msgs:
            if isinstance(m, dict) and m.get("role") == "user":
                c = str(m.get("content") or "").strip().splitlines()
                if c and c[0].strip():
                    raw_title = c[0].strip()[:44]
                    break
    if not raw_title:
        raw_title = sid
    raw_title = " ".join(raw_title.split())

    return {
        "session_id": sid,
        "day": day_str,
        "title": raw_title,
        "provider_id": str(data.get("provider_id") or data.get("provider") or ""),
        "model_id": str(data.get("model_id") or data.get("model") or ""),
        "tokens_in": max(0, t_in),
        "tokens_out": max(0, t_out),
        "tokens_cached": max(0, t_cached),
        "tokens_reasoning": max(0, t_reas),
        "messages": msgs_count,
        "tools_run": max(0, tools_run),
        "tok_per_sec": max(0.0, tok_s),
        "duration_secs": max(0.0, duration_secs),
    }


def _apply_session_entry_to_ledger(ledger: Dict[str, Any], rec: Dict[str, Any]) -> None:
    sid = str(rec["session_id"])
    day_str = str(rec["day"])
    days = ledger.setdefault("days", {})
    db = days.setdefault(day_str, _new_day_bucket())

    t_in = int(rec.get("tokens_in") or 0)
    t_out = int(rec.get("tokens_out") or 0)
    t_cached = int(rec.get("tokens_cached") or 0)
    t_reas = int(rec.get("tokens_reasoning") or 0)
    tools_run = int(rec.get("tools_run") or 0)
    msgs_cnt = int(rec.get("messages") or 0)
    dur_s = float(rec.get("duration_secs") or 0.0)
    tok_s = float(rec.get("tok_per_sec") or 0.0)

    db["tokens_in"] = int(db.get("tokens_in") or 0) + t_in
    db["tokens_out"] = int(db.get("tokens_out") or 0) + t_out
    db["tokens_cached"] = int(db.get("tokens_cached") or 0) + t_cached
    db["tokens_reasoning"] = int(db.get("tokens_reasoning") or 0) + t_reas
    db["messages"] = int(db.get("messages") or 0) + msgs_cnt
    db["tools_run"] = int(db.get("tools_run") or 0) + tools_run
    if dur_s > float(db.get("longest_session_secs") or 0.0):
        db["longest_session_secs"] = dur_s
    if tok_s > 0:
        db["speed_sum"] = float(db.get("speed_sum") or 0.0) + tok_s
        db["speed_count"] = int(db.get("speed_count") or 0) + 1

    sids = db.setdefault("session_ids", [])
    if sid not in sids:
        sids.append(sid)
    db["sessions"] = len(sids)

    pid = str(rec.get("provider_id") or "")
    mid = str(rec.get("model_id") or "")
    mkey = f"{pid}:{mid}" if pid else (mid or "unknown")
    models = db.setdefault("models", {})
    mb = models.setdefault(mkey, _new_model_bucket(pid, mid))
    mb["tokens_in"] = int(mb.get("tokens_in") or 0) + t_in
    mb["tokens_out"] = int(mb.get("tokens_out") or 0) + t_out
    mb["tokens_cached"] = int(mb.get("tokens_cached") or 0) + t_cached
    mb["tokens_reasoning"] = int(mb.get("tokens_reasoning") or 0) + t_reas
    mb["tools_run"] = int(mb.get("tools_run") or 0) + tools_run
    if tok_s > 0:
        mb["speed_sum"] = float(mb.get("speed_sum") or 0.0) + tok_s
        mb["speed_count"] = int(mb.get("speed_count") or 0) + 1
    m_sids = mb.setdefault("session_ids", [])
    if sid not in m_sids:
        m_sids.append(sid)
    mb["sessions"] = len(m_sids)

    _upsert_top_session(
        ledger,
        session_id=sid,
        day_str=day_str,
        title=str(rec.get("title") or sid),
        provider_id=pid,
        model_id=mid,
        delta_tokens=(t_in + t_out),
        duration_secs=dur_s,
    )


def ensure_migrated(sessions_dir: str, stats_path: Optional[str] = None) -> Dict[str, Any]:
    """Load app/usage_stats.json, performing one-time migration from app/sessions/*.json if needed."""
    target_path = stats_path or default_stats_path(sessions_dir)
    with _LEDGER_LOCK:
        ledger = _load_ledger(target_path)
        if ledger.get("migrated_from_sessions"):
            return ledger

        migrated_set = set(str(x) for x in (ledger.get("migrated_session_ids") or []))
        if sessions_dir and os.path.isdir(sessions_dir):
            try:
                for fname in sorted(os.listdir(sessions_dir)):
                    if not fname.endswith(".json") or fname.startswith("."):
                        continue
                    rec = _extract_historical_session(os.path.join(sessions_dir, fname))
                    if rec is None:
                        continue
                    if rec["session_id"] in migrated_set:
                        continue
                    _apply_session_entry_to_ledger(ledger, rec)
                    migrated_set.add(rec["session_id"])
            except OSError:
                pass

        ledger["migrated_from_sessions"] = True
        ledger["migrated_session_ids"] = sorted(migrated_set)
        try:
            _save_ledger_atomic(target_path, ledger)
        except Exception:
            pass
        return ledger


def record_turn_usage(
    sessions_dir: str,
    session_id: str,
    step_records: List[Dict[str, Any]],
    tools_run: int = 0,
    messages_count: int = 1,
    duration_secs: float = 0.0,
    tok_s: float = 0.0,
    session_title: str = "",
    stats_path: Optional[str] = None,
) -> None:
    """Append real turn token/model/tool metrics directly into app/usage_stats.json."""
    if not step_records:
        return
    target_path = stats_path or default_stats_path(sessions_dir)
    today_str = datetime.date.today().strftime("%Y-%m-%d")

    with _LEDGER_LOCK:
        ledger = _load_ledger(target_path)
        if not ledger.get("migrated_from_sessions"):
            # Migrate historical sessions first before appending current turn
            migrated_set = set(str(x) for x in (ledger.get("migrated_session_ids") or []))
            if sessions_dir and os.path.isdir(sessions_dir):
                try:
                    for fname in sorted(os.listdir(sessions_dir)):
                        if not fname.endswith(".json") or fname.startswith("."):
                            continue
                        rec = _extract_historical_session(os.path.join(sessions_dir, fname))
                        if rec is not None and rec["session_id"] not in migrated_set:
                            _apply_session_entry_to_ledger(ledger, rec)
                            migrated_set.add(rec["session_id"])
                except OSError:
                    pass
            ledger["migrated_from_sessions"] = True
            ledger["migrated_session_ids"] = sorted(migrated_set)

        days = ledger.setdefault("days", {})
        db = days.setdefault(today_str, _new_day_bucket())
        sid = str(session_id or today_str)

        sids = db.setdefault("session_ids", [])
        if sid not in sids:
            sids.append(sid)
        db["sessions"] = len(sids)
        db["messages"] = int(db.get("messages") or 0) + max(0, int(messages_count or 0))
        db["tools_run"] = int(db.get("tools_run") or 0) + max(0, int(tools_run or 0))
        if float(duration_secs or 0.0) > float(db.get("longest_session_secs") or 0.0):
            db["longest_session_secs"] = float(duration_secs)
        if float(tok_s or 0.0) > 0:
            db["speed_sum"] = float(db.get("speed_sum") or 0.0) + float(tok_s)
            db["speed_count"] = int(db.get("speed_count") or 0) + 1

        turn_total_tok = 0
        last_pid = ""
        last_mid = ""
        models = db.setdefault("models", {})
        for sr in step_records:
            pid = str(sr.get("provider_id") or "")
            mid = str(sr.get("model_id") or "")
            s_in = max(0, int(sr.get("tokens_in") or 0))
            s_out = max(0, int(sr.get("tokens_out") or 0))
            s_cached = max(0, int(sr.get("tokens_cached") or 0))
            s_reas = max(0, int(sr.get("tokens_reasoning") or 0))

            db["tokens_in"] = int(db.get("tokens_in") or 0) + s_in
            db["tokens_out"] = int(db.get("tokens_out") or 0) + s_out
            db["tokens_cached"] = int(db.get("tokens_cached") or 0) + s_cached
            db["tokens_reasoning"] = int(db.get("tokens_reasoning") or 0) + s_reas
            turn_total_tok += (s_in + s_out)

            mkey = f"{pid}:{mid}" if pid else (mid or "unknown")
            mb = models.setdefault(mkey, _new_model_bucket(pid, mid))
            mb["tokens_in"] = int(mb.get("tokens_in") or 0) + s_in
            mb["tokens_out"] = int(mb.get("tokens_out") or 0) + s_out
            mb["tokens_cached"] = int(mb.get("tokens_cached") or 0) + s_cached
            mb["tokens_reasoning"] = int(mb.get("tokens_reasoning") or 0) + s_reas
            m_sids = mb.setdefault("session_ids", [])
            if sid not in m_sids:
                m_sids.append(sid)
            mb["sessions"] = len(m_sids)
            if float(tok_s or 0.0) > 0:
                mb["speed_sum"] = float(mb.get("speed_sum") or 0.0) + float(tok_s)
                mb["speed_count"] = int(mb.get("speed_count") or 0) + 1
            last_pid, last_mid = pid, mid

        if step_records:
            mkey_last = f"{last_pid}:{last_mid}" if last_pid else (last_mid or "unknown")
            if mkey_last in models:
                models[mkey_last]["tools_run"] = int(models[mkey_last].get("tools_run") or 0) + max(0, int(tools_run or 0))

        migrated_list = ledger.setdefault("migrated_session_ids", [])
        if sid not in migrated_list:
            migrated_list.append(sid)

        _upsert_top_session(
            ledger,
            session_id=sid,
            day_str=today_str,
            title=session_title,
            provider_id=last_pid,
            model_id=last_mid,
            delta_tokens=turn_total_tok,
            duration_secs=duration_secs,
        )
        try:
            _save_ledger_atomic(target_path, ledger)
        except Exception:
            pass


def _compute_streaks(active_days: List[datetime.date], today: datetime.date) -> Tuple[int, int]:
    if not active_days:
        return 0, 0
    days_sorted = sorted(set(active_days))
    longest = 1
    run = 1
    for i in range(1, len(days_sorted)):
        if (days_sorted[i] - days_sorted[i - 1]).days == 1:
            run += 1
            if run > longest:
                longest = run
        else:
            run = 1

    day_set = set(days_sorted)
    cursor = today if today in day_set else (today - datetime.timedelta(days=1))
    current = 0
    while cursor in day_set:
        current += 1
        cursor -= datetime.timedelta(days=1)
    return current, longest


def compute_usage_stats(
    sessions_dir: str,
    year: Optional[int] = None,
    settings: Any = None,
    stats_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Compute annual & global metrics directly from the persistent app/usage_stats.json ledger."""
    today = datetime.date.today()
    ledger = ensure_migrated(sessions_dir, stats_path=stats_path)
    days_map: Dict[str, Dict[str, Any]] = ledger.get("days") or {}

    parsed_days: List[Tuple[datetime.date, Dict[str, Any]]] = []
    for day_str, db in days_map.items():
        try:
            d_obj = datetime.date.fromisoformat(day_str)
            parsed_days.append((d_obj, db))
        except Exception:
            continue

    available_years = sorted({d.year for d, _ in parsed_days}) or [today.year]
    selected_year = year if (year in available_years) else available_years[-1]
    year_days = [(d, db) for d, db in parsed_days if d.year == selected_year]

    year_total_days = 366 if calendar.isleap(selected_year) else 365
    if selected_year == today.year:
        bottom_date_label = today.strftime("%b %d, %Y")
    else:
        bottom_date_label = str(selected_year)

    daily_tokens: Dict[datetime.date, int] = {}
    daily_sessions: Dict[datetime.date, int] = {}
    model_buckets: Dict[str, Dict[str, Any]] = {}
    month_buckets: Dict[int, Dict[str, Any]] = {}
    weekday_buckets: Dict[int, Dict[str, Any]] = {wd: {"tokens": 0, "sessions": 0} for wd in range(7)}

    total_in = 0
    total_out = 0
    total_cached = 0
    total_reasoning = 0
    sessions_count = 0
    messages_count = 0
    tools_run = 0
    longest_session_secs = 0.0
    speed_sum = 0.0
    speed_cnt = 0

    for d_obj, db in year_days:
        d_in = int(db.get("tokens_in") or 0)
        d_out = int(db.get("tokens_out") or 0)
        d_cached = int(db.get("tokens_cached") or 0)
        d_reas = int(db.get("tokens_reasoning") or 0)
        d_tot = d_in + d_out
        d_ses = int(db.get("sessions") or len(db.get("session_ids") or []) or 0)

        daily_tokens[d_obj] = d_tot
        daily_sessions[d_obj] = d_ses

        mb_m = month_buckets.setdefault(d_obj.month, {"tokens": 0, "sessions": 0, "days": set()})
        mb_m["tokens"] += d_tot
        mb_m["sessions"] += d_ses
        if d_ses > 0 or d_tot > 0:
            mb_m["days"].add(d_obj)

        wb = weekday_buckets[d_obj.weekday()]
        wb["tokens"] += d_tot
        wb["sessions"] += d_ses

        total_in += d_in
        total_out += d_out
        total_cached += d_cached
        total_reasoning += d_reas
        sessions_count += d_ses
        messages_count += int(db.get("messages") or 0)
        tools_run += int(db.get("tools_run") or 0)
        longest_session_secs = max(longest_session_secs, float(db.get("longest_session_secs") or 0.0))
        speed_sum += float(db.get("speed_sum") or 0.0)
        speed_cnt += int(db.get("speed_count") or 0)

        for _mkey, m_entry in (db.get("models") or {}).items():
            if not isinstance(m_entry, dict):
                continue
            label = _resolve_model_label(
                str(m_entry.get("model_id") or ""),
                str(m_entry.get("provider_id") or ""),
                settings=settings,
            )
            mb = model_buckets.setdefault(label, {
                "name": label,
                "sessions": 0,
                "tokens_in": 0,
                "tokens_out": 0,
                "tokens_cached": 0,
                "tokens_reasoning": 0,
                "total_tokens": 0,
                "speed_sum": 0.0,
                "speed_count": 0,
            })
            m_in = int(m_entry.get("tokens_in") or 0)
            m_out = int(m_entry.get("tokens_out") or 0)
            mb["tokens_in"] += m_in
            mb["tokens_out"] += m_out
            mb["tokens_cached"] += int(m_entry.get("tokens_cached") or 0)
            mb["tokens_reasoning"] += int(m_entry.get("tokens_reasoning") or 0)
            mb["total_tokens"] += (m_in + m_out)
            mb["sessions"] += int(m_entry.get("sessions") or len(m_entry.get("session_ids") or []) or 0)
            mb["speed_sum"] += float(m_entry.get("speed_sum") or 0.0)
            mb["speed_count"] += int(m_entry.get("speed_count") or 0)

    total_tokens = total_in + total_out
    active_days_list = sorted(d for d, s in daily_sessions.items() if s > 0 or daily_tokens.get(d, 0) > 0)
    all_active_days = sorted(d for d, db in parsed_days if int(db.get("sessions") or 0) > 0 or int(db.get("tokens_in") or 0) + int(db.get("tokens_out") or 0) > 0)

    if selected_year == today.year:
        current_streak, best_streak = _compute_streaks(all_active_days, today)
    else:
        _, best_streak = _compute_streaks(active_days_list, today)
        current_streak = 0

    most_active_day = "—"
    most_active_day_tokens = 0
    if daily_tokens:
        best_d = max(daily_tokens.keys(), key=lambda dd: (daily_tokens[dd], daily_sessions.get(dd, 0)))
        most_active_day = best_d.strftime("%b %d")
        most_active_day_tokens = daily_tokens[best_d]

    models_list: List[Dict[str, Any]] = []
    denom = max(1, total_tokens)
    for mb in model_buckets.values():
        sc = int(mb["speed_count"] or 0)
        models_list.append({
            "name": mb["name"],
            "sessions": mb["sessions"],
            "tokens_in": mb["tokens_in"],
            "tokens_out": mb["tokens_out"],
            "tokens_cached": mb["tokens_cached"],
            "tokens_reasoning": mb["tokens_reasoning"],
            "total_tokens": mb["total_tokens"],
            "pct": (mb["total_tokens"] / denom * 100.0) if total_tokens > 0 else 0.0,
            "avg_tok_s": (mb["speed_sum"] / sc) if sc > 0 else 0.0,
        })
    models_list.sort(key=lambda x: (-x["total_tokens"], -x["sessions"], x["name"]))
    favorite_model = models_list[0]["name"] if models_list else "—"

    max_month = today.month if selected_year == today.year else 12
    max_m_tok = max([v["tokens"] for v in month_buckets.values()] or [1])
    monthly_list: List[Dict[str, Any]] = []
    for m_num in range(1, max_month + 1):
        entry = month_buckets.get(m_num) or {"tokens": 0, "sessions": 0, "days": set()}
        tok_v = int(entry["tokens"])
        monthly_list.append({
            "month": m_num,
            "label": datetime.date(selected_year, m_num, 1).strftime("%b"),
            "tokens": tok_v,
            "sessions": int(entry["sessions"]),
            "active_days": len(entry["days"]),
            "pct": (tok_v / max_m_tok * 100.0) if max_m_tok > 0 else 0.0,
        })

    wd_names = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    max_wd_tok = max([v["tokens"] for v in weekday_buckets.values()] or [1])
    weekdays_list: List[Dict[str, Any]] = []
    for wd in range(7):
        entry = weekday_buckets[wd]
        tok_v = int(entry["tokens"])
        weekdays_list.append({
            "day_idx": wd,
            "label": wd_names[wd],
            "tokens": tok_v,
            "sessions": int(entry["sessions"]),
            "pct": (tok_v / max_wd_tok * 100.0) if max_wd_tok > 0 else 0.0,
        })

    top_sessions: List[Dict[str, Any]] = []
    for item in (ledger.get("top_sessions") or []):
        if not isinstance(item, dict):
            continue
        day_s = str(item.get("day") or "")
        try:
            d_obj = datetime.date.fromisoformat(day_s)
        except Exception:
            continue
        if d_obj.year != selected_year:
            continue
        top_sessions.append({
            "title": str(item.get("title") or "Session"),
            "date": d_obj.strftime("%b %d"),
            "model": _resolve_model_label(
                str(item.get("model_id") or ""),
                str(item.get("provider_id") or ""),
                settings=settings,
            ),
            "total_tokens": int(item.get("total_tokens") or 0),
            "duration_secs": float(item.get("duration_secs") or 0.0),
        })
        if len(top_sessions) >= 8:
            break

    io_sum = max(1, total_in + total_out)
    return {
        "selected_year": selected_year,
        "available_years": available_years,
        "bottom_date_label": bottom_date_label,
        "total_tokens": total_tokens,
        "tokens_in": total_in,
        "tokens_out": total_out,
        "tokens_cached": total_cached,
        "tokens_reasoning": total_reasoning,
        "input_pct": (total_in / io_sum * 100.0) if (total_in + total_out) > 0 else 0.0,
        "output_pct": (total_out / io_sum * 100.0) if (total_in + total_out) > 0 else 0.0,
        "avg_tokens_per_session": total_tokens // max(1, sessions_count),
        "sessions_count": sessions_count,
        "messages_count": messages_count,
        "tools_run": tools_run,
        "avg_tok_s": (speed_sum / speed_cnt) if speed_cnt > 0 else 0.0,
        "active_days": len(active_days_list),
        "year_total_days": year_total_days,
        "best_streak": best_streak,
        "current_streak": current_streak,
        "longest_session_secs": longest_session_secs,
        "most_active_day": most_active_day,
        "most_active_day_tokens": most_active_day_tokens,
        "favorite_model": favorite_model,
        "daily_tokens": daily_tokens,
        "daily_sessions": daily_sessions,
        "models": models_list,
        "monthly": monthly_list,
        "weekdays": weekdays_list,
        "top_sessions": top_sessions,
    }


_PIXEL_GLYPHS: Dict[str, Tuple[str, ...]] = {
    "0": ("█████", "██ ██", "██ ██", "██ ██", "█████"),
    "1": (" ███ ", "  ██ ", "  ██ ", "  ██ ", "█████"),
    "2": ("█████", "   ██", "█████", "██   ", "█████"),
    "3": ("█████", "   ██", " ████", "   ██", "█████"),
    "4": ("██ ██", "██ ██", "█████", "   ██", "   ██"),
    "5": ("█████", "██   ", "█████", "   ██", "█████"),
    "6": ("█████", "██   ", "█████", "██ ██", "█████"),
    "7": ("█████", "   ██", "  ██ ", " ██  ", " ██  "),
    "8": ("█████", "██ ██", "█████", "██ ██", "█████"),
    "9": ("█████", "██ ██", "█████", "   ██", "█████"),
    ".": ("  ", "  ", "  ", "  ", "██"),
    "K": ("██  ██", "██ ██ ", "████  ", "██ ██ ", "██  ██"),
    "M": ("██   ██", "███ ███", "██ █ ██", "██   ██", "██   ██"),
    "B": ("█████ ", "██  ██", "█████ ", "██  ██", "█████ "),
}


def render_big_tokens(label: str) -> Text:
    """Render compact token count string as crisp 5-row Unicode pixel blocks."""
    s = str(label or "0").strip().upper()
    chars = [ch for ch in s if ch in _PIXEL_GLYPHS] or ["0"]
    out = Text(no_wrap=True)
    for row_idx in range(5):
        for ci, ch in enumerate(chars):
            glyph = _PIXEL_GLYPHS[ch][row_idx]
            style = "bold #58a6ff" if ch in ("K", "M", "B") else "bold #ffffff"
            out.append(glyph, style=style)
            if ci < len(chars) - 1:
                out.append("  ")
        if row_idx < 4:
            out.append("\n")
    return out


def render_year_heatmap_rich(
    year: int,
    daily_tokens: Dict[datetime.date, int],
    daily_sessions: Optional[Dict[datetime.date, int]] = None,
    max_weeks: int = 53,
) -> Text:
    """Render calendar year heatmap up to today (current year) or Dec 31 (past years)."""
    today = datetime.date.today()
    jan1 = datetime.date(year, 1, 1)
    dec31 = datetime.date(year, 12, 31)
    end_day = min(today, dec31) if year >= today.year else dec31

    start_monday = jan1 - datetime.timedelta(days=jan1.weekday())
    end_monday = end_day - datetime.timedelta(days=end_day.weekday())
    total_weeks = max(1, ((end_monday - start_monday).days // 7) + 1)

    max_weeks = max(12, int(max_weeks or 53))
    if total_weeks > max_weeks:
        start_monday = end_monday - datetime.timedelta(weeks=max_weeks - 1)
        total_weeks = max_weeks

    grid_vals: List[List[int]] = [[0] * total_weeks for _ in range(7)]
    max_val = 0
    for w in range(total_weeks):
        for r in range(7):
            d = start_monday + datetime.timedelta(days=w * 7 + r)
            if d.year != year or d > end_day:
                val = -1
            else:
                tok = int((daily_tokens or {}).get(d, 0) or 0)
                ses = int((daily_sessions or {}).get(d, 0) or 0)
                val = tok if tok > 0 else (1 if ses > 0 else 0)
                if val > max_val:
                    max_val = val
            grid_vals[r][w] = val

    month_chars = [" "] * (total_weeks * 2)
    last_label_pos = -4
    seen_months = set()
    for w in range(total_weeks):
        week_days = [start_monday + datetime.timedelta(days=w * 7 + r) for r in range(7)]
        valid_days = [wd for wd in week_days if wd.year == year and wd <= end_day]
        if not valid_days:
            continue
        target_m = None
        for wd in valid_days:
            if wd.day == 1:
                target_m = wd.month
                break
        if target_m is None and w == 0:
            target_m = valid_days[0].month
        if target_m is not None and target_m not in seen_months:
            pos = w * 2
            if pos - last_label_pos >= 4:
                lbl = datetime.date(year, target_m, 1).strftime("%b")
                if pos + len(lbl) <= len(month_chars):
                    for ci, ch in enumerate(lbl):
                        month_chars[pos + ci] = ch
                    last_label_pos = pos
                    seen_months.add(target_m)

    txt = Text(no_wrap=True)
    txt.append("    ")
    txt.append("".join(month_chars).rstrip() + "\n", style="#6e7681")

    day_labels = ["M", "T", "W", "T", "F", "S", "S"]
    palette = ["#1c2d45", "#254e82", "#58a6ff", "#a5d6ff"]

    for r in range(7):
        txt.append(f" {day_labels[r]}  ", style="#6e7681")
        for w in range(total_weeks):
            v = grid_vals[r][w]
            if v < 0:
                txt.append("  ")
            elif v == 0:
                txt.append("· ", style="#3a424d")
            else:
                ratio = (v / max_val) if max_val > 0 else 0.25
                if ratio >= 0.75:
                    col = palette[3]
                elif ratio >= 0.45:
                    col = palette[2]
                elif ratio >= 0.18:
                    col = palette[1]
                else:
                    col = palette[0]
                txt.append("■ ", style=col)
        if r < 6:
            txt.append("\n")

    return txt
