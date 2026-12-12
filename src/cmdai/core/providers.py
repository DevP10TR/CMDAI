import json
import os
import re
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Generator, List, Optional, Tuple

try:
    import requests
except ImportError:
    requests = None
from .capabilities import (
    THINKING_OFF,
    budget_for,
    clamp_effort,
    effort_budget_field,
    get_model_capability,
    normalize_level,
    note_reasoning_observed,
)

TOOL_COMPLETE_PATTERNS = re.compile(
    r'(?:'
    r'<tool:(?!write\b|edit\b|command\b)\w+[^>]*?/>'
    r'|<tool:(?:write|edit|command)\b[^>]*?\b(?:content|code|new|cmd|command)=[^>]*?/>'
    r'|</tool:\w+\s*>'
    r'|</(?:subagent|task)>'
    r'|<tool_call>[^>]*?/>'
    r'|</tool_call>'
    r'|<\|tool_call>[^>]*?/>'
    r'|<tool:(?:ls|read|glob|search|grep|code_search|bugs)\s+[^>]*=[^>]*>'
    r')',
    re.IGNORECASE
)

HALLUCINATED_TURN_STOP_RE = re.compile(
    r'(?:^|\n)\s*(?:</?ASSISTANT\s*>|<USER\s*>(?=\s*(?:\n|<tool_response\b))|<tool_response(?:\s+name=[^>]*)?>)',
    re.IGNORECASE,
)


def is_stream_tool_or_turn_complete(text: str) -> bool:
    """True only when streamed output hallucinates a fake turn boundary (never cut off parallel XML tool calls)."""
    if not text:
        return False
    return bool(HALLUCINATED_TURN_STOP_RE.search(text))


@dataclass
class ProviderInfo:
    id: str
    name: str
    base_url: str
    key_url: str
    provider_type: str
    default_models: List[str] = field(default_factory=list)
    supports_remote_fetch: bool = True
    models_endpoint: str = "/models"
    needs_custom_auth: bool = False
    auth_hint: str = ""


def resolve_provider_base_url(provider_id: str, default_url: str = "") -> str:
    """Resolve base URL honoring env vars and user-configured provider_urls."""
    url = str(default_url or "").strip().rstrip("/")
    try:
        from .settings import get_settings
        url = get_settings().get_provider_base_url(provider_id, default_url)
    except Exception:
        pass
    if provider_id == "localllmapi" and url:
        # Allow entering either http://host:1000 or http://host:1000/v1
        if not url.endswith("/v1") and url.count("/") <= 2:
            url = f"{url}/v1"
    return url.rstrip("/")


# Endings that already point at a concrete API endpoint rather than a base.
_API_ENDPOINT_SUFFIXES = (
    "/chat/completions",
    "/completions",
    "/responses",
    "/messages",
    "/models",
    "/embeddings",
)


def build_api_url(base_url: str, endpoint: str) -> str:
    """Join a configured URL with an API path without appending twice.

    A provider URL may be either a base (``https://host/v1``) or the complete
    endpoint (``https://host/v1/chat/completions``). Both forms work, and a URL
    that already names a different endpoint is switched instead of extended.
    """
    url = str(base_url or "").strip().rstrip("/")
    endpoint = "/" + str(endpoint or "").strip().lstrip("/")
    if not url:
        return url
    query = ""
    if "?" in url:
        url, query = url.split("?", 1)
        query = "?" + query
    low = url.lower()
    if low.endswith(endpoint.lower()):
        return f"{url}{query}"
    for suffix in _API_ENDPOINT_SUFFIXES:
        if low.endswith(suffix):
            return f"{url[: -len(suffix)]}{endpoint}{query}"
    # OpenCode Go exposes its OpenAI-compatible API under /go/v1; the bare
    # /inference/go path is not an API root.
    if "opencode.ai/inference/go" in low and low.endswith("/inference/go"):
        return f"{url}/v1{endpoint}{query}"
    return f"{url}{endpoint}{query}"


def is_opencode_route(provider_id: str, base_url: str = "") -> bool:
    """True for OpenCode Zen/Go, including user-defined providers on their API."""
    pid = str(provider_id or "").strip().lower()
    if pid in ("opencode", "opencode_zen", "opencode_go"):
        return True
    low = str(base_url or "").strip().lower()
    return "opencode.ai/inference" in low or "opencode.ai/zen" in low


PROVIDERS_CATALOG: Dict[str, ProviderInfo] = {
    "local_gguf": ProviderInfo(
        id="local_gguf",
        name="Local GGUF (Vulkan/CPU)",
        base_url="local://models",
        key_url="",
        provider_type="local",
        default_models=[],
        supports_remote_fetch=True,
    ),
    "localllmapi": ProviderInfo(
        id="localllmapi",
        name="LocalLLMAPI (API Server)",
        base_url="http://127.0.0.1:1000/v1",
        key_url="http://127.0.0.1:1000",
        provider_type="cloud",
        default_models=[],
        supports_remote_fetch=True,
        models_endpoint="/models",
    ),
    "opencode": ProviderInfo(
        id="opencode",
        name="OpenCode Zen",
        base_url="https://opencode.ai/zen/v1",
        key_url="https://opencode.ai/zen",
        provider_type="cloud",
        default_models=[
            "deepseek-v4-flash-free",
            "mimo-v2.5-free",
            "nemotron-3-ultra-free",
            "nemotron-3.5-lightning-free",
            "ling-3.0-flash-fin-free",
            "jev-1.13-free",
            "muse-spark-1.3-contributor-free",
            "qwen3.6-plus-free",
            "minimax-m3-free",
            "big-pickle",
            "claude-3-7-sonnet",
            "gpt-4o",
        ],
        supports_remote_fetch=True,
    ),
    "openrouter": ProviderInfo(
        id="openrouter",
        name="OpenRouter",
        base_url="https://openrouter.ai/api/v1",
        key_url="https://openrouter.ai/keys",
        provider_type="cloud",
        default_models=[
            "google/gemini-2.0-flash-exp:free",
            "meta-llama/llama-3.3-70b-instruct:free",
            "deepseek/deepseek-r1:free",
            "qwen/qwen-2.5-coder-32b-instruct:free",
            "mistralai/mistral-7b-instruct:free",
            "anthropic/claude-3.7-sonnet",
            "openai/o3-mini",
        ],
    ),
    "openai": ProviderInfo(
        id="openai",
        name="OpenAI",
        base_url="https://api.openai.com/v1",
        key_url="https://platform.openai.com/api-keys",
        provider_type="cloud",
        default_models=[
            "o3-mini",
            "o1",
            "gpt-4o",
            "gpt-4o-mini",
        ],
    ),
    "anthropic": ProviderInfo(
        id="anthropic",
        name="Anthropic",
        base_url="https://api.anthropic.com/v1",
        key_url="https://console.anthropic.com/settings/keys",
        provider_type="cloud",
        default_models=[
            "claude-3-7-sonnet-20250219",
            "claude-3-5-sonnet-20241022",
            "claude-3-5-haiku-20241022",
        ],
        supports_remote_fetch=False,
    ),
    "gemini": ProviderInfo(
        id="gemini",
        name="Google Gemini",
        base_url="https://generativelanguage.googleapis.com/v1beta/openai",
        key_url="https://aistudio.google.com/app/apikey",
        provider_type="cloud",
        default_models=[
            "gemini-2.0-flash",
            "gemini-2.0-pro-exp-02-05",
            "gemini-1.5-pro",
        ],
    ),
    "deepseek": ProviderInfo(
        id="deepseek",
        name="DeepSeek",
        base_url="https://api.deepseek.com/v1",
        key_url="https://platform.deepseek.com/api_keys",
        provider_type="cloud",
        default_models=[
            "deepseek-reasoner",
            "deepseek-chat",
        ],
    ),
    "groq": ProviderInfo(
        id="groq",
        name="Groq LPU",
        base_url="https://api.groq.com/openai/v1",
        key_url="https://console.groq.com/keys",
        provider_type="fast_inference",
        default_models=[
            "llama-3.3-70b-versatile",
            "deepseek-r1-distill-llama-70b",
            "llama-3.1-8b-instant",
        ],
    ),
    "cerebras": ProviderInfo(
        id="cerebras",
        name="Cerebras",
        base_url="https://api.cerebras.ai/v1",
        key_url="https://cloud.cerebras.ai",
        provider_type="fast_inference",
        default_models=[
            "llama3.3-70b",
            "llama3.1-8b",
        ],
    ),
    "xai": ProviderInfo(
        id="xai",
        name="xAI (Grok)",
        base_url="https://api.x.ai/v1",
        key_url="https://console.x.ai/",
        provider_type="cloud",
        default_models=[
            "grok-2-1212",
            "grok-2-vision-1212",
        ],
    ),
    "mistral": ProviderInfo(
        id="mistral",
        name="Mistral AI",
        base_url="https://api.mistral.ai/v1",
        key_url="https://console.mistral.ai/api-keys/",
        provider_type="cloud",
        default_models=[
            "mistral-large-latest",
            "codestral-latest",
            "ministral-8b-latest",
        ],
    ),
    "together": ProviderInfo(
        id="together",
        name="Together AI",
        base_url="https://api.together.xyz/v1",
        key_url="https://api.together.ai/settings/api-keys",
        provider_type="fast_inference",
        default_models=[
            "deepseek-ai/DeepSeek-R1",
            "meta-llama/Llama-3.3-70B-Instruct-Turbo",
            "Qwen/Qwen2.5-Coder-32B-Instruct",
        ],
    ),
    "perplexity": ProviderInfo(
        id="perplexity",
        name="Perplexity AI",
        base_url="https://api.perplexity.ai",
        key_url="https://www.perplexity.ai/settings/api",
        provider_type="cloud",
        default_models=[
            "sonar-pro",
            "sonar",
            "sonar-reasoning",
        ],
    ),
    "cohere": ProviderInfo(
        id="cohere",
        name="Cohere",
        base_url="https://api.cohere.com/v2",
        key_url="https://dashboard.cohere.com/api-keys",
        provider_type="cloud",
        default_models=[
            "command-r-plus-08-2024",
            "command-r-08-2024",
        ],
    ),
    "fireworks": ProviderInfo(
        id="fireworks",
        name="Fireworks AI",
        base_url="https://api.fireworks.ai/inference/v1",
        key_url="https://fireworks.ai/api-keys",
        provider_type="fast_inference",
        default_models=[
            "accounts/fireworks/models/deepseek-r1",
            "accounts/fireworks/models/llama-v3p3-70b-instruct",
        ],
    ),
    "sambanova": ProviderInfo(
        id="sambanova",
        name="SambaNova Systems",
        base_url="https://api.sambanova.ai/v1",
        key_url="https://cloud.sambanova.ai/apis",
        provider_type="fast_inference",
        default_models=[
            "Meta-Llama-3.3-70B-Instruct",
            "DeepSeek-R1-Distill-Llama-70B",
        ],
    ),
    "ai21": ProviderInfo(
        id="ai21",
        name="AI21 Labs",
        base_url="https://api.ai21.com/studio/v1",
        key_url="https://studio.ai21.com/account/api-key",
        provider_type="cloud",
        default_models=[
            "jamba-1.5-large",
            "jamba-1.5-mini",
        ],
    ),
    "deepinfra": ProviderInfo(
        id="deepinfra",
        name="DeepInfra",
        base_url="https://api.deepinfra.com/v1/openai",
        key_url="https://deepinfra.com/dash/api_keys",
        provider_type="fast_inference",
        default_models=[
            "deepseek-ai/DeepSeek-R1",
            "meta-llama/Meta-Llama-3.3-70B-Instruct",
        ],
    ),
    "replicate": ProviderInfo(
        id="replicate",
        name="Replicate",
        base_url="https://api.replicate.com/v1",
        key_url="https://replicate.com/account/api-tokens",
        provider_type="cloud",
        default_models=[
            "meta/meta-llama-3.3-70b-instruct",
            "deepseek-ai/deepseek-r1",
        ],
    ),
    "cloudflare": ProviderInfo(
        id="cloudflare",
        name="Cloudflare Workers AI",
        base_url="https://api.cloudflare.com/client/v4/accounts",
        key_url="https://dash.cloudflare.com/profile/api-tokens",
        provider_type="cloud",
        default_models=[
            "@cf/meta/llama-3.3-70b-instruct-fp8-fast",
            "@cf/deepseek-ai/deepseek-r1-distill-qwen-32b",
        ],
    ),
    "huggingface": ProviderInfo(
        id="huggingface",
        name="Hugging Face Inference",
        base_url="https://api-inference.huggingface.co/v1",
        key_url="https://huggingface.co/settings/tokens",
        provider_type="cloud",
        default_models=[],
        supports_remote_fetch=False,
    ),
    "ollama": ProviderInfo(
        id="ollama",
        name="Ollama (Local)",
        base_url="http://localhost:11434",
        key_url="https://ollama.com",
        provider_type="local",
        default_models=[],
        models_endpoint="/api/tags",
    ),
    "lmstudio": ProviderInfo(
        id="lmstudio",
        name="LM Studio (Local)",
        base_url="http://localhost:1234/v1",
        key_url="https://lmstudio.ai",
        provider_type="local",
        default_models=[],
    ),
    "vllm": ProviderInfo(
        id="vllm",
        name="vLLM Server",
        base_url="http://localhost:8000/v1",
        key_url="",
        provider_type="local",
        default_models=[],
    ),
    "zai": ProviderInfo(
        id="zai",
        name="Z.AI (Zhipu)",
        base_url="https://api.z.ai/api/paas/v4",
        key_url="https://z.ai/manage-apikey/apikey-list",
        provider_type="cloud",
        default_models=[
            "glm-4.6",
            "glm-4.5",
            "glm-4.5-air",
        ],
    ),
    "github_models": ProviderInfo(
        id="github_models",
        name="GitHub Models",
        base_url="https://models.github.ai/inference",
        key_url="https://github.com/settings/tokens",
        provider_type="cloud",
        default_models=[
            "openai/gpt-4o",
            "openai/gpt-4o-mini",
            "meta/Llama-3.3-70B-Instruct",
            "deepseek/DeepSeek-R1",
        ],
    ),
    "moonshot": ProviderInfo(
        id="moonshot",
        name="Moonshot AI",
        base_url="https://api.moonshot.ai/v1",
        key_url="https://platform.moonshot.ai/console/api-keys",
        provider_type="cloud",
        default_models=[
            "kimi-k2-0711-preview",
            "moonshot-v1-8k",
            "moonshot-v1-32k",
        ],
    ),
    "nvidia": ProviderInfo(
        id="nvidia",
        name="NVIDIA NIM",
        base_url="https://integrate.api.nvidia.com/v1",
        key_url="https://build.nvidia.com",
        provider_type="cloud",
        default_models=[
            "meta/llama-3.3-70b-instruct",
            "deepseek-ai/deepseek-r1",
            "qwen/qwen2.5-coder-32b-instruct",
        ],
    ),
    "nebius": ProviderInfo(
        id="nebius",
        name="Nebius AI Studio",
        base_url="https://api.studio.nebius.com/v1",
        key_url="https://studio.nebius.com/settings/api-keys",
        provider_type="cloud",
        default_models=[
            "meta-llama/Meta-Llama-3.3-70B-Instruct",
            "deepseek-ai/DeepSeek-R1",
            "Qwen/Qwen2.5-Coder-32B-Instruct",
        ],
    ),
    "minimax": ProviderInfo(
        id="minimax",
        name="MiniMax",
        base_url="https://api.minimax.io/v1",
        key_url="https://platform.minimax.io",
        provider_type="cloud",
        default_models=[
            "MiniMax-M2",
            "MiniMax-Text-01",
        ],
    ),
    "bedrock": ProviderInfo(
        id="bedrock",
        name="AWS Bedrock",
        base_url="https://bedrock-runtime.us-east-1.amazonaws.com",
        key_url="https://console.aws.amazon.com/bedrock",
        provider_type="cloud",
        default_models=[
            "anthropic.claude-3-7-sonnet-20250219-v1:0",
            "meta.llama3-3-70b-instruct-v1:0",
        ],
        supports_remote_fetch=False,
        needs_custom_auth=True,
        auth_hint="Bedrock uses AWS SigV4 signing, not a Bearer key. Configure AWS credentials (aws configure) and use an AWS SDK proxy or the 'aws bedrock-runtime' CLI.",
    ),
    "vertex": ProviderInfo(
        id="vertex",
        name="Google Vertex AI",
        base_url="https://us-central1-aiplatform.googleapis.com",
        key_url="https://console.cloud.google.com/vertex-ai",
        provider_type="cloud",
        default_models=[
            "gemini-2.0-flash-001",
            "claude-3-7-sonnet@20250219",
        ],
        supports_remote_fetch=False,
        needs_custom_auth=True,
        auth_hint="Vertex AI needs a GCP access token (gcloud auth print-access-token), not a plain API key. Use the Gemini provider entry for key-based access.",
    ),
    "copilot": ProviderInfo(
        id="copilot",
        name="GitHub Copilot",
        base_url="https://api.githubcopilot.com",
        key_url="https://github.com/settings/copilot",
        provider_type="cloud",
        default_models=[
            "gpt-4o",
            "claude-3.7-sonnet",
        ],
        supports_remote_fetch=False,
        needs_custom_auth=True,
        auth_hint="Copilot needs a GitHub OAuth device-flow token, not a classic PAT. Sign in via the official Copilot CLI/extension to obtain one.",
    ),
}


def catalog_models(provider_id: str) -> List[Dict[str, Any]]:
    """Every model models.dev lists for this provider.

    For the providers whose own `/models` returns a bare `id` - or returns
    nothing at all, as `anthropic` does with `supports_remote_fetch=False` -
    this is the only list there is. It says what exists; the provider's own
    endpoint says what *this account* may reach, and the two are not the same
    question.
    """
    try:
        from . import model_catalog as MC
    except Exception:
        return []

    their_id = MC.catalog_provider_id(provider_id)
    if not their_id:
        return []
    provider = MC.load().get(their_id)
    if not isinstance(provider, dict):
        return []
    models = provider.get("models")
    if not isinstance(models, dict):
        return []

    out: List[Dict[str, Any]] = []
    for model_id in models:
        cap = get_model_capability(model_id, provider_id=provider_id)
        badge = []
        if cap.thinking:
            badge.append("reasoning")
        out.append({
            "id": model_id,
            "name": model_id,
            "badge": " · ".join(badge),
            "thinking": cap.thinking,
            "levels": list(cap.levels),
            "param_style": cap.param_style,
            "from_catalog": True,
        })
    out.sort(key=lambda m: (0 if m["thinking"] else 1, str(m["id"]).lower()))
    return out


def has_reasoning(provider_id: str, model_id: str) -> Optional[bool]:
    """Whether a model reasons, or None when nobody will say.

    None is the load-bearing value. Roughly 26 providers publish nothing about
    reasoning, and reporting False for those would be a confident wrong answer
    where the honest one is "unknown" - which is how a model that thinks on
    most turns ends up with no thinking level and no label.
    """
    cap = get_model_capability(model_id, provider_id=provider_id)
    if cap.source == "name_heuristic":
        return None
    return bool(cap.thinking)


def _merge_catalog_facts(provider_id: str, models: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Attach what models.dev knows to a list the provider just returned.

    The provider decides which models exist for this account. models.dev decides
    what each one can do. Neither overrides the other: a model the provider did
    not list stays off the list, and a model it did list is never dropped for
    being unknown to the catalogue.
    """
    if not models:
        return models
    out = []
    for m in models:
        mid = str(m.get("id") or m.get("name") or "")
        if not mid:
            continue
        entry = dict(m)
        cap = get_model_capability(mid, provider_id=provider_id)
        entry["thinking"] = bool(cap.thinking)
        entry["levels"] = list(cap.levels)
        entry["param_style"] = cap.param_style
        if cap.vision:
            entry["vision"] = True
        if not m.get("badge") or "reasoning" not in str(m.get("badge")):
            badge = str(m.get("badge") or "")
            entry["badge"] = (badge + " · reasoning") if badge else "reasoning"
        out.append(entry)
    return out


def fetch_remote_models(provider_id: str, api_key: str = "") -> List[Dict[str, Any]]:
    if provider_id == "opencode_zen":
        provider_id = "opencode"
    if provider_id in ("opencode_local", "local_opencode"):
        provider_id = "local_gguf"
    info = PROVIDERS_CATALOG.get(provider_id)
    if not info:
        return []

    if provider_id in ("local_gguf", "opencode_local", "local_opencode"):
        from .model_paths import list_gguf_files, resolve_models_dir
        models_dir = resolve_models_dir("")
        if not os.path.isdir(models_dir):
            return []

        found = []
        for f in sorted(os.listdir(models_dir)):
            if f.endswith(".gguf"):
                path = os.path.join(models_dir, f)
                size_mb = os.path.getsize(path) / (1024 * 1024)
                size_str = f"{size_mb / 1024:.1f}GB" if size_mb > 1024 else f"{size_mb:.0f}MB"
                f_low = f.lower()
                has_think = any(k in f_low for k in ["r1", "qwq", "reason", "think", "deepseek"])
                found.append({
                    "id": f,
                    "name": f,
                    "badge": size_str,
                    "thinking": has_think,
                    "levels": ["low", "medium", "high"] if has_think else [],
                })
        return found

    is_custom_prov = False
    try:
        from .settings import get_settings
        is_custom_prov = provider_id in get_settings().get_custom_providers()
    except Exception:
        is_custom_prov = False

    if not api_key and not is_custom_prov and provider_id not in ("openrouter", "opencode", "opencode_zen", "ollama", "lmstudio", "vllm", "local_gguf", "localllmapi"):
        # No key, so the provider will not tell us anything. The catalogue still
        # can, and a card with a real list beats a card that says "key required"
        # while the list is sitting there.
        return catalog_models(provider_id)

    if requests is None:
        return catalog_models(provider_id)

    base_url = resolve_provider_base_url(provider_id, info.base_url)
    url = build_api_url(base_url, info.models_endpoint or "/models")
    headers = {
        "Content-Type": "application/json",
        "User-Agent": "CMDAI-CODE/1.0",
    }
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
        headers["x-api-key"] = api_key

    try:
        resp = requests.get(url, headers=headers, timeout=6.0)
        if resp.status_code == 404 and "/v1" not in url.lower() and info.models_endpoint == "/models":
            resp = requests.get(build_api_url(f"{base_url}/v1", "/models"), headers=headers, timeout=6.0)
        if resp.status_code == 200:
            data = resp.json()

            if "models" in data and isinstance(data["models"], list):
                # Ollama. The template is not in this response - it comes from
                # /api/show per model - so nothing here may be read as an answer
                # about reasoning. Was `"<think>" in template` against a field
                # this endpoint does not return, which is why it always fell
                # through to the model name.
                listed = [
                    {
                        "id": m.get("name", m.get("model", "")),
                        "name": m.get("name", m.get("model", "")),
                        "badge": f"{(m.get('size', 0) / (1024**3)):.1f}GB" if m.get("size") else "ollama",
                    }
                    for m in data["models"]
                ]
                return _merge_catalog_facts(provider_id, listed)

            if "data" in data and isinstance(data["data"], list):
                raw_models = data["data"]

                if provider_id == "openrouter":
                    raw_models.sort(key=lambda x: x.get("created", 0), reverse=True)

                res = []
                for item in raw_models:
                    if not isinstance(item, dict):
                        continue
                    mid = item.get("id", "")
                    if not mid:
                        continue
                    name = item.get("name", mid)

                    from .resource_limits import extract_model_context_length, record_live_context_limit
                    existing_cap = get_model_capability(mid, provider_id=provider_id)
                    ctx_len = extract_model_context_length(item)
                    if ctx_len <= 0 and getattr(existing_cap, "context_limit", 0) > 0:
                        ctx_len = int(existing_cap.context_limit)

                    from .capabilities import (
                        extract_reasoning_from_payload,
                        extract_vision_from_payload,
                        register_model_capability,
                    )
                    reported, efforts, toggle = extract_reasoning_from_payload(item)
                    vis_flag = extract_vision_from_payload(item)
                    if reported is not None or vis_flag is not None or (provider_id == "localllmapi" and ctx_len > 0):
                        thinking_val = bool(reported) if reported is not None else bool(existing_cap.thinking)
                        vision_val = vis_flag if vis_flag is not None else bool(existing_cap.vision)
                        register_model_capability(
                            mid,
                            provider_id=provider_id,
                            thinking=thinking_val,
                            levels=(efforts or None) if thinking_val else None,
                            param_style=("reasoning_effort" if thinking_val else existing_cap.param_style),
                            default_level=existing_cap.default_level,
                            max_budget=existing_cap.max_budget,
                            vision=vision_val,
                            context_limit=ctx_len,
                        )
                    cap = get_model_capability(mid, provider_id=provider_id)

                    ctx_str = ""
                    if ctx_len >= 1_000_000:
                        ctx_str = f"{ctx_len // 1_000_000}M"
                    elif ctx_len >= 1_000:
                        ctx_str = f"{ctx_len // 1_000}k"

                    is_free = "free" in mid.lower() or ":free" in mid.lower() or "free" in name.lower()
                    badge_parts = []
                    if is_free:
                        badge_parts.append("FREE")
                    if ctx_str:
                        badge_parts.append(ctx_str)
                    if provider_id == "localllmapi" and item.get("engine"):
                        badge_parts.append(str(item["engine"]).upper())
                    if cap.thinking:
                        badge_parts.append("reasoning")

                    if ctx_len > 0:
                        if provider_id == "localllmapi":
                            record_live_context_limit(provider_id, mid, ctx_len)
                        else:
                            from .resource_limits import save_model_metadata
                            save_model_metadata(mid, provider_id, ctx_len)

                    res.append({
                        "id": mid,
                        "name": name,
                        "badge": " · ".join(badge_parts) if badge_parts else "",
                        "thinking": cap.thinking,
                        "levels": list(cap.levels),
                        "param_style": cap.param_style,
                        "context_length": ctx_len,
                    })

                def _is_free_item(m_item: Dict[str, Any]) -> bool:
                    m_id = str(m_item.get("id") or "").lower()
                    m_name = str(m_item.get("name") or "").lower()
                    m_badge = str(m_item.get("badge") or "").lower()
                    return "free" in m_id or ":free" in m_id or "free" in m_name or "free" in m_badge

                res.sort(key=lambda m: (0 if _is_free_item(m) else 1, str(m.get("id") or m.get("name") or "")))
                return res

    except Exception:
        pass

    # The provider did not answer - no key, a 403, a timeout, or it simply does
    # not publish a list. The catalogue still does, so the card gets a real list
    # marked as catalogue-derived rather than an empty one that looks like the
    # account has nothing.
    return catalog_models(provider_id)


class StreamResult(tuple):
    """2-tuple of (content, thinking) that also carries usage metadata as .usage."""
    def __new__(cls, content: str, thinking: str, usage: Optional[Dict[str, Any]] = None):
        obj = super().__new__(cls, (content, thinking))
        obj.content = content
        obj.thinking = thinking
        obj.usage = usage or {}
        return obj


def apply_prompt_cache_hints(
    provider_id: str,
    base_url: str,
    payload: Dict[str, Any],
    is_local_http: Optional[bool] = None,
) -> Dict[str, Any]:
    """Attach prefix-caching hints for local llama.cpp servers and cloud APIs."""
    local = is_local_http
    if local is None:
        local = provider_id == "localllmapi" or str(base_url or "").startswith(
            ("http://127.0.0.1", "http://localhost", "http://192.168.", "http://10.", "http://172.")
        )
    if local:
        payload.setdefault("cache_prompt", True)
    elif provider_id == "anthropic":
        msgs = payload.get("messages")
        if isinstance(msgs, list) and msgs and isinstance(msgs[0], dict) and msgs[0].get("role") == "system":
            content = msgs[0].get("content")
            if isinstance(content, str) and content.strip():
                msgs[0] = {
                    "role": "system",
                    "content": [{"type": "text", "text": content, "cache_control": {"type": "ephemeral"}}],
                }
    return payload


_THINK_TAG_PAIRS: Tuple[Tuple[str, str], ...] = (
    ("<think>", "</think>"),
    ("<thinking>", "</thinking>"),
    ("<thought>", "</thought>"),
    ("<|think|>", "</|think|>"),
    ("<|begin_of_thought|>", "<|end_of_thought|>"),
    ("<|channel>thought", "<channel|>"),
    ("<|channel|>thought", "<|channel|>"),
)


class _InlineThinkingParser:
    """Streaming parser that splits inline reasoning tags from normal content.

    Handles `<think>...</think>`, `<thought>...</thought>`, and Gemma 4's
    `<|channel>thought ... <channel|>` across arbitrary SSE chunk boundaries,
    and drops empty/whitespace-only thinking blocks.
    """

    def __init__(self) -> None:
        self._buf: str = ""
        self._active_close: Optional[str] = None
        self._has_emitted_thought: bool = False

    @staticmethod
    def _trailing_prefix_len(text: str, candidates: Tuple[str, ...]) -> int:
        best = 0
        for tag in candidates:
            max_k = min(len(text), len(tag) - 1)
            for k in range(max_k, best, -1):
                if text.endswith(tag[:k]):
                    best = k
                    break
        return best

    def feed(self, chunk: str) -> Tuple[List[str], List[str]]:
        content_parts: List[str] = []
        thinking_parts: List[str] = []
        if not chunk:
            return content_parts, thinking_parts
        self._buf += chunk
        open_tags = tuple(pair[0] for pair in _THINK_TAG_PAIRS)
        close_tags = tuple(pair[1] for pair in _THINK_TAG_PAIRS)

        while self._buf:
            if self._active_close is None:
                best_idx = -1
                best_pair: Optional[Tuple[str, str]] = None
                for pair in _THINK_TAG_PAIRS:
                    idx = self._buf.find(pair[0])
                    if idx != -1 and (best_idx == -1 or idx < best_idx):
                        best_idx = idx
                        best_pair = pair

                orphan_idx = -1
                orphan_tag: Optional[str] = None
                for ctag in close_tags:
                    cpos = self._buf.find(ctag)
                    if cpos != -1 and (orphan_idx == -1 or cpos < orphan_idx):
                        orphan_idx = cpos
                        orphan_tag = ctag

                if orphan_tag is not None and (best_pair is None or orphan_idx < best_idx):
                    t_piece = self._buf[:orphan_idx].lstrip()
                    if t_piece:
                        thinking_parts.append(t_piece)
                    self._buf = self._buf[orphan_idx + len(orphan_tag):]
                    continue

                if best_pair is not None:
                    if best_idx > 0:
                        content_parts.append(self._buf[:best_idx])
                    self._buf = self._buf[best_idx + len(best_pair[0]):]
                    self._active_close = best_pair[1]
                    self._has_emitted_thought = False
                    continue

                hold = self._trailing_prefix_len(self._buf, open_tags + close_tags)
                emit_len = len(self._buf) - hold
                if emit_len > 0:
                    content_parts.append(self._buf[:emit_len])
                    self._buf = self._buf[emit_len:]
                break

            close_tag = self._active_close
            idx = self._buf.find(close_tag)
            if idx != -1:
                t_piece = self._buf[:idx]
                if not self._has_emitted_thought:
                    t_piece = t_piece.lstrip()
                if t_piece:
                    thinking_parts.append(t_piece)
                    self._has_emitted_thought = True
                self._buf = self._buf[idx + len(close_tag):]
                self._active_close = None
                self._has_emitted_thought = False
                continue

            hold = self._trailing_prefix_len(self._buf, (close_tag,))
            emit_len = len(self._buf) - hold
            if emit_len > 0:
                t_piece = self._buf[:emit_len]
                if not self._has_emitted_thought:
                    t_piece = t_piece.lstrip()
                if t_piece:
                    thinking_parts.append(t_piece)
                    self._has_emitted_thought = True
                self._buf = self._buf[emit_len:]
            break

        return content_parts, thinking_parts

    def flush(self) -> Tuple[List[str], List[str]]:
        content_parts: List[str] = []
        thinking_parts: List[str] = []
        if not self._buf:
            return content_parts, thinking_parts
        if self._active_close is None:
            content_parts.append(self._buf)
        else:
            t_piece = self._buf if self._has_emitted_thought else self._buf.lstrip()
            if t_piece:
                thinking_parts.append(t_piece)
                self._has_emitted_thought = True
        self._buf = ""
        return content_parts, thinking_parts


_RETRYABLE_STATUS_CODES = {429, 502, 503, 504}


def _parse_retry_after_seconds(resp: Any, default_wait: float) -> float:
    """Parse numeric Retry-After header seconds, clamped to [0.1, 8.0]."""
    try:
        raw = (getattr(resp, "headers", None) or {}).get("Retry-After")
        if raw is not None:
            val = float(str(raw).strip())
            if val > 0:
                return min(8.0, val)
    except Exception:
        pass
    return min(8.0, float(default_wait))


def _post_stream_with_retry(
    url: str,
    headers: Dict[str, str],
    payload: Dict[str, Any],
    timeout: Any,
    is_aborted: Optional[Callable[[], bool]] = None,
    max_retries: int = 3,
    backoff_base: float = 1.0,
) -> Any:
    """POST streaming request with transient HTTP/network retries and responsive abort polling."""
    if requests is None:
        raise RuntimeError("The 'requests' package is required for HTTP API calls.")

    retryable_excs = (requests.exceptions.ConnectionError, requests.exceptions.Timeout)
    last_resp = None
    for attempt in range(max_retries + 1):
        if is_aborted and is_aborted():
            return None
        try:
            resp = requests.post(url, headers=headers, json=payload, stream=True, timeout=timeout)
        except retryable_excs:
            if attempt >= max_retries:
                raise
            wait_s = min(8.0, float(backoff_base) * (2 ** attempt))
            deadline = time.time() + wait_s
            while time.time() < deadline:
                if is_aborted and is_aborted():
                    return None
                time.sleep(min(0.1, max(0.0, deadline - time.time())))
            continue

        if resp.status_code not in _RETRYABLE_STATUS_CODES or attempt >= max_retries:
            return resp

        wait_s = _parse_retry_after_seconds(resp, float(backoff_base) * (2 ** attempt))
        try:
            resp.close()
        except Exception:
            pass
        last_resp = resp
        deadline = time.time() + wait_s
        while time.time() < deadline:
            if is_aborted and is_aborted():
                return None
            time.sleep(min(0.1, max(0.0, deadline - time.time())))

    return last_resp


def parse_fallback_model(spec: str, default_provider: str = "") -> Optional[Tuple[str, str]]:
    """Parse optional fallback model string (`'provider:model'` or `'model'`) into `(provider, model)`."""
    raw = str(spec or "").strip()
    if not raw:
        return None
    if ":" in raw:
        prov, mod = raw.split(":", 1)
        prov = prov.strip()
        mod = mod.strip()
        if prov and mod:
            return prov, mod
        if mod and default_provider:
            return default_provider, mod
        return None
    if default_provider:
        return default_provider, raw
    return None


def is_retryable_api_error_text(text: str) -> bool:
    """Return True when stream output returned a transient API/connection failure banner."""
    s = str(text or "").strip()
    if not s:
        return False
    if s.startswith("Connection error:"):
        return True
    if s.startswith("⚠ API Error ["):
        for code in ("429", "502", "503", "504"):
            if f"[{code}]" in s[:28]:
                return True
    return False


def _prepare_openai_messages(
    messages: List[Dict[str, Any]],
    use_native_tools: bool = True,
) -> List[Dict[str, Any]]:
    """Sanitize conversation history for OpenAI-compatible /chat/completions endpoints.

    When `use_native_tools` is True, preserves valid `assistant(tool_calls)` ->
    `role: "tool"` pairs while gracefully degrading orphan/incomplete tool calls
    (e.g. cross-provider Orchestrator handoffs or legacy sessions) into plain text /
    `role: "user"` messages so cloud APIs never fail with HTTP 400.
    """
    raw_list = [dict(m) if isinstance(m, dict) else {"role": "user", "content": str(m)} for m in (messages or [])]
    out: List[Dict[str, Any]] = []
    n = len(raw_list)
    i = 0

    def _serialize_tool_calls_text(tcs: List[Dict[str, Any]]) -> str:
        from ..agent.tool_specs import format_tool_call_as_xml
        tags: List[str] = []
        for tc in tcs:
            if not isinstance(tc, dict):
                continue
            fn = tc.get("function") or {}
            fname = str(fn.get("name") or "").strip()
            if not fname:
                continue
            raw_args = fn.get("arguments") or "{}"
            try:
                parsed = json.loads(raw_args) if isinstance(raw_args, str) else (raw_args if isinstance(raw_args, dict) else {})
                if not isinstance(parsed, dict):
                    parsed = {}
            except Exception:
                parsed = {}
            tags.append(format_tool_call_as_xml(fname, parsed))
        return "\n".join(tags)

    while i < n:
        m = raw_list[i]
        role = str(m.get("role") or "user")
        content = m.get("content")
        if content is None:
            content = ""

        if role == "assistant" and isinstance(m.get("tool_calls"), list) and m.get("tool_calls"):
            raw_tcs = [tc for tc in m["tool_calls"] if isinstance(tc, dict) and tc.get("id") and isinstance(tc.get("function"), dict)]
            tc_ids = [str(tc["id"]) for tc in raw_tcs]

            j = i + 1
            answered_ids = set()
            while j < n and str(raw_list[j].get("role") or "") == "tool":
                tid = str(raw_list[j].get("tool_call_id") or "")
                if tid in tc_ids:
                    answered_ids.add(tid)
                j += 1

            all_answered = bool(tc_ids) and all(tid in answered_ids for tid in tc_ids)
            if use_native_tools and all_answered:
                cm: Dict[str, Any] = {
                    "role": "assistant",
                    "content": content if isinstance(content, list) else str(content),
                    "tool_calls": raw_tcs,
                }
                if "name" in m:
                    cm["name"] = m["name"]
                out.append(cm)
                for k in range(i + 1, j):
                    tm = raw_list[k]
                    tid = str(tm.get("tool_call_id") or "")
                    t_content = tm.get("content")
                    t_str = "" if t_content is None else str(t_content)
                    if tid in tc_ids:
                        tool_msg: Dict[str, Any] = {
                            "role": "tool",
                            "tool_call_id": tid,
                            "content": t_str,
                        }
                        if tm.get("name"):
                            tool_msg["name"] = str(tm["name"])
                        out.append(tool_msg)
                    else:
                        out.append({"role": "user", "content": t_str})
                i = j
                continue

            # Degrade incomplete or non-native tool_calls cleanly into text + user feedback
            tc_text = _serialize_tool_calls_text(raw_tcs)
            combined_content = content
            if isinstance(combined_content, str):
                combined_content = (combined_content.strip() + ("\n" + tc_text if tc_text else "")).strip() or "(tool call)"
            cm = {"role": "assistant", "content": combined_content}
            if "name" in m:
                cm["name"] = m["name"]
            out.append(cm)
            for k in range(i + 1, j):
                tm = raw_list[k]
                t_content = tm.get("content")
                out.append({"role": "user", "content": "" if t_content is None else str(t_content)})
            i = j
            continue

        if role == "tool":
            # Orphan tool message with no preceding native assistant tool_calls
            out.append({"role": "user", "content": "" if content is None else str(content)})
            i += 1
            continue

        cm = {"role": role, "content": content}
        if "name" in m:
            cm["name"] = m["name"]
        out.append(cm)
        i += 1

    return out


def _emit_native_tool_progress(
    callback: Optional[Callable[[str, str], None]],
    state: Dict[int, Tuple[float, int]],
    idx: int,
    name: str,
    arguments: str,
) -> None:
    """Throttled progress for a tool call that is still streaming as JSON.

    Without this the UI only learned about a native tool call after the whole
    stream ended, so a 1600-line write appeared instantly and the block's timer
    started at mount time ("0.2s for 1600 lines").
    """
    if callback is None or not name:
        return
    now = time.time()
    last_t, last_len = state.get(idx, (0.0, -1))
    if (now - last_t) < 0.08 and (len(arguments) - last_len) < 512:
        return
    state[idx] = (now, len(arguments))
    try:
        callback(str(name), str(arguments))
    except Exception:
        pass


def _strip_image_parts(messages: Any) -> List[Dict[str, Any]]:
    """Return messages with image parts removed and a text marker inserted."""
    out: List[Dict[str, Any]] = []
    for m in messages or []:
        if not isinstance(m, dict):
            out.append(m)
            continue
        content = m.get("content")
        if isinstance(content, list):
            keep: List[Any] = []
            dropped = 0
            for part in content:
                if isinstance(part, dict) and str(part.get("type") or "").lower() in (
                    "image_url", "image", "input_image",
                ):
                    dropped += 1
                    continue
                keep.append(part)
            if dropped:
                keep.append({
                    "type": "text",
                    "text": f"[{dropped} image(s) omitted: the provider rejected image input]",
                })
            m = dict(m)
            m["content"] = keep
        out.append(m)
    return out


def _has_image_parts(messages: Any) -> bool:
    for m in messages or []:
        if not isinstance(m, dict):
            continue
        content = m.get("content")
        if isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and str(part.get("type") or "").lower() in (
                    "image_url", "image", "input_image",
                ):
                    return True
    return False


def _watch_stream_abort(resp: Any, is_aborted: Optional[Callable[[], bool]]) -> Optional[threading.Event]:
    """Close a streaming response as soon as the user aborts.

    The read loop can only notice the abort flag when the next line arrives. A
    reasoning model that goes quiet would otherwise leave "Send in queue"
    waiting for seconds. Closing the response unblocks the reader immediately.
    """
    if resp is None or is_aborted is None:
        return None
    stop = threading.Event()

    def _run() -> None:
        while not stop.is_set():
            try:
                if is_aborted():
                    try:
                        resp.close()
                    except Exception:
                        pass
                    return
            except Exception:
                return
            time.sleep(0.05)

    threading.Thread(target=_run, daemon=True, name="cmdai-stream-abort").start()
    return stop


def _finalize_accumulated_tool_calls(
    accumulated_tool_calls: Dict[int, Dict[str, str]],
    full_text: List[str],
    captured_usage: Dict[str, Any],
    on_token: Optional[Callable[[str], None]] = None,
) -> None:
    """Convert streamed native tool_calls into canonical CMDAI XML tags and usage metadata."""
    if not accumulated_tool_calls:
        return
    from ..agent.tool_specs import format_tool_call_as_xml

    native_tool_calls: List[Dict[str, Any]] = []
    for idx in sorted(accumulated_tool_calls):
        tc = accumulated_tool_calls[idx]
        fname = str(tc.get("name") or "").strip()
        if not fname:
            continue
        cid = str(tc.get("id") or "").strip() or f"call_{uuid.uuid4().hex[:12]}"
        raw_args = str(tc.get("arguments") or "")
        try:
            parsed_args = json.loads(raw_args) if raw_args.strip() else {}
            if not isinstance(parsed_args, dict):
                parsed_args = {}
        except Exception:
            parsed_args = {}
        norm_raw_args = raw_args if (raw_args.strip() and parsed_args) else json.dumps(parsed_args, ensure_ascii=False)
        native_tool_calls.append({
            "id": cid,
            "type": "function",
            "function": {"name": fname, "arguments": norm_raw_args},
        })
        xml_tag = format_tool_call_as_xml(fname, parsed_args)
        xml_chunk = ("\n" if full_text else "") + xml_tag
        full_text.append(xml_chunk)
        if on_token:
            on_token(xml_chunk)

    if native_tool_calls:
        captured_usage["native_tool_calls"] = native_tool_calls


def _to_anthropic_content_parts(content: Any) -> List[Dict[str, Any]]:
    """Convert string or OpenAI-style multimodal content list into Anthropic content blocks."""
    if isinstance(content, list):
        parts: List[Dict[str, Any]] = []
        for item in content:
            if not isinstance(item, dict):
                if item:
                    parts.append({"type": "text", "text": str(item)})
                continue
            ptype = item.get("type")
            if ptype == "text":
                txt = str(item.get("text") or "")
                if txt:
                    parts.append({"type": "text", "text": txt})
            elif ptype == "image_url":
                url_obj = item.get("image_url") or {}
                url_str = str(url_obj.get("url") if isinstance(url_obj, dict) else url_obj or "")
                if url_str.startswith("data:") and ";base64," in url_str:
                    header, b64 = url_str.split(";base64,", 1)
                    media_type = header[5:] or "image/png"
                    parts.append({
                        "type": "image",
                        "source": {"type": "base64", "media_type": media_type, "data": b64},
                    })
                elif url_str.startswith(("http://", "https://")):
                    parts.append({"type": "image", "source": {"type": "url", "url": url_str}})
        return parts
    txt = "" if content is None else str(content)
    return [{"type": "text", "text": txt}] if txt else []


def _extract_usage_details(
    raw_usage: Dict[str, Any],
    captured_usage: Dict[str, Any],
    provider_id: str,
    model_id: str,
) -> None:
    """Populate prompt/completion/cached/reasoning token metrics from an API usage dict."""
    if not isinstance(raw_usage, dict):
        return
    from .resource_limits import record_live_context_limit

    p_tok = raw_usage.get("prompt_tokens")
    if p_tok is None:
        p_tok = raw_usage.get("input_tokens")
    c_tok = raw_usage.get("completion_tokens")
    if c_tok is None:
        c_tok = raw_usage.get("output_tokens")
    t_tok = raw_usage.get("total_tokens")
    m_tok = raw_usage.get("max_context_tokens")

    cache_create = int(raw_usage.get("cache_creation_input_tokens") or 0)
    p_details = raw_usage.get("prompt_tokens_details")
    cached_read = 0
    if isinstance(p_details, dict):
        cached_read = int(p_details.get("cached_tokens") or 0)
    if cached_read <= 0:
        cached_read = int(
            raw_usage.get("prompt_cache_hit_tokens")
            or raw_usage.get("cache_read_input_tokens")
            or raw_usage.get("cached_tokens")
            or 0
        )
    if cached_read > 0 or cache_create > 0:
        captured_usage["cache_read_tokens"] = max(int(captured_usage.get("cache_read_tokens") or 0), cached_read)
        captured_usage["cache_creation_tokens"] = max(int(captured_usage.get("cache_creation_tokens") or 0), cache_create)
        captured_usage["cached_tokens"] = captured_usage["cache_read_tokens"] + captured_usage["cache_creation_tokens"]

    c_details = raw_usage.get("completion_tokens_details")
    reas_tok = 0
    if isinstance(c_details, dict):
        reas_tok = int(c_details.get("reasoning_tokens") or 0)
    if reas_tok <= 0:
        reas_tok = int(raw_usage.get("reasoning_tokens") or 0)
    if reas_tok > 0:
        captured_usage["reasoning_tokens"] = reas_tok

    if p_tok is not None:
        p_val = int(p_tok)
        if provider_id == "anthropic":
            p_val += int(raw_usage.get("cache_creation_input_tokens") or 0) + int(raw_usage.get("cache_read_input_tokens") or 0)
        captured_usage["prompt_tokens"] = p_val
    if c_tok is not None:
        captured_usage["completion_tokens"] = int(c_tok)
    if t_tok is not None:
        captured_usage["total_tokens"] = int(t_tok)
    elif captured_usage.get("prompt_tokens") is not None and captured_usage.get("completion_tokens") is not None:
        captured_usage["total_tokens"] = int(captured_usage["prompt_tokens"]) + int(captured_usage["completion_tokens"])
    if isinstance(m_tok, (int, float)) and int(m_tok) > 0:
        captured_usage["max_context_tokens"] = int(m_tok)
        record_live_context_limit(provider_id, model_id, int(m_tok))
    if isinstance(raw_usage.get("active_n_ctx"), (int, float)):
        captured_usage["active_n_ctx"] = int(raw_usage["active_n_ctx"])


def _finalize_stream_usage(
    captured_usage: Dict[str, Any],
    messages: List[Dict[str, Any]],
    full_text: List[str],
    full_thinking: List[str],
) -> None:
    """Fill missing usage fields via fixed estimator without overriding real API counts."""
    from .resource_limits import estimate_token_count

    think_str = "".join(full_thinking).strip()
    if think_str and not captured_usage.get("reasoning_tokens"):
        captured_usage["reasoning_tokens"] = estimate_token_count([{"content": think_str}])

    has_real_completion = bool(captured_usage.get("completion_tokens") is not None and int(captured_usage.get("completion_tokens") or 0) > 0)
    if not has_real_completion:
        p_tok = captured_usage.get("prompt_tokens")
        if not p_tok or int(p_tok) <= 0:
            p_tok = estimate_token_count(messages)
        full_out = "".join(full_text) + "".join(full_thinking)
        c_tok = estimate_token_count([{"content": full_out}]) if full_out.strip() else 0
        captured_usage["prompt_tokens"] = int(p_tok)
        captured_usage["completion_tokens"] = int(c_tok)
        captured_usage["total_tokens"] = int(p_tok) + int(c_tok)
        captured_usage["estimated"] = True
    else:
        p_tok = int(captured_usage.get("prompt_tokens") or 0)
        if p_tok <= 0:
            p_tok = estimate_token_count(messages)
            captured_usage["prompt_tokens"] = p_tok
        c_tok = int(captured_usage.get("completion_tokens") or 0)
        captured_usage["total_tokens"] = p_tok + c_tok


def _build_anthropic_payload(
    model_id: str,
    messages: List[Dict[str, Any]],
    params: Dict[str, Any],
    cap: Any,
    reasoning_level: str,
    tools: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Build native Anthropic /v1/messages request payload."""
    sys_parts: List[str] = []
    conv_raw: List[Dict[str, Any]] = []
    for m in (messages or []):
        if isinstance(m, dict) and m.get("role") == "system":
            c = m.get("content")
            if isinstance(c, list):
                txt = "\n".join(str(p.get("text") or "") for p in c if isinstance(p, dict) and p.get("text"))
            else:
                txt = str(c or "")
            if txt.strip():
                sys_parts.append(txt.strip())
        else:
            conv_raw.append(m)

    sanitized = _prepare_openai_messages(conv_raw, use_native_tools=bool(tools))
    anth_messages: List[Dict[str, Any]] = []

    def _append_anth_msg(role: str, blocks: List[Dict[str, Any]]) -> None:
        if not blocks:
            blocks = [{"type": "text", "text": "..."}]
        if anth_messages and anth_messages[-1]["role"] == role:
            anth_messages[-1]["content"].extend(blocks)
        else:
            anth_messages.append({"role": role, "content": list(blocks)})

    for m in sanitized:
        role = str(m.get("role") or "user")
        if role == "tool":
            tid = str(m.get("tool_call_id") or "")
            _append_anth_msg("user", [{
                "type": "tool_result",
                "tool_use_id": tid,
                "content": str(m.get("content") or ""),
            }])
        elif role == "assistant":
            blocks = _to_anthropic_content_parts(m.get("content"))
            for tc in (m.get("tool_calls") or []):
                if not isinstance(tc, dict):
                    continue
                fn = tc.get("function") or {}
                fname = str(fn.get("name") or "").strip()
                if not fname:
                    continue
                raw_args = fn.get("arguments") or "{}"
                try:
                    parsed_input = json.loads(raw_args) if isinstance(raw_args, str) else (raw_args if isinstance(raw_args, dict) else {})
                    if not isinstance(parsed_input, dict):
                        parsed_input = {}
                except Exception:
                    parsed_input = {}
                blocks.append({
                    "type": "tool_use",
                    "id": str(tc.get("id") or f"toolu_{uuid.uuid4().hex[:12]}"),
                    "name": fname,
                    "input": parsed_input,
                })
            _append_anth_msg("assistant", blocks)
        else:
            _append_anth_msg("user", _to_anthropic_content_parts(m.get("content")))

    if not anth_messages or anth_messages[0]["role"] != "user":
        anth_messages.insert(0, {"role": "user", "content": [{"type": "text", "text": "Continue."}]})

    mt = int(params.get("max_tokens") or 0)
    max_tokens = mt if mt > 0 else 8192
    payload: Dict[str, Any] = {
        "model": model_id,
        "messages": anth_messages,
        "max_tokens": max_tokens,
        "stream": True,
    }
    if sys_parts:
        payload["system"] = [{
            "type": "text",
            "text": "\n\n".join(sys_parts),
            "cache_control": {"type": "ephemeral"},
        }]

    anth_tools: List[Dict[str, Any]] = []
    for t in (tools or []):
        fn = t.get("function") if isinstance(t, dict) else None
        if not isinstance(fn, dict) or not fn.get("name"):
            continue
        anth_tools.append({
            "name": str(fn["name"]),
            "description": str(fn.get("description") or ""),
            "input_schema": fn.get("parameters") or {"type": "object", "properties": {}},
        })
    if anth_tools:
        payload["tools"] = anth_tools

    level = normalize_level(reasoning_level)
    if cap.thinking and level and level != THINKING_OFF:
        budget = budget_for("anthropic", level, cap.context_limit)
        if mt > 0:
            budget = min(budget, max(1024, int(mt * 0.8)))
        if payload["max_tokens"] <= budget:
            payload["max_tokens"] = int(budget) + 4096
        payload["thinking"] = {"type": "enabled", "budget_tokens": int(budget)}
    else:
        payload["temperature"] = params.get("temperature", 0.3)

    return payload


def _stream_anthropic_messages(
    info: ProviderInfo,
    model_id: str,
    messages: List[Dict[str, Any]],
    api_key: str,
    params: Dict[str, Any],
    cap: Any,
    reasoning_level: str,
    on_token: Optional[Callable[[str], None]] = None,
    on_thinking: Optional[Callable[[str], None]] = None,
    is_aborted: Optional[Callable[[], bool]] = None,
    on_usage: Optional[Callable[[Dict[str, Any]], None]] = None,
    tools: Optional[List[Dict[str, Any]]] = None,
    on_native_tool: Optional[Callable[[str, str], None]] = None,
    on_notice: Optional[Callable[[str], None]] = None,
) -> Tuple[str, str]:
    """Stream one turn against Anthropic's native /v1/messages endpoint."""
    full_text: List[str] = []
    full_thinking: List[str] = []
    think_parser = _InlineThinkingParser()
    accumulated_tool_calls: Dict[int, Dict[str, str]] = {}
    native_emit_state: Dict[int, Tuple[float, int]] = {}
    captured_usage: Dict[str, Any] = {}
    observed_reasoning = [False]

    def _mark_reasoning_observed() -> None:
        if observed_reasoning[0]:
            return
        observed_reasoning[0] = True
        try:
            note_reasoning_observed(model_id, "anthropic")
        except Exception:
            pass

    if requests is None:
        err_msg = "Error: Python 'requests' package is not installed. Run: pip install requests"
        if on_token:
            on_token(err_msg)
        return StreamResult(err_msg, "", captured_usage)

    base_url = resolve_provider_base_url("anthropic", info.base_url)
    url = base_url if base_url.endswith("/messages") else f"{base_url}/messages"
    headers = {
        "Content-Type": "application/json",
        "User-Agent": "CMDAI-CODE/1.0",
        "anthropic-version": "2023-06-01",
    }
    if api_key:
        headers["x-api-key"] = api_key

    payload = _build_anthropic_payload(
        model_id=model_id,
        messages=messages,
        params=params,
        cap=cap,
        reasoning_level=reasoning_level,
        tools=tools,
    )

    try:
        resp = _post_stream_with_retry(url, headers, payload, (15.0, 300.0), is_aborted=is_aborted)
        if resp is None:
            return StreamResult("".join(full_text), "".join(full_thinking), captured_usage)

        _vision_err_keys = ("image", "vision", "multimodal", "attachment", "media", "content type", "unsupported content")
        _a_err_l = (resp.text or "").lower()
        if (
            resp.status_code in (400, 422)
            and _has_image_parts(payload.get("messages"))
            and any(k in _a_err_l for k in _vision_err_keys)
        ):
            payload["messages"] = _strip_image_parts(payload.get("messages"))
            if on_notice:
                try:
                    on_notice("Vision unavailable on this model/provider — the image was dropped and the request retried without it.")
                except Exception:
                    pass
            resp = _post_stream_with_retry(url, headers, payload, (15.0, 300.0), is_aborted=is_aborted)
            if resp is None:
                return StreamResult("".join(full_text), "".join(full_thinking), captured_usage)

        if resp.status_code in (400, 422) and any(k in payload for k in ("thinking", "tools")):
            err_l = (resp.text or "").lower()
            changed = False
            if "thinking" in payload and ("thinking" in err_l or "budget" in err_l):
                payload.pop("thinking", None)
                payload["temperature"] = params.get("temperature", 0.3)
                changed = True
            if "tools" in payload and "tool" in err_l:
                payload.pop("tools", None)
                payload["messages"] = _build_anthropic_payload(
                    model_id=model_id,
                    messages=messages,
                    params=params,
                    cap=cap,
                    reasoning_level=reasoning_level,
                    tools=None,
                )["messages"]
                changed = True
            if changed:
                resp = _post_stream_with_retry(url, headers, payload, (15.0, 300.0), is_aborted=is_aborted)
                if resp is None:
                    return StreamResult("".join(full_text), "".join(full_thinking), captured_usage)

        if resp.status_code != 200:
            err_text = resp.text
            clean_err = ""
            try:
                err_json = resp.json()
                if isinstance(err_json, dict):
                    err_obj = err_json.get("error")
                    if isinstance(err_obj, dict):
                        clean_err = err_obj.get("message") or str(err_obj)
                    elif isinstance(err_obj, str):
                        clean_err = err_obj
                    elif "message" in err_json:
                        clean_err = err_json["message"]
            except Exception:
                clean_err = err_text
            detail = clean_err or err_text
            err_msg = f"⚠ API Error [{resp.status_code}]: {detail}"
            if on_token:
                on_token(err_msg)
            return StreamResult(err_msg, "", captured_usage)

        text_complete_drain = False
        anthropic_final_usage_seen = False
        drain_lines = 0
        abort_watch = _watch_stream_abort(resp, is_aborted)
        try:
            for line in resp.iter_lines(chunk_size=1):
                if is_aborted and is_aborted():
                    break
                if not line:
                    continue
                try:
                    line_str = line.decode("utf-8", errors="replace")
                except Exception:
                    continue
                if not line_str.startswith("data: "):
                    continue
                data_str = line_str[6:].strip()
                if not data_str or data_str == "[DONE]":
                    if text_complete_drain:
                        break
                    continue
                try:
                    ev = json.loads(data_str)
                    if not isinstance(ev, dict):
                        continue
                    ev_type = ev.get("type", "")
                    if ev_type == "error" or ev.get("error"):
                        err_obj = ev.get("error") or {}
                        err_detail = err_obj.get("message") if isinstance(err_obj, dict) else str(err_obj)
                        err_msg = f"⚠ API Error: {err_detail}"
                        if on_token:
                            on_token(err_msg)
                        return StreamResult(err_msg, "".join(full_thinking), captured_usage)

                    if ev_type == "message_start":
                        u = (ev.get("message") or {}).get("usage") or {}
                        _extract_usage_details(u, captured_usage, "anthropic", model_id)
                    elif ev_type == "message_delta":
                        u = ev.get("usage") or {}
                        if isinstance(u, dict) and u:
                            anthropic_final_usage_seen = True
                        _extract_usage_details(u, captured_usage, "anthropic", model_id)
                        if text_complete_drain and anthropic_final_usage_seen:
                            break
                    elif ev_type == "message_stop":
                        break
                    elif text_complete_drain:
                        drain_lines += 1
                        if anthropic_final_usage_seen or drain_lines >= 6:
                            break
                        continue
                    elif ev_type == "content_block_start":
                        idx = int(ev.get("index", 0) or 0)
                        cb = ev.get("content_block") or {}
                        if isinstance(cb, dict) and cb.get("type") == "tool_use":
                            init_inp = cb.get("input")
                            init_str = json.dumps(init_inp, ensure_ascii=False) if isinstance(init_inp, dict) and init_inp else ""
                            accumulated_tool_calls[idx] = {
                                "id": str(cb.get("id") or ""),
                                "name": str(cb.get("name") or ""),
                                "arguments": init_str,
                            }
                            _emit_native_tool_progress(
                                on_native_tool, native_emit_state, idx,
                                str(cb.get("name") or ""), init_str,
                            )
                    elif ev_type == "content_block_delta":
                        idx = int(ev.get("index", 0) or 0)
                        delta = ev.get("delta") or {}
                        dtype = delta.get("type", "")
                        if dtype == "thinking_delta":
                            t_txt = delta.get("thinking", "") or ""
                            if t_txt:
                                _mark_reasoning_observed()
                                full_thinking.append(t_txt)
                                if on_thinking:
                                    on_thinking(t_txt)
                        elif dtype == "text_delta":
                            c_txt = delta.get("text", "") or ""
                            if c_txt:
                                c_parts, t_parts = think_parser.feed(c_txt)
                                for tp in t_parts:
                                    _mark_reasoning_observed()
                                    full_thinking.append(tp)
                                    if on_thinking:
                                        on_thinking(tp)
                                for cp in c_parts:
                                    full_text.append(cp)
                                    if on_token:
                                        on_token(cp)
                                if c_parts and not accumulated_tool_calls and is_stream_tool_or_turn_complete("".join(full_text)):
                                    text_complete_drain = True
                        elif dtype == "input_json_delta":
                            p_json = delta.get("partial_json", "") or ""
                            if p_json:
                                entry = accumulated_tool_calls.setdefault(idx, {"id": "", "name": "", "arguments": ""})
                                entry["arguments"] += p_json
                                _emit_native_tool_progress(
                                    on_native_tool, native_emit_state, idx,
                                    str(entry.get("name") or ""), str(entry.get("arguments") or ""),
                                )

                    if text_complete_drain:
                        drain_lines += 1
                        if anthropic_final_usage_seen or drain_lines >= 6:
                            break
                except Exception:
                    continue
        finally:
            if abort_watch is not None:
                abort_watch.set()
            try:
                if hasattr(resp, "close"):
                    resp.close()
            except Exception:
                pass

        c_tail, t_tail = think_parser.flush()
        for tp in t_tail:
            _mark_reasoning_observed()
            full_thinking.append(tp)
            if on_thinking:
                on_thinking(tp)
        for cp in c_tail:
            full_text.append(cp)
            if on_token:
                on_token(cp)

        _finalize_accumulated_tool_calls(accumulated_tool_calls, full_text, captured_usage, on_token=on_token)
        _finalize_stream_usage(captured_usage, messages, full_text, full_thinking)

        if on_usage:
            try:
                on_usage(captured_usage)
            except Exception:
                pass

    except Exception as e:
        if is_aborted and is_aborted():
            # The abort watcher closed the response; this is not a real error.
            return StreamResult("".join(full_text), "".join(full_thinking), captured_usage)
        err_msg = f"Connection error: {e}"
        if on_token:
            on_token(err_msg)
        return StreamResult(err_msg, "".join(full_thinking), captured_usage)

    return StreamResult("".join(full_text), "".join(full_thinking), captured_usage)


def stream_chat_completion(
    provider_id: str,
    model_id: str,
    messages: List[Dict[str, str]],
    api_key: str = "",
    generation_params: Optional[Dict[str, Any]] = None,
    on_token: Optional[Callable[[str], None]] = None,
    on_thinking: Optional[Callable[[str], None]] = None,
    is_aborted: Optional[Callable[[], bool]] = None,
    on_tool: Optional[Callable[[str, str, str], None]] = None,
    on_usage: Optional[Callable[[Dict[str, Any]], None]] = None,
    tools: Optional[List[Dict[str, Any]]] = None,
    on_native_tool: Optional[Callable[[str, str], None]] = None,
    on_notice: Optional[Callable[[str], None]] = None,
) -> Tuple[str, str]:
    """One turn against one provider.

    `on_tool(name, phase, detail)` is how a provider that *executes its own
    tools* reports them. `phase` is one of:

        ``"running"``  the provider is running the tool; `detail` is the
                       target - a path, a command, whatever it is acting on
        ``"done"``     it finished; `detail` is a short result summary
        ``"failed"``   it did not finish; `detail` is the error

    Optional, and every provider but a plugin-supplied one leaves it None: the
    shipped providers ask the model for a `<tool:name>` tag in its text and this
    app executes that itself, so there is nothing to report. It exists for a
    provider that runs tools server-side, where the tool call happens without
    the text ever naming it.
    """
    params = generation_params or {}
    cap = get_model_capability(model_id, provider_id=provider_id, api_key=api_key)
    # Normalised at the only place it is read, so a level can arrive from a
    # config file, a plugin or a legacy caller in any spelling and behave the
    # same. Three cases, kept apart on purpose:
    #   * nothing given -> whatever detection said this model defaults to
    #   * given as off    -> reasoning stays off, in any spelling
    #   * given as a level-> that level
    raw_level = params.get("reasoning_level")
    level = normalize_level(raw_level) if raw_level not in (None, "") else ""
    if not level:
        level = normalize_level(cap.default_level) or "medium"
    reasoning_level = level

    if provider_id == "opencode_zen":
        provider_id = "opencode"
    if provider_id in ("opencode_local", "local_opencode"):
        provider_id = "local_gguf"
    info = PROVIDERS_CATALOG.get(provider_id)
    if not info:
        return f"Unknown provider: {provider_id}", ""

    if info.needs_custom_auth:
        err_msg = (f"{info.name} needs special authentication, plain API key is not enough.\n"
                   f"{info.auth_hint or 'See provider docs for setup.'}")
        if on_token:
            on_token(err_msg)
        return err_msg, ""

    if provider_id == "anthropic":
        return _stream_anthropic_messages(
            info=info,
            model_id=model_id,
            messages=messages,
            api_key=api_key,
            params=params,
            cap=cap,
            reasoning_level=reasoning_level,
            on_token=on_token,
            on_thinking=on_thinking,
            is_aborted=is_aborted,
            on_usage=on_usage,
            tools=tools,
            on_native_tool=on_native_tool,
            on_notice=on_notice,
        )

    full_text = []
    full_thinking = []
    think_parser = _InlineThinkingParser()
    accumulated_tool_calls: Dict[int, Dict[str, str]] = {}
    native_emit_state: Dict[int, Tuple[float, int]] = {}
    # Detection by doing, not by guessing from the name. A model that streams
    # a reasoning channel has just proved it reasons, which is the one fact no
    # heuristic can supply - and it repairs a cached "no reasoning" verdict.
    observed_reasoning = [False]

    def _mark_reasoning_observed() -> None:
        if observed_reasoning[0]:
            return
        observed_reasoning[0] = True
        try:
            note_reasoning_observed(model_id, provider_id)
        except Exception:
            pass

    if requests is None:
        err_msg = "Error: Python 'requests' package is not installed. Run: pip install requests"
        if on_token:
            on_token(err_msg)
        return err_msg, ""

    base_url = resolve_provider_base_url(provider_id, info.base_url)
    url = build_api_url(base_url, "/chat/completions")
    headers = {
        "Content-Type": "application/json",
        "User-Agent": "CMDAI-CODE/1.0",
    }
    if is_opencode_route(provider_id, base_url):
        # OpenCode Zen/Go require a session id so requests can be routed and
        # prompt-cached. Go models reject requests without it (HTTP 400).
        session_uid = str(params.get("session_id") or "").strip() or str(uuid.uuid4())
        headers["x-opencode-session"] = session_uid
        headers["x-opencode-request"] = str(uuid.uuid4())
        headers["x-opencode-project"] = str(params.get("project_id") or "default")
        if provider_id in ("opencode", "opencode_zen"):
            headers["User-Agent"] = "opencode/1.1.28"

    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
        headers["x-api-key"] = api_key

    use_native_tools = bool(tools and provider_id not in ("local_gguf", "localllmapi"))
    clean_messages = _prepare_openai_messages(messages, use_native_tools=use_native_tools)

    payload: Dict[str, Any] = {
        "model": model_id,
        "messages": clean_messages,
        "temperature": params.get("temperature", 0.3),
        "stream": True,
    }
    if use_native_tools:
        payload["tools"] = tools
        payload["tool_choice"] = "auto"
    # Request token usage statistics in stream chunks (supported by OpenAI, OpenRouter, Groq, Ollama, DeepSeek, etc.)
    if provider_id not in ("anthropic",):
        payload["stream_options"] = {"include_usage": True}

    mt = params.get("max_tokens", 0)
    if mt and int(mt) > 0:
        payload["max_tokens"] = int(mt)

    level = normalize_level(reasoning_level)
    if cap.thinking and level and level != THINKING_OFF:
        # A local model answers to its own window; everything else to the fixed
        # ladder. Both come through one call so no call site can pick the wrong
        # scale for the provider it happens to be serving.
        budget = budget_for(provider_id, level, cap.context_limit)

        # The budget the user picked is only ever larger than the output we
        # asked for if we let it be. `max` is 128k, and a 4k response cannot
        # spend 128k of thinking - the provider rejects the pair rather than
        # silently truncating, so the request has to fit.
        if mt and int(mt) > 0:
            budget = min(budget, max(1024, int(int(mt) * 0.8)))

        if cap.param_style == "reasoning_effort":
            # `extra` and `max` are our vocabulary, not the API's: it tops out at
            # `high`, and sending them through is a 400.
            payload["reasoning_effort"] = clamp_effort(level)
            # The name alone would throw the number away. Where the provider has
            # a field for a budget, send it, so the level means what the bar says
            # it means. Everywhere else it stays ours, and the UI admits it.
            field = effort_budget_field(provider_id)
            if field == "__nested_reasoning__":
                payload["reasoning"] = {"effort": clamp_effort(level),
                                        "max_tokens": budget}
            elif field:
                payload[field] = budget
        elif cap.param_style == "budget_tokens":
            # A numeric ladder, so the top rungs are real here.
            payload["thinking"] = {"type": "enabled", "budget_tokens": budget}
        elif cap.param_style == "chat_template_kwargs":
            payload["chat_template_kwargs"] = {
                "enable_thinking": True,
                "thinking_budget": budget,
            }
        # `param_style == "stream_only"` falls through on purpose: the model
        # reasons on its own and there is no parameter to configure.

    captured_usage: Dict[str, Any] = {}
    try:
        from .resource_limits import record_live_context_limit

        def _capture_ctx_headers(r) -> None:
            try:
                raw_hdr = r.headers.get("X-LocalLLM-Max-Context")
                if raw_hdr and str(raw_hdr).strip().isdigit():
                    hdr_max = int(str(raw_hdr).strip())
                    if hdr_max > 0:
                        captured_usage["max_context_tokens"] = hdr_max
                        record_live_context_limit(provider_id, model_id, hdr_max)
                raw_act = r.headers.get("X-LocalLLM-Active-Context")
                if raw_act and str(raw_act).strip().isdigit():
                    captured_usage["active_n_ctx"] = int(str(raw_act).strip())
            except Exception:
                pass

        is_local_http = provider_id == "localllmapi" or base_url.startswith(
            ("http://127.0.0.1", "http://localhost", "http://192.168.", "http://10.", "http://172.")
        )
        apply_prompt_cache_hints(provider_id, base_url, payload, is_local_http=is_local_http)
        req_timeout = (10.0, 600.0) if is_local_http else (15.0, 300.0)
        resp = _post_stream_with_retry(url, headers, payload, req_timeout, is_aborted=is_aborted)
        if resp is None:
            return StreamResult("".join(full_text), "".join(full_thinking), captured_usage)
        _capture_ctx_headers(resp)
        err_body_initial = (resp.text or "") if resp.status_code != 200 else ""
        raw_err_low = err_body_initial.strip().lower()
        is_ctx_err = resp.status_code == 400 and "context_length_exceeded" in err_body_initial
        is_backend_crash = resp.status_code == 500 and (
            raw_err_low == "internal server error" or "failed to load model" in raw_err_low
        )
        _vision_err_keys = ("image", "vision", "multimodal", "attachment", "media", "content type", "unsupported content")
        if (
            resp.status_code in (400, 422)
            and _has_image_parts(payload.get("messages"))
            and any(k in raw_err_low for k in _vision_err_keys)
        ):
            # A model that claimed vision (or was sent an image anyway) rejected
            # the image. Drop it and retry once, so the turn continues instead
            # of dying with an API error.
            payload["messages"] = _strip_image_parts(payload.get("messages"))
            payload.pop("stream_options", None)
            if on_notice:
                try:
                    on_notice("Vision unavailable on this model/provider — the image was dropped and the request retried without it.")
                except Exception:
                    pass
            resp = _post_stream_with_retry(url, headers, payload, req_timeout, is_aborted=is_aborted)
            if resp is None:
                return StreamResult("".join(full_text), "".join(full_thinking), captured_usage)
            _capture_ctx_headers(resp)
            err_body_initial = (resp.text or "") if resp.status_code != 200 else ""
            raw_err_low = err_body_initial.strip().lower()
            is_ctx_err = resp.status_code == 400 and "context_length_exceeded" in err_body_initial
            is_backend_crash = resp.status_code == 500 and (
                raw_err_low == "internal server error" or "failed to load model" in raw_err_low
            )
        if not is_ctx_err and not is_backend_crash and (
            resp.status_code in (400, 422) or (provider_id == "localllmapi" and resp.status_code == 500)
        ) and any(
            k in payload for k in ("stream_options", "thinking", "reasoning_effort", "reasoning", "chat_template_kwargs", "tools", "tool_choice")
        ):
            # Some endpoints (or GGUF templates in llama-cpp) reject stream_options,
            # custom reasoning fields, or OpenAI tools; retry cleanly without them.
            payload.pop("stream_options", None)
            payload.pop("thinking", None)
            payload.pop("reasoning_effort", None)
            payload.pop("reasoning", None)
            payload.pop("chat_template_kwargs", None)
            payload.pop("cache_prompt", None)
            if provider_id == "localllmapi" or (resp.status_code in (400, 422) and "tool" in raw_err_low):
                payload.pop("tools", None)
                payload.pop("tool_choice", None)
                payload["messages"] = _prepare_openai_messages(messages, use_native_tools=False)
            resp = _post_stream_with_retry(url, headers, payload, req_timeout, is_aborted=is_aborted)
            if resp is None:
                return StreamResult("".join(full_text), "".join(full_thinking), captured_usage)
            _capture_ctx_headers(resp)
        if resp.status_code != 200:
            err_text = resp.text
            clean_err = ""
            try:
                err_json = resp.json()
                if isinstance(err_json, dict):
                    err_obj = err_json.get("error")
                    if isinstance(err_obj, dict):
                        clean_err = err_obj.get("message") or str(err_obj)
                        err_max_ctx = err_obj.get("max_context_tokens")
                        if isinstance(err_max_ctx, (int, float)) and int(err_max_ctx) > 0:
                            captured_usage["max_context_tokens"] = int(err_max_ctx)
                            record_live_context_limit(provider_id, model_id, int(err_max_ctx))
                    elif isinstance(err_obj, str):
                        clean_err = err_obj
                    elif "message" in err_json:
                        clean_err = err_json["message"]
            except Exception:
                clean_err = err_text

            detail = clean_err or err_text
            if provider_id == "localllmapi" and resp.status_code == 500 and detail.strip().lower() == "internal server error":
                detail = (
                    f"LocalLLMAPI failed to load '{model_id}' "
                    f"(unsupported GGUF architecture in llama-cpp-python or insufficient VRAM — switch model via /models)"
                )
            err_msg = f"⚠ API Error [{resp.status_code}]: {detail}"

            if on_token:
                on_token(err_msg)
            return err_msg, ""

        text_complete_drain = False
        drain_lines = 0
        abort_watch = _watch_stream_abort(resp, is_aborted)
        try:
            for line in resp.iter_lines(chunk_size=1):
                if is_aborted and is_aborted():
                    break
                if not line:
                    continue
                try:
                    line_str = line.decode("utf-8", errors="replace")
                except Exception:
                    continue
                if not line_str.startswith("data: "):
                    continue
                data_str = line_str[6:].strip()
                if data_str == "[DONE]":
                    break

                try:
                    chunk = json.loads(data_str)

                    if isinstance(chunk, dict) and chunk.get("error"):
                        err_obj = chunk["error"]
                        err_detail = err_obj.get("message") if isinstance(err_obj, dict) else str(err_obj)
                        err_msg = f"Provider error: {err_detail}"
                        if on_token:
                            on_token(err_msg)
                        return err_msg, "".join(full_thinking)

                    # 1. Capture usage metadata if provided by endpoint (OpenAI, OpenRouter, Groq, Ollama, LocalLLMAPI, etc.)
                    raw_usage = chunk.get("usage") or chunk.get("x_groq", {}).get("usage")
                    if not raw_usage and ("prompt_eval_count" in chunk or "eval_count" in chunk):
                        raw_usage = {
                            "prompt_tokens": chunk.get("prompt_eval_count", 0),
                            "completion_tokens": chunk.get("eval_count", 0),
                            "total_tokens": (chunk.get("prompt_eval_count", 0) or 0) + (chunk.get("eval_count", 0) or 0),
                        }
                    if not raw_usage:
                        msg_obj = chunk.get("message") or {}
                        if isinstance(msg_obj, dict) and "usage" in msg_obj:
                            raw_usage = msg_obj["usage"]
                        elif chunk.get("type") == "message_delta" and "usage" in chunk:
                            raw_usage = chunk["usage"]

                    if raw_usage and isinstance(raw_usage, dict):
                        _extract_usage_details(raw_usage, captured_usage, provider_id, model_id)

                    if text_complete_drain:
                        drain_lines += 1
                        if (captured_usage.get("completion_tokens") and chunk.get("type") != "message_start") or drain_lines >= 6:
                            break
                        continue

                    delta = {}
                    choices = chunk.get("choices")
                    if choices and isinstance(choices, list) and len(choices) > 0:
                        first_choice = choices[0]
                        if isinstance(first_choice, dict):
                            delta = first_choice.get("delta") or {}
                            if not delta and "text" in first_choice:
                                delta = {"content": first_choice.get("text", "")}
                    elif "delta" in chunk and isinstance(chunk["delta"], dict):
                        delta = chunk["delta"]
                    elif "message" in chunk and isinstance(chunk["message"], dict):
                        delta = chunk["message"]
                    elif "response" in chunk and isinstance(chunk["response"], str):
                        delta = {"content": chunk["response"]}
                    elif not raw_usage:
                        continue

                    reasoning_delta = (
                        delta.get("reasoning_content")
                        or delta.get("reasoning")
                        or delta.get("reasoning_text")
                        or delta.get("thinking")
                        or ""
                    )
                    if not reasoning_delta:
                        # OpenRouter and several gateways stream reasoning as
                        # an array of {type, text|summary} parts.
                        details = delta.get("reasoning_details")
                        if isinstance(details, list):
                            reasoning_delta = "".join(
                                str(part.get("text") or part.get("summary") or "")
                                for part in details
                                if isinstance(part, dict)
                            )
                    if reasoning_delta:
                        _mark_reasoning_observed()
                        full_thinking.append(reasoning_delta)
                        if on_thinking:
                            on_thinking(reasoning_delta)

                    tc_deltas = delta.get("tool_calls")
                    if isinstance(tc_deltas, list) and tc_deltas:
                        for pos_i, tc in enumerate(tc_deltas):
                            if not isinstance(tc, dict):
                                continue
                            raw_idx = tc.get("index")
                            tc_idx = int(raw_idx) if raw_idx is not None else pos_i
                            entry = accumulated_tool_calls.setdefault(tc_idx, {"id": "", "name": "", "arguments": ""})
                            if tc.get("id"):
                                entry["id"] = str(tc["id"])
                            fn = tc.get("function") or {}
                            if isinstance(fn, dict):
                                fn_name = fn.get("name")
                                if fn_name:
                                    entry["name"] = str(fn_name)
                                fn_args = fn.get("arguments")
                                if fn_args:
                                    entry["arguments"] += str(fn_args)
                            _emit_native_tool_progress(
                                on_native_tool, native_emit_state, tc_idx,
                                str(entry.get("name") or ""), str(entry.get("arguments") or ""),
                            )

                    content_delta = delta.get("content", "") or delta.get("text", "") or ""
                    if not content_delta:
                        continue

                    c_parts, t_parts = think_parser.feed(content_delta)
                    for tp in t_parts:
                        _mark_reasoning_observed()
                        full_thinking.append(tp)
                        if on_thinking:
                            on_thinking(tp)
                    for cp in c_parts:
                        full_text.append(cp)
                        if on_token:
                            on_token(cp)
                    if c_parts and not accumulated_tool_calls and is_stream_tool_or_turn_complete("".join(full_text)):
                        if captured_usage.get("completion_tokens"):
                            break
                        text_complete_drain = True

                except Exception:
                    continue
        finally:
            if abort_watch is not None:
                abort_watch.set()
            try:
                if hasattr(resp, "close"):
                    resp.close()
            except Exception:
                pass

        c_tail, t_tail = think_parser.flush()
        for tp in t_tail:
            _mark_reasoning_observed()
            full_thinking.append(tp)
            if on_thinking:
                on_thinking(tp)
        for cp in c_tail:
            full_text.append(cp)
            if on_token:
                on_token(cp)

        _finalize_accumulated_tool_calls(accumulated_tool_calls, full_text, captured_usage, on_token=on_token)
        _finalize_stream_usage(captured_usage, messages, full_text, full_thinking)

        if on_usage:
            try:
                on_usage(captured_usage)
            except Exception:
                pass

    except Exception as e:
        if is_aborted and is_aborted():
            # The abort watcher closed the response; this is not a real error.
            return StreamResult("".join(full_text), "".join(full_thinking), captured_usage)
        err_msg = f"Connection error: {e}"
        if on_token:
            on_token(err_msg)
        return StreamResult(err_msg, "".join(full_thinking), captured_usage)

    return StreamResult("".join(full_text), "".join(full_thinking), captured_usage)


def load_custom_providers() -> None:
    try:
        from .settings import get_settings
        settings = get_settings()
        custom_provs = settings.get_custom_providers()
        for pid, pdata in custom_provs.items():
            if not isinstance(pdata, dict):
                continue
            name = pdata.get("name") or pid
            base_url = pdata.get("base_url") or ""
            models = pdata.get("default_models") or []
            PROVIDERS_CATALOG[pid] = ProviderInfo(
                id=pid,
                name=name,
                base_url=base_url,
                key_url="",
                provider_type="cloud",
                default_models=list(models),
                supports_remote_fetch=True,
                models_endpoint="/models",
            )
    except Exception:
        pass


load_custom_providers()
