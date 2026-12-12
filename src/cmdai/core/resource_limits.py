import json
import os
from typing import Any, Dict, List, Optional, Tuple

import psutil

try:
    from gguf import GGUFReader
except ImportError:
    GGUFReader = None

COMPACTION_THRESHOLD = 0.97
METADATA_CACHE_FILE = "cache/models_metadata_cache.json"

# Used only when nobody has published a window for the model - not one lookup
# answered, no file to read, no provider plugin to ask. Named so that the places
# which display it can say "not known" instead of presenting a guess as a fact,
# which is what a bare `32_768` in a return statement did.
FALLBACK_CONTEXT_LIMIT = 32_768


def _get_metadata_cache_path() -> str:
    here = os.path.dirname(os.path.abspath(__file__))
    project_root = os.path.dirname(os.path.dirname(os.path.dirname(here)))
    cache_path = os.path.join(project_root, METADATA_CACHE_FILE)
    os.makedirs(os.path.dirname(cache_path), exist_ok=True)
    return cache_path


def load_model_metadata_cache() -> Dict[str, Any]:
    path = _get_metadata_cache_path()
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {}


def save_model_metadata(
    model_id: str,
    provider_id: str,
    context_length: int,
    source: str = "provider_api",
) -> None:
    if context_length <= 0:
        return
    cache = load_model_metadata_cache()
    key = f"{provider_id}:{model_id}".lower()
    entry = {"context_length": int(context_length), "source": str(source or "provider_api")}
    cache[key] = entry
    cache[model_id.lower()] = entry
    short = model_id.split("/")[-1].lower()
    cache[short] = entry
    path = _get_metadata_cache_path()
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(cache, f, indent=2)
    except Exception:
        pass


_GGUF_META_CACHE: Dict[str, Dict[str, Any]] = {}
_LIVE_CONTEXT_LIMITS: Dict[str, Tuple[int, float]] = {}


def record_live_context_limit(provider_id: str, model_id: str, context_length: int) -> None:
    """Store live max context reported directly by an API server (e.g. LocalLLMAPI)."""
    import time

    if int(context_length or 0) <= 0:
        return
    key = f"{provider_id}:{model_id}".lower()
    _LIVE_CONTEXT_LIMITS[key] = (int(context_length), time.time())
    save_model_metadata(model_id, provider_id, int(context_length), source="live")


def get_live_context_limit(provider_id: str, model_id: str, max_age: float = 30.0) -> int:
    import time

    key = f"{provider_id}:{model_id}".lower()
    entry = _LIVE_CONTEXT_LIMITS.get(key)
    if not entry:
        return 0
    val, ts = entry
    if max_age > 0 and (time.time() - ts) > max_age:
        return 0
    return int(val) if val > 0 else 0


def _gguf_field_text(field) -> str:
    try:
        raw = field.parts[field.data[0]] if field.data else b""
        if isinstance(raw, (bytes, bytearray)):
            return raw.decode("utf-8", errors="ignore")
        if hasattr(raw, "tobytes"):
            return raw.tobytes().decode("utf-8", errors="ignore")
        if hasattr(raw, "__iter__"):
            return bytes(raw).decode("utf-8", errors="ignore")
        return str(raw)
    except Exception:
        return ""


def _gguf_field_int(field) -> Optional[int]:
    try:
        raw = field.parts[field.data[0]] if field.data else None
        if raw is None:
            return None
        if isinstance(raw, (bytes, bytearray)):
            return int.from_bytes(bytes(raw)[:8], "little")
        if hasattr(raw, "tobytes"):
            return int.from_bytes(raw.tobytes()[:8], "little")
        if hasattr(raw, "__iter__"):
            return int.from_bytes(bytes(raw)[:8], "little")
        return int(raw)
    except Exception:
        return None


def find_local_model_file(model_id: str, models_dir: str = "", workdir: str = "") -> str:
    """Find a model file. Delegates to core.model_paths.

    This used to carry its own candidate list, including four hardcoded
    D:/E:/C: paths under a "CMDAI CODE" name with a space in it. Those
    stopped matching when the checkout moved to E:\\CMDAI-CODE and the
    guessing had been dead weight since, hidden behind a candidate that
    happened to work.
    """
    from .model_paths import resolve_model_file
    return resolve_model_file(model_id, models_dir=models_dir, workdir=workdir)


def _read_gguf_header_binary(gguf_path: str) -> Dict[str, Any]:
    """Pure-Python GGUF binary header reader so metadata works even without `gguf` package."""
    import struct
    out: Dict[str, Any] = {}
    try:
        with open(gguf_path, "rb") as f:
            magic = f.read(4)
            if magic != b"GGUF":
                return out
            ver_b = f.read(4)
            if len(ver_b) < 4:
                return out
            version = struct.unpack("<I", ver_b)[0]
            if version == 1:
                counts_b = f.read(8)
                if len(counts_b) < 8:
                    return out
                _, kv_count = struct.unpack("<II", counts_b)
                u64_len = False
            else:
                counts_b = f.read(16)
                if len(counts_b) < 16:
                    return out
                _, kv_count = struct.unpack("<QQ", counts_b)
                u64_len = True

            def _read_len() -> int:
                b = f.read(8 if u64_len else 4)
                return struct.unpack("<Q" if u64_len else "<I", b)[0]

            def _read_str() -> str:
                n = _read_len()
                return f.read(n).decode("utf-8", errors="ignore")

            scalar_fmt = {
                0: ("<B", 1),
                1: ("<b", 1),
                2: ("<H", 2),
                3: ("<h", 2),
                4: ("<I", 4),
                5: ("<i", 4),
                6: ("<f", 4),
                7: ("<?", 1),
                10: ("<Q", 8),
                11: ("<q", 8),
                12: ("<d", 8),
            }

            def _skip_or_read_val(vtype: int, keep: bool):
                if vtype in scalar_fmt:
                    fmt, sz = scalar_fmt[vtype]
                    raw = f.read(sz)
                    return struct.unpack(fmt, raw)[0] if keep else None
                if vtype == 8:
                    n = _read_len()
                    if keep:
                        return f.read(n).decode("utf-8", errors="ignore")
                    f.seek(n, os.SEEK_CUR)
                    return None
                if vtype == 9:
                    elem_t = struct.unpack("<I", f.read(4))[0]
                    arr_n = _read_len()
                    if elem_t in scalar_fmt:
                        _, sz = scalar_fmt[elem_t]
                        f.seek(sz * arr_n, os.SEEK_CUR)
                    else:
                        for _ in range(arr_n):
                            _skip_or_read_val(elem_t, False)
                    return None
                raise ValueError(f"Unknown GGUF value type: {vtype}")

            for _ in range(min(int(kv_count), 512)):
                key = _read_str()
                key_low = key.lower()
                if (
                    key_low.startswith("clip.")
                    or "vision" in key_low
                    or "mmproj" in key_low
                    or "image_newline" in key_low
                    or "patch_embd" in key_low
                ):
                    out["__has_vision_keys__"] = True
                vtype = struct.unpack("<I", f.read(4))[0]
                want = (
                    key == "general.architecture"
                    or key == "tokenizer.chat_template"
                    or key.endswith(".context_length")
                    or key.endswith(".block_count")
                    or key.endswith(".attention.head_count_kv")
                    or key.endswith(".attention.key_length")
                    or key.endswith(".embedding_length")
                    or key.endswith(".attention.head_count")
                )
                val = _skip_or_read_val(vtype, want)
                if want and val is not None:
                    out[key] = val
    except Exception:
        pass
    return out


def read_gguf_metadata(gguf_path: str) -> Dict[str, Any]:
    if not gguf_path:
        return {
            "n_ctx_train": 8192,
            "file_size_gb": 0.0,
            "arch": "unknown",
            "n_layer": None,
            "n_head_kv": None,
            "n_embd_head_k": None,
            "estimated": True,
        }
    abs_path = os.path.abspath(gguf_path)
    if abs_path in _GGUF_META_CACHE:
        return _GGUF_META_CACHE[abs_path]

    result: Dict[str, Any] = {
        "n_ctx_train": 8192,
        "file_size_gb": 0.0,
        "arch": "unknown",
        "n_layer": None,
        "n_head_kv": None,
        "n_embd_head_k": None,
        "estimated": True,
    }
    if not os.path.exists(gguf_path):
        return result

    try:
        result["file_size_gb"] = os.path.getsize(gguf_path) / (1024**3)
    except Exception:
        pass

    if GGUFReader:
        try:
            reader = GGUFReader(gguf_path)
            fields = reader.fields
            arch_f = fields.get("general.architecture")
            arch = _gguf_field_text(arch_f).strip().lower() if arch_f is not None else ""
            if arch:
                result["arch"] = arch
                ctx_f = fields.get(f"{arch}.context_length")
                ctx = _gguf_field_int(ctx_f) if ctx_f is not None else None
                if ctx and ctx > 0:
                    result["n_ctx_train"] = ctx
                layer_f = fields.get(f"{arch}.block_count")
                layer = _gguf_field_int(layer_f) if layer_f is not None else None
                if layer and layer > 0:
                    result["n_layer"] = layer
                kv_f = fields.get(f"{arch}.attention.head_count_kv")
                kv = _gguf_field_int(kv_f) if kv_f is not None else None
                if kv and kv > 0:
                    result["n_head_kv"] = kv
                key_f = fields.get(f"{arch}.attention.key_length")
                key = _gguf_field_int(key_f) if key_f is not None else None
                if key and key > 0:
                    result["n_embd_head_k"] = key
                if result["n_embd_head_k"] is None:
                    emb_f = fields.get(f"{arch}.embedding_length")
                    head_f = fields.get(f"{arch}.attention.head_count")
                    emb = _gguf_field_int(emb_f) if emb_f is not None else None
                    heads = _gguf_field_int(head_f) if head_f is not None else None
                    if emb and heads:
                        result["n_embd_head_k"] = emb // heads
            if result["arch"] != "unknown" and result["n_ctx_train"] != 8192:
                result["estimated"] = False
            elif result["n_layer"] is not None:
                result["estimated"] = False
        except Exception:
            pass

    if result["estimated"]:
        raw_hdr = _read_gguf_header_binary(gguf_path)
        arch = str(raw_hdr.get("general.architecture") or "").strip().lower()
        if arch:
            result["arch"] = arch
            ctx = raw_hdr.get(f"{arch}.context_length")
            if isinstance(ctx, int) and ctx > 0:
                result["n_ctx_train"] = ctx
            layer = raw_hdr.get(f"{arch}.block_count")
            if isinstance(layer, int) and layer > 0:
                result["n_layer"] = layer
            kv = raw_hdr.get(f"{arch}.attention.head_count_kv")
            if isinstance(kv, int) and kv > 0:
                result["n_head_kv"] = kv
            key_l = raw_hdr.get(f"{arch}.attention.key_length")
            if isinstance(key_l, int) and key_l > 0:
                result["n_embd_head_k"] = key_l
            if result["n_embd_head_k"] is None:
                emb = raw_hdr.get(f"{arch}.embedding_length")
                heads = raw_hdr.get(f"{arch}.attention.head_count")
                if isinstance(emb, int) and isinstance(heads, int) and heads > 0:
                    result["n_embd_head_k"] = emb // heads
            if result["n_layer"] is not None or result["n_ctx_train"] != 8192:
                result["estimated"] = False

    _GGUF_META_CACHE[abs_path] = result
    return result


def resolve_effective_kv_cache_type(
    meta: Optional[Dict[str, Any]] = None,
    kv_cache_type: Optional[str] = None,
    flash_attn: Optional[bool] = None,
) -> str:
    """Resolve 'auto' | 'f16' | 'q8_0' | 'q4_0' into a concrete KV cache dtype."""
    if kv_cache_type is None or flash_attn is None:
        try:
            from .settings import get_settings
            cfg = get_settings().config
            if kv_cache_type is None:
                kv_cache_type = str(cfg.get("kv_cache_type", "auto") or "auto")
            if flash_attn is None:
                flash_attn = bool(cfg.get("flash_attn", True))
        except Exception:
            kv_cache_type = kv_cache_type or "auto"
            flash_attn = True if flash_attn is None else bool(flash_attn)

    norm_kv = str(kv_cache_type or "auto").strip().lower()
    if not flash_attn:
        return "f16"
    if norm_kv in ("f16", "q8_0", "q4_0"):
        return norm_kv

    # Auto-detect based on available RAM after loading model weights
    m = meta or {}
    train_ctx = int(m.get("n_ctx_train", 8192) or 8192)
    target_ctx = min(32768, train_ctx)
    model_size_gb = float(m.get("file_size_gb", 0.0) or 0.0)
    try:
        available_gb = psutil.virtual_memory().available / (1024**3)
    except Exception:
        return "f16"
    cache_budget_bytes = max(0.5, available_gb - model_size_gb) * 0.70 * (1024**3)

    for candidate, bpt in (("f16", 2.0), ("q8_0", 1.0), ("q4_0", 0.5)):
        need_bytes = target_ctx * estimate_kv_cache_bytes_per_token(m, dtype_bytes=bpt)
        if need_bytes <= cache_budget_bytes:
            return candidate
    return "q4_0"


def _kv_cache_dtype_bytes(
    kv_cache_type: Optional[str] = None,
    flash_attn: Optional[bool] = None,
    meta: Optional[Dict[str, Any]] = None,
) -> float:
    eff = resolve_effective_kv_cache_type(meta=meta, kv_cache_type=kv_cache_type, flash_attn=flash_attn)
    if eff == "q8_0":
        return 1.0
    if eff == "q4_0":
        return 0.5
    return 2.0


def estimate_kv_cache_bytes_per_token(meta: Dict[str, Any], dtype_bytes: Optional[float] = None) -> int:
    bpt = float(dtype_bytes) if dtype_bytes is not None else _kv_cache_dtype_bytes()
    n_layer = meta.get("n_layer")
    n_head_kv = meta.get("n_head_kv")
    n_embd_head_k = meta.get("n_embd_head_k")
    if n_layer and n_head_kv and n_embd_head_k:
        return max(1, int(2 * int(n_layer) * int(n_head_kv) * int(n_embd_head_k) * bpt))
    return max(1, int(256 * 1024 * (bpt / 2.0)))


def estimate_model_memory(gguf_path: str, n_ctx: int = 4096) -> Dict[str, float]:
    meta = read_gguf_metadata(gguf_path)
    weights_gb = meta["file_size_gb"]

    kv_cache_gb = n_ctx * estimate_kv_cache_bytes_per_token(meta) / (1024**3)
    total_gb = weights_gb + kv_cache_gb

    vm = psutil.virtual_memory()
    total_sys_gb = vm.total / (1024**3)
    available_sys_gb = vm.available / (1024**3)

    return {
        "weights_gb": round(weights_gb, 2),
        "kv_cache_gb": round(kv_cache_gb, 2),
        "total_required_gb": round(total_gb, 2),
        "system_total_gb": round(total_sys_gb, 1),
        "system_available_gb": round(available_sys_gb, 1),
        "fits_comfortably": (available_sys_gb - total_gb) >= 2.0,
    }


def extract_model_context_length(item: Dict[str, Any]) -> int:
    """Extract context window size from diverse API / custom provider `/models` JSON objects."""
    if not isinstance(item, dict):
        return 0
    for k in (
        "max_usable_context",
        "context_length",
        "context_window",
        "max_model_len",
        "max_context_length",
        "max_input_tokens",
        "input_token_limit",
        "max_seq_len",
        "n_ctx",
    ):
        val = item.get(k)
        if isinstance(val, (int, float)) and int(val) > 0:
            return int(val)
    lim = item.get("limit")
    if isinstance(lim, dict):
        c_val = lim.get("context")
        if isinstance(c_val, (int, float)) and int(c_val) > 0:
            return int(c_val)
    top_p = item.get("top_provider")
    if isinstance(top_p, dict):
        c_val = top_p.get("context_length")
        if isinstance(c_val, (int, float)) and int(c_val) > 0:
            return int(c_val)
    return 0


def _normalize_model_key(s: str) -> str:
    import re
    low = (s or "").strip().lower()
    if ":" in low:
        head, tail = low.split(":", 1)
        if tail in ("free", "extended", "beta", "nitro", "thinking", "online"):
            low = head
    low = re.sub(r"-20\d{6}$", "", low)
    low = re.sub(r"-latest$", "", low)
    return re.sub(r"[^a-z0-9]", "", low)


def _lookup_metadata_entry(
    cache: Dict[str, Any], provider_id: str, model_id: str
) -> Tuple[int, str]:
    """Return ``(context_length, source)`` for a cached model, or ``(0, "")``."""
    if not cache or not model_id:
        return 0, ""
    key = f"{provider_id}:{model_id}".lower()
    low_id = (model_id or "").lower()
    short_id = low_id.split("/")[-1] if low_id else ""

    def _entry_for(cand: str) -> Tuple[int, str]:
        val = cache.get(cand)
        if not isinstance(val, dict):
            return 0, ""
        clen = int(val.get("context_length") or 0)
        if clen <= 0:
            return 0, ""
        return clen, str(val.get("source") or "")

    for cand_k in (key, low_id, short_id):
        if not cand_k:
            continue
        clen, source = _entry_for(cand_k)
        if clen:
            return clen, source

    target_norm = _normalize_model_key(short_id or low_id)
    if not target_norm:
        return 0, ""

    for k, val in cache.items():
        if not isinstance(val, dict):
            continue
        clen = int(val.get("context_length") or 0)
        if clen <= 0:
            continue
        k_tail = k.split(":", 1)[-1] if ":" in k else k
        k_short = k_tail.split("/")[-1]
        if _normalize_model_key(k_short) == target_norm or _normalize_model_key(k_tail) == target_norm:
            return clen, str(val.get("source") or "")
    return 0, ""


def _lookup_in_metadata_cache(cache: Dict[str, Any], provider_id: str, model_id: str) -> int:
    return _lookup_metadata_entry(cache, provider_id, model_id)[0]


def _known_family_context_limit(model_id: str) -> int:
    """Return known context window for major published model families when offline or on custom providers."""
    low = (model_id or "").strip().lower().split("/")[-1]
    if not low:
        return 0
    # Model-specific large windows must come before the family prefixes below.
    if low.startswith(("llama-4-scout", "llama4-scout", "llama-4-scout-17b")):
        return 10_485_760
    if low.startswith(("llama-4-maverick", "llama4-maverick")):
        return 1_048_576
    if low.startswith(("llama-4", "llama4")):
        return 1_048_576
    if any(low.startswith(p) for p in ("gemini-1.5", "gemini-2.", "gemini-2-", "gemini-3", "gemini-exp", "gemini-pro-1.5", "gemini-flash-1.5")):
        return 1_048_576
    if any(low.startswith(p) for p in ("claude-3", "claude-4", "claude-sonnet-4", "claude-opus-4", "claude-haiku-4")):
        return 200_000
    if any(low.startswith(p) for p in ("gpt-4.1", "gpt-5", "o3", "o4")):
        return 1_047_576
    if any(low.startswith(p) for p in ("o1", "gpt-4o", "gpt-4-turbo", "gpt-4.5")):
        return 128_000
    if low.startswith("deepseek-v4"):
        return 1_000_000
    if any(low.startswith(p) for p in ("deepseek-chat", "deepseek-reasoner", "deepseek-r1", "deepseek-v3", "grok-3", "grok-2", "llama-3.1", "llama-3.2", "llama-3.3")):
        return 128_000
    if any(low.startswith(p) for p in ("qwen3", "qwen-3")):
        return 131_072
    if any(low.startswith(p) for p in ("qwen2.5", "qwen-2.5", "qwq", "codestral", "mistral-small", "mistral-large", "mixtral-8x7b", "command-r")):
        return 32_768
    return 0


def published_context_limit_info(model_id: str, provider_id: str = "") -> Tuple[int, str]:
    """The model's real window and where it came from.

    models.dev is preferred over a cached answer, and a known-family value is
    marked ``"family"`` so it is never written to the cache as if a provider had
    published it. That is what kept a guessed 32k/128k/1M value stuck after the
    real model later reported a larger window (e.g. 10M).
    """
    try:
        from . import model_catalog

        facts = model_catalog.lookup(provider_id, model_id)
        if facts is not None and facts.context_limit:
            return int(facts.context_limit), "catalog"
    except Exception:
        pass

    try:
        from . import model_catalog

        facts_any = model_catalog.lookup_any_provider(model_id, preferred_provider_id=provider_id)
        if facts_any is not None and facts_any.context_limit:
            return int(facts_any.context_limit), "catalog"
    except Exception:
        pass

    try:
        from .capabilities import get_model_capability

        cap = get_model_capability(model_id, provider_id=provider_id)
        if cap is not None and cap.context_limit and cap.source not in ("name_heuristic", "unknown"):
            return int(cap.context_limit), str(cap.source or "registered")
    except Exception:
        pass

    cached, cached_src = _lookup_metadata_entry(load_model_metadata_cache(), provider_id, model_id)
    if cached and cached_src not in ("family", "guess"):
        return cached, (cached_src or "cache")

    fam = _known_family_context_limit(model_id)
    if fam:
        return fam, "family"

    return 0, ""


def published_context_limit(model_id: str, provider_id: str = "") -> int:
    """The model's real window, as somebody who knows has published it (0 if unknown)."""
    return published_context_limit_info(model_id, provider_id)[0]


def resolve_context_limit(
    model_id: str,
    provider_id: str = "openrouter",
    model_path: Optional[str] = None,
    api_key: str = "",
    models_dir: str = "",
    workdir: str = "",
) -> Tuple[int, bool, str]:
    """Return `(context_limit, is_known, source)` for local GGUF, API, and custom providers.

    `is_known` is True whenever the window was obtained from a real source (GGUF
    header, provider `/models` metadata cache, models.dev catalog, or provider API),
    so a model whose genuine window is 32,768 is never mislabelled as an unknown
    fallback.
    """
    if provider_id == "local_gguf" or (
        not provider_id and ((model_path and os.path.exists(model_path)) or str(model_id or "").lower().endswith(".gguf"))
    ):
        path = ""
        if model_path and os.path.exists(model_path) and os.path.isfile(model_path):
            path = os.path.abspath(model_path)
        else:
            path = find_local_model_file(model_id, models_dir=models_dir, workdir=workdir)
        meta = read_gguf_metadata(path) if path else {
            "n_ctx_train": 8192, "file_size_gb": 0.0, "arch": "unknown",
            "n_layer": None, "n_head_kv": None, "n_embd_head_k": None, "estimated": True,
        }
        train_ctx = int(meta.get("n_ctx_train", 8192) or 8192)

        vm = psutil.virtual_memory()
        available_gb = vm.available / (1024**3)

        model_size_gb = float(meta.get("file_size_gb", 0.0) or 0.0)
        ram_after_model = max(0.5, available_gb - model_size_gb)

        cache_budget_gb = ram_after_model * 0.70

        bpt = _kv_cache_dtype_bytes(meta=meta)
        bytes_per_token = estimate_kv_cache_bytes_per_token(meta, dtype_bytes=bpt)
        max_possible_tokens = int(cache_budget_gb * (1024**3) / bytes_per_token)

        dynamic_limit = max(2048, min(train_ctx, max_possible_tokens))
        is_known = not bool(meta.get("estimated", True))
        return dynamic_limit, is_known, ("gguf" if is_known else "gguf_fallback")

    # LocalLLMAPI (and custom HTTP servers) compute dynamic safe context on the server;
    # prefer freshly reported server limit (headers/SSE or live /v1/models) before stale cache.
    live_lim = get_live_context_limit(provider_id, model_id, max_age=30.0)
    if live_lim > 0:
        return live_lim, True, "provider_api"

    is_custom_server = False
    try:
        from .settings import get_settings
        is_custom_server = provider_id in get_settings().get_custom_providers()
    except Exception:
        is_custom_server = False

    if provider_id == "localllmapi" or is_custom_server:
        try:
            import requests
            from .providers import PROVIDERS_CATALOG, build_api_url, resolve_provider_base_url

            pinfo = PROVIDERS_CATALOG.get(provider_id)
            if pinfo:
                if not api_key:
                    try:
                        from .settings import get_settings
                        api_key = get_settings().get_api_key(provider_id)
                    except Exception:
                        api_key = ""
                base_url = resolve_provider_base_url(provider_id, pinfo.base_url)
                headers = {"Accept": "application/json"}
                if api_key:
                    headers["Authorization"] = f"Bearer {api_key}"
                m_url = build_api_url(base_url, pinfo.models_endpoint or "/models")
                p_resp = requests.get(m_url, headers=headers, timeout=1.5)
                if p_resp.status_code == 200:
                    p_data = p_resp.json()
                    items = p_data.get("data") if isinstance(p_data, dict) else None
                    if isinstance(items, list):
                        matched_limit = 0
                        for item in items:
                            if not isinstance(item, dict):
                                continue
                            imid = str(item.get("id") or "").strip()
                            clen = extract_model_context_length(item)
                            if imid and clen > 0:
                                save_model_metadata(imid, provider_id, clen, source="provider_api")
                                if imid.lower() == str(model_id or "").strip().lower():
                                    matched_limit = clen
                        if matched_limit > 0:
                            record_live_context_limit(provider_id, model_id, matched_limit)
                            return matched_limit, True, "provider_api"
        except Exception:
            pass

    published, published_source = published_context_limit_info(model_id, provider_id)
    if published:
        # A family fallback is a guess; do not freeze it in the cache. Real
        # catalog values are safe to keep and make later reads instant.
        if published_source == "catalog":
            save_model_metadata(model_id, provider_id, published, source="catalog")
        return published, True, (published_source or "catalog")

    # Try querying the active provider's own `/models` endpoint (including user-added custom_providers)
    try:
        import requests
        from .providers import PROVIDERS_CATALOG, build_api_url, load_custom_providers, resolve_provider_base_url
        load_custom_providers()
        pinfo = PROVIDERS_CATALOG.get(provider_id)
        if pinfo and pinfo.base_url and pinfo.supports_remote_fetch and provider_id != "openrouter":
            if not api_key:
                try:
                    from .settings import get_settings
                    api_key = get_settings().get_api_key(provider_id)
                except Exception:
                    api_key = ""
            headers = {"Accept": "application/json"}
            if api_key:
                headers["Authorization"] = f"Bearer {api_key}"
            base_url = resolve_provider_base_url(provider_id, pinfo.base_url)
            m_url = build_api_url(base_url, pinfo.models_endpoint or "/models")
            p_resp = requests.get(m_url, headers=headers, timeout=2.5)
            if p_resp.status_code == 200:
                p_data = p_resp.json()
                items = p_data.get("data") if isinstance(p_data, dict) else None
                if isinstance(items, list):
                    for item in items:
                        if not isinstance(item, dict):
                            continue
                        imid = str(item.get("id") or "").strip()
                        clen = extract_model_context_length(item)
                        if imid and clen > 0:
                            save_model_metadata(imid, provider_id, clen, source="provider_api")
                    cache = load_model_metadata_cache()
                    p_limit = _lookup_in_metadata_cache(cache, provider_id, model_id)
                    if p_limit:
                        return p_limit, True, "provider_api"
    except Exception:
        pass

    try:
        import requests
        resp = requests.get("https://openrouter.ai/api/v1/models", timeout=3.0)
        if resp.status_code == 200:
            for item in resp.json().get("data", []):
                imid = str(item.get("id", "")).lower()
                clen = extract_model_context_length(item)
                if imid and clen:
                    cache[imid] = {"context_length": clen, "source": "openrouter_api"}
                    short = imid.split("/")[-1]
                    cache[short] = {"context_length": clen, "source": "openrouter_api"}

            path = _get_metadata_cache_path()
            with open(path, "w", encoding="utf-8") as f:
                json.dump(cache, f, indent=2)

            or_limit = _lookup_in_metadata_cache(cache, provider_id, model_id)
            if or_limit:
                return or_limit, True, "openrouter_api"
    except Exception:
        pass

    return FALLBACK_CONTEXT_LIMIT, False, "fallback"


def get_dynamic_context_limit(
    model_id: str,
    provider_id: str = "openrouter",
    model_path: Optional[str] = None,
    api_key: str = "",
    models_dir: str = "",
    workdir: str = "",
) -> int:
    limit, _, _ = resolve_context_limit(
        model_id=model_id,
        provider_id=provider_id,
        model_path=model_path,
        api_key=api_key,
        models_dir=models_dir,
        workdir=workdir,
    )
    return limit


def should_summarize(current_token_count: int, context_limit: int) -> bool:
    if context_limit <= 0:
        return False
    threshold = int(context_limit * COMPACTION_THRESHOLD)
    return current_token_count >= threshold


def estimate_token_count(messages: List[Dict[str, Any]]) -> int:
    import re
    _B64_IMG_RE = re.compile(r"data:image/[^;]+;base64,[A-Za-z0-9+/=\s]+", re.IGNORECASE)
    total_toks = 0
    for m in (messages or []):
        if not isinstance(m, dict):
            s = str(m or "")
            total_toks += max(len(s.split()) * 4 // 3, len(s) // 4) + 4
            continue
        content = m.get("content", "")
        if isinstance(content, list):
            for part in content:
                if not isinstance(part, dict):
                    ps = str(part or "")
                    total_toks += max(len(ps.split()) * 4 // 3, len(ps) // 4)
                    continue
                ptype = str(part.get("type") or "").lower()
                if ptype in ("image_url", "image"):
                    total_toks += 765
                else:
                    txt = str(part.get("text") or part.get("content") or "")
                    if "data:image/" in txt and ";base64," in txt:
                        n_img = len(_B64_IMG_RE.findall(txt))
                        txt = _B64_IMG_RE.sub("", txt)
                        total_toks += n_img * 765
                    total_toks += max(len(txt.split()) * 4 // 3, len(txt) // 4)
        else:
            c = "" if content is None else str(content)
            if "data:image/" in c and ";base64," in c:
                n_img = len(_B64_IMG_RE.findall(c))
                c = _B64_IMG_RE.sub("", c)
                total_toks += n_img * 765
            total_toks += max(len(c.split()) * 4 // 3, len(c) // 4)

        tcs = m.get("tool_calls")
        if isinstance(tcs, list):
            for tc in tcs:
                if isinstance(tc, dict):
                    fn = tc.get("function") or {}
                    tc_str = f"{fn.get('name', '')} {fn.get('arguments', '')}"
                    total_toks += max(len(tc_str.split()) * 4 // 3, len(tc_str) // 4) + 8
        total_toks += 4
    return max(1, total_toks)


def detect_conversation_language(messages: List[Dict[str, Any]]) -> str:
    user_texts = " ".join(str(m.get("content", "")) for m in messages if m.get("role") == "user").lower()
    pl_markers = (
        " i ", " w ", " z ", " na ", " do ", " nie ", " to ", " jest ", " jak ",
        "plik", "stwórz", "zrób", "popraw", "dodaj", "usuń", "kod", "zobacz", "teraz", "działa"
    )
    score = sum(1 for marker in pl_markers if marker in user_texts)
    return "pl" if score >= 2 else "en"


def prune_message_for_summarization(msg: Dict[str, Any], max_content_len: int = 1600) -> Dict[str, Any]:
    role = msg.get("role", "user")
    content = str(msg.get("content", ""))

    if len(content) > max_content_len:
        head = content[:900]
        tail = content[-500:]
        condensed = f"{head}\n... [TRUNCATED VERBOSE DATA ({len(content) - 1400} chars)] ...\n{tail}"
        return {"role": role, "content": condensed}

    return {"role": role, "content": content}


def build_summarization_payload(
    messages: List[Dict[str, Any]],
    last_modified_files: Optional[List[str]] = None,
    max_budget_tokens: int = 2500,
    todo_list: Optional[List[Any]] = None,
    phase: str = "",
    plan_text: str = "",
    next_step: str = "",
) -> List[Dict[str, Any]]:
    if not messages:
        raw_msgs = []
    elif len(messages) <= 4:
        raw_msgs = [prune_message_for_summarization(m) for m in messages]
    else:
        first_m = prune_message_for_summarization(messages[0])
        recent_m = [prune_message_for_summarization(m, max_content_len=1200) for m in messages[-3:]]
        middle_m = [prune_message_for_summarization(m, max_content_len=400) for m in messages[1:-3]]
        raw_msgs = [first_m] + middle_m + recent_m

    pruned_history = []
    total_tokens = 0
    for m in reversed(raw_msgs):
        m_tok = len(str(m.get("content", "")).split())
        if total_tokens + m_tok <= max_budget_tokens or not pruned_history:
            pruned_history.insert(0, m)
            total_tokens += m_tok
        elif m == raw_msgs[0]:
            pruned_history.insert(0, prune_message_for_summarization(m, max_content_len=300))
            break

    lang = detect_conversation_language(messages)
    context_hint = []
    if last_modified_files:
        unique_files = list(dict.fromkeys(last_modified_files))
        context_hint.append(f"Files modified/touched during this session: {', '.join(unique_files)}")

    if lang == "pl":
        sys_prompt = (
            "Jesteś doświadczonym inżynierem oprogramowania i analitykiem kodu.\n"
            "Twoim zadaniem jest sporządzenie wyczerpującego, konkretnego i naturalnego podsumowania dotychczasowej sesji programistycznej w języku polskim.\n"
            "Wymagania:\n"
            "- Pisz w języku polskim, płynnym tekstem ciągłym w spójnych akapitach.\n"
            "- Nie używaj pustych szablonów, list kontrolnych ani sztywnych nagłówków (np. 'Goal:', 'Deliverables:').\n"
            "- Uwzględnij w podsumowaniu:\n"
            "  1. Co użytkownik zlecił i jaki problem był rozwiązywany.\n"
            "  2. Konkretne pliki, które utworzono lub zmodyfikowano, oraz jakie dokładnie zmiany i funkcjonalności wprowadzono.\n"
            "  3. Wyniki wykonanych testów, diagnostyki czy poleceń oraz naprawione błędy.\n"
            "  4. Aktualny stan projektu oraz bezpośrednie kolejne kroki.\n"
            "- Zachowaj profesjonalny, konkretny i czytelny styl techniczny."
        )
        user_prompt = (
            "Przedstaw spójne, profesjonalne podsumowanie dotychczasowych prac technicznych w języku polskim. "
            "Opisz dokładnie zmienione pliki, podjęte decyzje i aktualny stan projektu w formie płynnych akapitów."
        )
    else:
        sys_prompt = (
            "You are a senior software engineering assistant.\n"
            "Your task is to write a natural, comprehensive summary of this programming session that is technically accurate and fluent.\n"
            "Guidelines:\n"
            "- Write in natural, cohesive prose divided into clear paragraphs.\n"
            "- Do NOT use rigid bullet points, empty templates, or repetitive labels ('Goal:', 'Constraints:').\n"
            "- Clearly cover:\n"
            "  1. The user's primary objectives and project requirements.\n"
            "  2. Concrete files created, edited, or inspected, with the specific changes implemented.\n"
            "  3. Any commands, test runs, syntax checks, and errors resolved.\n"
            "  4. Current status of the codebase and immediate next actions.\n"
            "- Be concise, thorough, and technically precise."
        )
        user_prompt = (
            "Provide a natural, continuous text summary of technical progress so far. "
            "Detail the files modified, key implementation choices, test results, and current project state."
        )

    if context_hint:
        user_prompt = f"{' '.join(context_hint)}\n\n{user_prompt}"

    state_hint: List[str] = []
    if phase:
        state_hint.append(f"Current phase: {phase}.")
    if plan_text.strip():
        state_hint.append(f"Approved plan that MUST be preserved:\n{plan_text.strip()}")
    if todo_list:
        steps = []
        for item in todo_list:
            if isinstance(item, dict):
                text = str(item.get("text") or item.get("step") or "").strip()
                done = bool(item.get("done") or item.get("completed"))
            else:
                text = str(item or "").strip()
                done = False
            if text:
                steps.append(f"[{'x' if done else ' '}] {text}")
        if steps:
            state_hint.append("Checklist that MUST be preserved:\n" + "\n".join(steps))
    if next_step.strip():
        state_hint.append(f"Immediate next step: {next_step.strip()}")
    if state_hint:
        user_prompt = f"{user_prompt}\n\nSession state to carry over:\n" + "\n".join(state_hint)

    return [
        {"role": "system", "content": sys_prompt},
        *pruned_history,
        {"role": "user", "content": user_prompt},
    ]


def is_summarization_error_text(text: str) -> bool:
    s = str(text or "").strip()
    if not s:
        return True
    low = s.lower()
    if low.startswith((
        "error:",
        "[error:",
        "api error",
        "⚠ api error",
        "model error:",
        "provider error:",
        "connection error:",
        "execution error",
        "failed to load model:",
        "worker communication error:",
        "model worker process unavailable",
    )):
        return True
    return any(err_kw in low for err_kw in (
        "exceed context window",
        "unknown provider",
        "no usable",
        "400 bad request",
        "rate limit reached",
        "free usage limit reached",
        "quota exceeded",
        "[http 4",
        "[http 5",
    ))


def format_compacted_handoff(
    raw_summary: str = "",
    last_modified_files: Optional[List[str]] = None,
    lang: str = "en",
    todo_list: Optional[List[Any]] = None,
    phase: str = "",
    plan_text: str = "",
    next_step: str = "",
    reason: str = "",
    **kwargs,
) -> str:
    """Build the context handoff that replaces old turns after compaction.

    The model writes the narrative summary; the plan, checklist and next step
    are appended deterministically so a weak or failed summarizer cannot drop
    the only copy of the work order. In orchestrator mode the plan comes first;
    in a normal chat the prose summary is enough and the plan section is omitted.
    """
    import re

    polish = str(lang or "en").lower().startswith("pl")
    summary = (raw_summary or kwargs.get("summary_text", "")).strip()
    summary = re.sub(r"^#+\s*CONTEXT COMPACTION STATE HANDOFF\s*", "", summary, flags=re.IGNORECASE).strip()
    summary = re.sub(r"^#+\s*Context Compaction[^\n]*\n*", "", summary, flags=re.IGNORECASE).strip()
    summary = re.sub(r"^●?\s*Conversation Summary[^\n]*\n*", "", summary, flags=re.IGNORECASE).strip()
    summary = re.sub(r"^●?\s*CONTEXT COMPACTION[^\n]*\n*", "", summary, flags=re.IGNORECASE).strip()

    if not summary or is_summarization_error_text(summary):
        summary = (
            "Podsumowanie modelu niedostępne — zachowano plan, checklistę i listę plików."
            if polish else
            "Model summary unavailable — plan, checklist and files were preserved."
        )

    def _todo_line(item: Any) -> str:
        if isinstance(item, dict):
            text = str(item.get("text") or item.get("step") or item.get("note") or "").strip()
            done = bool(item.get("done") or item.get("completed"))
        else:
            text = str(item or "").strip()
            done = False
        if not text:
            return ""
        return f"- [{'x' if done else ' '}] {text}"

    todo_lines = [line for line in (_todo_line(t) for t in (todo_list or [])) if line]
    open_steps = [
        _todo_line(t)[6:].strip()
        for t in (todo_list or [])
        if _todo_line(t) and not (isinstance(t, dict) and (t.get("done") or t.get("completed")))
    ]
    computed_next = next_step.strip() or (open_steps[0] if open_steps else "")
    attachments = [str(p) for p in (last_modified_files or []) if str(p).strip()]

    heading_summary = "### Podsumowanie dotychczasowego kontekstu" if polish else "### Summary of the session"
    heading_plan = "### Plan wykonania" if polish else "### Execution plan"
    heading_checklist = "### Checklista" if polish else "### Checklist"

    parts: List[str] = [f"{heading_summary}\n{summary}"]
    if plan_text.strip():
        parts.append(f"{heading_plan}\n{plan_text.strip()}")
    if todo_lines:
        parts.append(f"{heading_checklist}\n" + "\n".join(todo_lines))

    meta: List[str] = []
    if phase:
        phase_key = str(phase).lower()
        if phase_key == "exec":
            phase_label = "Coder (exec)"
        elif phase_key == "plan":
            phase_label = "Planner (plan)"
        else:
            phase_label = str(phase)
        meta.append(f"**{'Faza' if polish else 'Phase'}:** {phase_label}")
    if attachments:
        unique_files = list(dict.fromkeys(attachments))
        meta.append(
            f"**{'Pliki' if polish else 'Files'}:** {', '.join(unique_files)}"
        )
    if computed_next:
        meta.append(f"**{'Następny krok' if polish else 'Next step'}:** {computed_next}")
    if reason and not raw_summary.strip():
        meta.append(f"**{'Powód' if polish else 'Reason'}:** {str(reason).strip()}")
    if meta:
        parts.append("\n".join(meta))
    return "\n\n".join(parts)

