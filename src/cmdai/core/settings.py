import copy
import json
import os
import re
import time
from typing import Any, Dict, List, Optional

from .keybinds import DEFAULT_KEYBINDS

DEFAULT_CONFIG: Dict[str, Any] = {
    "version": "1.0.0",
    "app_name": "CMDAI",
    "models_dir": "models",
    "default_model": "",
    "default_provider": "local_gguf",
    "cmdai_code_path": r"E:\CMDAI CODE\cmdai.py",
    # A subagent may run on a different model than the chat it was spawned
    # from. Empty means "the same one".
    #
    # This exists because inheriting is not always safe. A subagent inherits the
    # chat's provider, and when that provider is a local bridge the subagent
    # gets a tool loop instead of a report - the window opens on an empty card
    # with the task at the bottom and nothing above it, and nothing in the
    # transcript says why.
    "subagent_provider": "",
    "subagent_model": "",
    "orchestrator": {
        "presets": [],
        # 0 = unlimited handoffs within one orchestrator turn.
        "max_handoffs": 0,
    },
    "generation": {
        "temperature": 0.3,
        "top_p": 0.95,
        "max_tokens": 0,
        "repetition_penalty": 1.1,
        # A remembered effort level, not a switch. Whether the model reasons at
        # all is detected per model, so there is no "off" stored here - an
        # empty value just means "use whatever the model defaults to".
        "reasoning_level": "",
    },
    "agent": {
        "enabled": True,
        "mode": "auto",
        "max_iterations": 25,
        "auto_approve_readonly": True,
    },
    "browser": {
        "enabled": False,
    },
    "permissions": {
        "web": "allow",
        "ask": "allow",
        "todo": "allow",
        "memory": "allow",
        "models": "allow",
        "cmdai_code": "allow",
        "system": {
            "sysinfo": "allow",
            "processes": "allow",
            "clipboard_get": "allow",
            "clipboard_set": "allow",
            "notify": "allow",
            "open_app": "allow",
            "open_url": "allow",
            "volume": "allow",
            "kill_process": "ask",
            "*": "ask",
        },
        "read": "allow",
        "ls": "allow",
        "glob": "allow",
        "search": "allow",
        "write": "ask",
        "edit": "ask",
        "command": {
            "git status*": "allow",
            "git diff*": "allow",
            "git log*": "allow",
            "*": "ask",
        },
    },
    "permissions_by_mode": {
        "auto": {"read": "allow", "ls": "allow", "glob": "allow", "search": "allow", "write": "allow", "edit": "allow"},
        "plan": {"read": "allow", "ls": "allow", "glob": "allow", "search": "allow", "write": "deny", "edit": "deny"},
        "code": {"read": "allow", "ls": "allow", "glob": "allow", "search": "allow", "write": "ask", "edit": "ask"},
    },
    "server": {
        "enabled": True,
        "port": 11434,
        "host": "127.0.0.1",
    },
    "updates": {
        # `auto_update` is a git pull the user did not ask for, so it stays off
        # until they turn it on. `check_on_start` only reports; it never pulls.
        "auto_update": False,
        "check_on_start": True,
        "interval_hours": 24,
        "last_check": 0,
    },
    "settings": {
        "confirm_exit": False,
        "auto_copy_selection": True,
        "enable_thinking_animation": True,
        "use_system_keyring": False,
        "hide_context_on_type": True,
    },
    "ui": {
        "surface": "pure-black",
        "accent": "blue",
        "hero_logo": "full",
        "show_hero_version": True,
        "session_tabs": "auto",
        "timeline_rail": True,
        "chat_scrollbar": False,
        "chat_density": "comfortable",
        "show_timestamps": True,
        "show_token_speed": True,
        "expand_thinking": False,
        "scroll_on_send": "jump to latest",
        "auto_name_sessions": True,
        "desktop_notifications": True,
    },
    "keybinds": dict(DEFAULT_KEYBINDS),
    "api_keys": {},
    "custom_models": {},
    "installed_loaders": ["vulkan", "cpu"],
    "active_loader": "cpu",
    "flash_attn": True,
    "kv_cache_type": "auto",
    "voice": {
        "provider": "local",
        "model": "small",
        "language": "auto",
    },
}


class SettingsManager:

    def __init__(self, base_dir: Optional[str] = None):
        if base_dir:
            self.base_dir = os.path.abspath(base_dir)
        else:
            here = os.path.dirname(os.path.abspath(__file__))
            self.base_dir = os.path.dirname(os.path.dirname(os.path.dirname(here)))

        self.config_path = os.path.join(self.base_dir, "config.json")
        self.cmdai_settings_path = os.path.join(self.base_dir, ".CMDAISETTINGS.json")
        self.config = self._load_config()
        self._load_cmdai_settings()

    def _load_config(self) -> Dict[str, Any]:
        path = self.config_path
        if not os.path.exists(path):
            example_path = os.path.join(self.base_dir, "config.example.json")
            if os.path.exists(example_path):
                path = example_path

        if os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                # Deep copy + merge nested sections so newly introduced default keys
                # (e.g. keybinds, updates, settings flags) are preserved when loading
                # an older config.json.
                merged = copy.deepcopy(DEFAULT_CONFIG)
                if isinstance(data, dict):
                    nested_sections = (
                        "settings",
                        "ui",
                        "updates",
                        "voice",
                        "generation",
                        "agent",
                        "browser",
                        "server",
                        "permissions",
                        "permissions_by_mode",
                        "keybinds",
                        "orchestrator",
                    )
                    for k, v in data.items():
                        if k in nested_sections and isinstance(v, dict) and isinstance(merged.get(k), dict):
                            merged[k].update(v)
                        else:
                            merged[k] = v
                self._merge_shared_providers(merged)
                return merged
            except Exception:
                pass
        merged = copy.deepcopy(DEFAULT_CONFIG)
        self._merge_shared_providers(merged)
        return merged

    def _load_cmdai_settings(self) -> None:
        if os.path.exists(self.cmdai_settings_path):
            try:
                with open(self.cmdai_settings_path, "r", encoding="utf-8") as f:
                    s_data = json.load(f)
                    if "settings" not in self.config:
                        self.config["settings"] = {}
                    self.config["settings"].update(s_data)
                    if "server_port" in s_data:
                        self.config.setdefault("server", {})["port"] = s_data["server_port"]
                    if "default_provider" in s_data:
                        self.config["default_provider"] = s_data["default_provider"]
            except Exception:
                pass

    _SHARED_STORE_PATH = os.path.join(os.path.expanduser("~"), ".cmdai", "shared_providers.json")

    def _peer_config_paths(self, cfg_hint: Optional[Dict[str, Any]] = None) -> List[str]:
        """Locate sibling CMDAI / CMDAI-CODE config.json files for bidirectional sharing."""
        self_norm = os.path.normcase(os.path.abspath(self.config_path))
        candidates: List[str] = []
        hint_code = ""
        if isinstance(cfg_hint, dict):
            hint_code = str(cfg_hint.get("cmdai_code_path") or "").strip()
        if not hint_code:
            hint_code = str(DEFAULT_CONFIG.get("cmdai_code_path") or "").strip()
        if hint_code:
            code_dir = os.path.dirname(os.path.abspath(os.path.expanduser(hint_code)))
            candidates.append(os.path.join(code_dir, "config.json"))
        for root_dir in (
            r"E:\CMDAI CODE",
            r"D:\CMDAI CODE",
            r"E:\CMDAI-CODE",
            os.path.join(os.path.expanduser("~"), "CMDAI-CODE"),
            os.path.join(os.path.expanduser("~"), "CMDAI CODE"),
            r"E:\CMDAI",
            os.path.join(os.path.expanduser("~"), "CMDAI"),
        ):
            candidates.append(os.path.join(root_dir, "config.json"))
        out: List[str] = []
        seen = {self_norm}
        for p in candidates:
            norm_p = os.path.normcase(os.path.abspath(p))
            if norm_p in seen:
                continue
            seen.add(norm_p)
            if os.path.isfile(norm_p):
                out.append(norm_p)
        return out

    @staticmethod
    def _merge_provider_payload(dst: Dict[str, Any], src: Dict[str, Any]) -> None:
        """Merge api_keys, provider_urls, custom_providers, and custom_models without overwriting non-empty values."""
        if not isinstance(src, dict):
            return
        src_keys = src.get("api_keys")
        if isinstance(src_keys, dict):
            dst_keys = dst.setdefault("api_keys", {})
            if isinstance(dst_keys, dict):
                for k, v in src_keys.items():
                    val = str(v or "").strip()
                    if val and not str(dst_keys.get(k) or "").strip():
                        dst_keys[k] = val

        src_urls = src.get("provider_urls")
        if isinstance(src_urls, dict):
            dst_urls = dst.setdefault("provider_urls", {})
            if isinstance(dst_urls, dict):
                for k, v in src_urls.items():
                    val = str(v or "").strip().rstrip("/")
                    if val and not str(dst_urls.get(k) or "").strip():
                        dst_urls[k] = val

        src_provs = src.get("custom_providers")
        if isinstance(src_provs, dict):
            dst_provs = dst.setdefault("custom_providers", {})
            if isinstance(dst_provs, dict):
                for pid, pinfo in src_provs.items():
                    if isinstance(pinfo, dict) and pid not in dst_provs:
                        dst_provs[pid] = copy.deepcopy(pinfo)

        src_models = src.get("custom_models")
        if isinstance(src_models, dict):
            dst_models = dst.setdefault("custom_models", {})
            if isinstance(dst_models, dict):
                for pid, mlist in src_models.items():
                    if not isinstance(mlist, list):
                        continue
                    cur = dst_models.setdefault(pid, [])
                    if not isinstance(cur, list):
                        cur = []
                        dst_models[pid] = cur
                    for m in mlist:
                        ms = str(m or "").strip()
                        if ms and ms not in cur:
                            cur.append(ms)

        src_sel = src.get("model_selector")
        if isinstance(src_sel, dict):
            dst_sel = dst.setdefault("model_selector", {})
            if isinstance(dst_sel, dict):
                for key_name, cap in (("recent", 20), ("pinned", 30), ("favorites", 50)):
                    s_list = src_sel.get(key_name)
                    if not isinstance(s_list, list):
                        continue
                    cur_list = dst_sel.setdefault(key_name, [])
                    if not isinstance(cur_list, list):
                        cur_list = []
                        dst_sel[key_name] = cur_list
                    for entry in s_list:
                        es = str(entry or "").strip()
                        if es and es not in cur_list:
                            cur_list.append(es)
                    if len(cur_list) > cap:
                        dst_sel[key_name] = cur_list[:cap]

        src_orch = src.get("orchestrator")
        if isinstance(src_orch, dict) and isinstance(src_orch.get("presets"), list):
            dst_orch = dst.setdefault("orchestrator", {})
            if isinstance(dst_orch, dict):
                cur_presets = dst_orch.setdefault("presets", [])
                if not isinstance(cur_presets, list):
                    cur_presets = []
                    dst_orch["presets"] = cur_presets
                seen_ids = {str(p.get("id") or "") for p in cur_presets if isinstance(p, dict) and p.get("id")}
                for p in src_orch["presets"]:
                    if isinstance(p, dict):
                        pid = str(p.get("id") or "")
                        if pid and pid not in seen_ids:
                            seen_ids.add(pid)
                            cur_presets.append(copy.deepcopy(p))

        src_set = src.get("settings")
        if isinstance(src_set, dict) and "visible_models" in src_set:
            dst_set = dst.setdefault("settings", {})
            if isinstance(dst_set, dict) and "visible_models" not in dst_set and src_set["visible_models"]:
                dst_set["visible_models"] = copy.deepcopy(src_set["visible_models"])

    def _merge_shared_providers(self, merged: Dict[str, Any]) -> None:
        sources: List[str] = []
        if os.path.isfile(self._SHARED_STORE_PATH):
            sources.append(self._SHARED_STORE_PATH)
        sources.extend(self._peer_config_paths(merged))
        for spath in sources:
            try:
                with open(spath, "r", encoding="utf-8") as f:
                    s_data = json.load(f)
                self._merge_provider_payload(merged, s_data)
            except Exception:
                pass

    def _write_shared_providers(self, deleted_api_key: str = "") -> None:
        try:
            shared: Dict[str, Any] = {}
            if os.path.isfile(self._SHARED_STORE_PATH):
                try:
                    with open(self._SHARED_STORE_PATH, "r", encoding="utf-8") as f:
                        loaded = json.load(f)
                    if isinstance(loaded, dict):
                        shared = loaded
                except Exception:
                    shared = {}
            # Apply current config values over shared store for keys/urls/custom_providers/custom_models
            cur_keys = self.config.get("api_keys")
            if isinstance(cur_keys, dict):
                dst_keys = shared.setdefault("api_keys", {})
                for k, v in cur_keys.items():
                    val = str(v or "").strip()
                    if val:
                        dst_keys[k] = val
            if deleted_api_key:
                dst_keys = shared.get("api_keys")
                if isinstance(dst_keys, dict):
                    dst_keys.pop(deleted_api_key, None)

            cur_urls = self.config.get("provider_urls")
            if isinstance(cur_urls, dict):
                dst_urls = shared.setdefault("provider_urls", {})
                for k, v in cur_urls.items():
                    val = str(v or "").strip().rstrip("/")
                    if val:
                        dst_urls[k] = val

            cur_provs = self.config.get("custom_providers")
            if isinstance(cur_provs, dict):
                dst_provs = shared.setdefault("custom_providers", {})
                for pid, pinfo in cur_provs.items():
                    if isinstance(pinfo, dict):
                        dst_provs[pid] = copy.deepcopy(pinfo)

            cur_models = self.config.get("custom_models")
            if isinstance(cur_models, dict):
                dst_models = shared.setdefault("custom_models", {})
                for pid, mlist in cur_models.items():
                    if isinstance(mlist, list):
                        cur_list = dst_models.setdefault(pid, [])
                        for m in mlist:
                            ms = str(m or "").strip()
                            if ms and ms not in cur_list:
                                cur_list.append(ms)

            cur_sel = self.config.get("model_selector")
            if isinstance(cur_sel, dict):
                dst_sel = shared.setdefault("model_selector", {})
                if isinstance(dst_sel, dict):
                    for key_name, cap in (("recent", 20), ("pinned", 30), ("favorites", 50)):
                        c_list = cur_sel.get(key_name)
                        if not isinstance(c_list, list):
                            continue
                        prev_list = dst_sel.get(key_name) if isinstance(dst_sel.get(key_name), list) else []
                        merged_list: List[str] = []
                        for entry in [*c_list, *prev_list]:
                            es = str(entry or "").strip()
                            if es and es not in merged_list:
                                merged_list.append(es)
                        dst_sel[key_name] = merged_list[:cap]

            cur_orch = self.config.get("orchestrator")
            if isinstance(cur_orch, dict) and isinstance(cur_orch.get("presets"), list):
                dst_orch = shared.setdefault("orchestrator", {})
                if isinstance(dst_orch, dict):
                    prev_p = dst_orch.get("presets") if isinstance(dst_orch.get("presets"), list) else []
                    merged_p: List[Dict[str, Any]] = []
                    seen_p = set()
                    for p in [*cur_orch["presets"], *prev_p]:
                        if isinstance(p, dict):
                            pid = str(p.get("id") or "")
                            if pid and pid not in seen_p:
                                seen_p.add(pid)
                                merged_p.append(copy.deepcopy(p))
                    dst_orch["presets"] = merged_p

            cur_set = self.config.get("settings")
            if isinstance(cur_set, dict) and cur_set.get("visible_models") is not None:
                shared.setdefault("settings", {})["visible_models"] = copy.deepcopy(cur_set["visible_models"])

            os.makedirs(os.path.dirname(self._SHARED_STORE_PATH), exist_ok=True)
            tmp_p = self._SHARED_STORE_PATH + ".tmp"
            with open(tmp_p, "w", encoding="utf-8") as f:
                json.dump(shared, f, indent=2, ensure_ascii=False)
            os.replace(tmp_p, self._SHARED_STORE_PATH)
        except Exception:
            pass

    def save_config(self, deleted_api_key: str = "") -> bool:
        try:
            with open(self.config_path, "w", encoding="utf-8") as f:
                json.dump(self.config, f, indent=2, ensure_ascii=False)

            s_dict = dict(self.config.get("settings", {}))
            if "server" in self.config and "port" in self.config["server"]:
                s_dict["server_port"] = self.config["server"]["port"]
            if "default_provider" in self.config:
                s_dict["default_provider"] = self.config["default_provider"]

            with open(self.cmdai_settings_path, "w", encoding="utf-8") as f:
                json.dump(s_dict, f, indent=2, ensure_ascii=False)
            self._write_shared_providers(deleted_api_key=deleted_api_key)
            return True
        except Exception:
            return False

    _KEYRING_SERVICE = "CMDAI"
    _PROVIDER_ENV_ALIASES: Dict[str, tuple[str, ...]] = {
        "gemini": ("GOOGLE_API_KEY", "GEMINI_API_KEY"),
        "huggingface": ("HF_TOKEN", "HUGGINGFACE_API_KEY", "HUGGINGFACEHUB_API_TOKEN"),
        "ovh": ("OVH_AI_ENDPOINTS_ACCESS_TOKEN", "OVH_API_KEY"),
    }

    def _env_names_for_provider(self, provider_id: str) -> List[str]:
        pid = str(provider_id or "").strip().lower()
        names = list(self._PROVIDER_ENV_ALIASES.get(pid, ()))
        for cand in (f"{pid.upper()}_API_KEY", f"{pid.upper()}_KEY"):
            if cand not in names:
                names.append(cand)
        return names

    def _keyring_get(self, provider_id: str) -> str:
        try:
            import keyring
            pid = str(provider_id or "").strip().lower()
            for svc in (self._KEYRING_SERVICE, "CMDAI_CODE" if self._KEYRING_SERVICE != "CMDAI_CODE" else "CMDAI"):
                val = keyring.get_password(svc, pid)
                if val and str(val).strip():
                    return str(val).strip()
            return ""
        except Exception:
            return ""

    def _keyring_set(self, provider_id: str, key: str) -> bool:
        try:
            import keyring
            pid = str(provider_id or "").strip().lower()
            clean = key.strip()
            if clean:
                keyring.set_password(self._KEYRING_SERVICE, pid, clean)
            else:
                try:
                    keyring.delete_password(self._KEYRING_SERVICE, pid)
                except Exception:
                    pass
            return True
        except Exception:
            return False

    def get_api_key_source(self, provider_id: str) -> str:
        for name in self._env_names_for_provider(provider_id):
            val = os.environ.get(name)
            if val and val.strip():
                return "env"
        if self._keyring_get(provider_id):
            return "keyring"
        api_keys = self.config.get("api_keys", {})
        if isinstance(api_keys, dict) and str(api_keys.get(provider_id, "") or "").strip():
            return "config"
        return ""

    def get_api_key(self, provider_id: str) -> str:
        for name in self._env_names_for_provider(provider_id):
            val = os.environ.get(name)
            if val and val.strip():
                return val.strip()

        kr_val = self._keyring_get(provider_id)
        if kr_val:
            return kr_val

        api_keys = self.config.get("api_keys", {})
        return str(api_keys.get(provider_id, "") or "").strip()

    def set_api_key(self, provider_id: str, key: str) -> bool:
        clean_k = key.strip()
        deleted_id = provider_id if not clean_k else ""
        use_kr = bool(self.config.get("settings", {}).get("use_system_keyring", False))
        if use_kr and self._keyring_set(provider_id, clean_k):
            api_keys = self.config.setdefault("api_keys", {})
            if isinstance(api_keys, dict) and provider_id in api_keys:
                api_keys.pop(provider_id, None)
            return self.save_config(deleted_api_key=deleted_id)

        if "api_keys" not in self.config:
            self.config["api_keys"] = {}
        if clean_k:
            self.config["api_keys"][provider_id] = clean_k
        else:
            self.config["api_keys"].pop(provider_id, None)
        return self.save_config(deleted_api_key=deleted_id)

    def get_provider_base_url(self, provider_id: str, default_url: str = "") -> str:
        env_key = f"{str(provider_id or '').upper()}_BASE_URL"
        env_val = os.environ.get(env_key)
        if env_val and env_val.strip():
            return env_val.strip().rstrip("/")
        urls = self.config.get("provider_urls", {})
        if isinstance(urls, dict):
            saved = str(urls.get(provider_id) or "").strip()
            if saved:
                return saved.rstrip("/")
        return str(default_url or "").strip().rstrip("/")

    def set_provider_base_url(self, provider_id: str, url: str) -> bool:
        if "provider_urls" not in self.config or not isinstance(self.config["provider_urls"], dict):
            self.config["provider_urls"] = {}
        clean = str(url or "").strip().rstrip("/")
        if clean:
            self.config["provider_urls"][provider_id] = clean
        else:
            self.config["provider_urls"].pop(provider_id, None)
        return self.save_config()

    def get(self, key: str, default: Any = None) -> Any:
        return self.config.get(key, default)

    def set(self, key: str, value: Any) -> bool:
        self.config[key] = value
        return self.save_config()

    def get_custom_models(self, provider_id: str) -> List[str]:
        c_dict = self.config.get("custom_models", {})
        if not isinstance(c_dict, dict):
            return []
        return list(c_dict.get(provider_id, []))

    def add_custom_model(self, provider_id: str, model_id: str) -> bool:
        if "custom_models" not in self.config or not isinstance(self.config["custom_models"], dict):
            self.config["custom_models"] = {}
        prov_list = self.config["custom_models"].setdefault(provider_id, [])
        clean_id = model_id.strip()
        if clean_id and clean_id not in prov_list:
            prov_list.append(clean_id)
            return self.save_config()
        return True

    def get_custom_providers(self) -> Dict[str, Dict[str, Any]]:
        c_provs = self.config.get("custom_providers", {})
        if not isinstance(c_provs, dict):
            return {}
        return dict(c_provs)

    def add_custom_provider(
        self,
        name: str,
        base_url: str,
        api_key: str = "",
        default_model: str = "",
        provider_id: str = "",
    ) -> str:
        if "custom_providers" not in self.config or not isinstance(self.config["custom_providers"], dict):
            self.config["custom_providers"] = {}

        name_clean = name.strip()
        if not provider_id:
            provider_id = re.sub(r'[^a-z0-9_]+', '_', name_clean.lower()).strip('_')
            if not provider_id:
                provider_id = f"custom_{int(time.time())}"

        url_clean = base_url.strip().rstrip("/")
        models = [default_model.strip()] if default_model.strip() else []

        self.config["custom_providers"][provider_id] = {
            "id": provider_id,
            "name": name_clean,
            "base_url": url_clean,
            "default_models": models,
        }
        if api_key.strip():
            self.set_api_key(provider_id, api_key.strip())
        if url_clean:
            self.set_provider_base_url(provider_id, url_clean)
        if default_model.strip():
            self.add_custom_model(provider_id, default_model.strip())
        self.save_config()
        return provider_id

    def get_orchestrator_presets(self) -> List[Dict[str, Any]]:
        """Return saved Orchestrator (Planner -> Coder) presets, migrating legacy single config if needed."""
        orch = self.config.setdefault("orchestrator", {})
        if not isinstance(orch, dict):
            orch = {}
            self.config["orchestrator"] = orch
        presets = orch.get("presets")
        if not isinstance(presets, list):
            presets = []
            orch["presets"] = presets
        # Auto-migrate legacy single planner/coder fields if presets list is empty
        if not presets:
            p_mod = str(orch.get("planner_model") or "").strip()
            c_mod = str(orch.get("coder_model") or "").strip()
            if p_mod and c_mod:
                p_prov = str(orch.get("planner_provider") or "").strip()
                c_prov = str(orch.get("coder_provider") or "").strip()
                migrated = {
                    "id": f"orch_{int(time.time() * 1000)}",
                    "name": "Orchestrator 1",
                    "planner_provider": p_prov,
                    "planner_model": p_mod,
                    "coder_provider": c_prov,
                    "coder_model": c_mod,
                    "max_handoffs": int(orch.get("max_handoffs", 0) or 0),
                }
                presets.append(migrated)
                self.save_config()
        return [dict(p) for p in presets if isinstance(p, dict)]

    def next_orchestrator_name(self) -> str:
        """Return the first unused numbered Orchestrator name (e.g. 'Orchestrator 1')."""
        presets = self.get_orchestrator_presets()
        used = {str(p.get("name") or "").strip().lower() for p in presets}
        n = 1
        while f"orchestrator {n}" in used:
            n += 1
        return f"Orchestrator {n}"

    def get_orchestrator_preset(self, preset_id: str) -> Optional[Dict[str, Any]]:
        """Find an Orchestrator preset by ID (or fallback by exact name)."""
        pid = str(preset_id or "").strip()
        if not pid:
            return None
        presets = self.get_orchestrator_presets()
        for p in presets:
            if str(p.get("id") or "") == pid:
                return p
        for p in presets:
            if str(p.get("name") or "") == pid:
                return p
        return None

    def save_orchestrator_preset(self, preset: Dict[str, Any]) -> Dict[str, Any]:
        """Insert or update an Orchestrator preset and persist config."""
        orch = self.config.setdefault("orchestrator", {})
        presets = orch.setdefault("presets", [])
        if not isinstance(presets, list):
            presets = []
            orch["presets"] = presets
        p_prov = str(preset.get("planner_provider") or "").strip()
        p_mod = str(preset.get("planner_model") or "").strip()
        c_prov = str(preset.get("coder_provider") or "").strip()
        c_mod = str(preset.get("coder_model") or "").strip()
        name = " ".join(str(preset.get("name") or "").strip().split())
        pid = str(preset.get("id") or "").strip() or f"orch_{int(time.time() * 1000)}"
        if not name:
            used = {str(p.get("name") or "").strip().lower() for p in presets if isinstance(p, dict) and str(p.get("id") or "") != pid}
            n = 1
            while f"orchestrator {n}" in used:
                n += 1
            name = f"Orchestrator {n}"
        entry = {
            "id": pid,
            "name": name or pid,
            "planner_provider": p_prov,
            "planner_model": p_mod,
            "coder_provider": c_prov,
            "coder_model": c_mod,
            "max_handoffs": int(preset.get("max_handoffs", orch.get("max_handoffs", 0)) or 0),
        }
        for idx, existing in enumerate(presets):
            if isinstance(existing, dict) and str(existing.get("id") or "") == pid:
                presets[idx] = entry
                break
        else:
            presets.append(entry)
        self.save_config()
        return entry

    def delete_orchestrator_preset(self, preset_id: str) -> bool:
        """Delete an Orchestrator preset by ID and persist config."""
        pid = str(preset_id or "").strip()
        orch = self.config.get("orchestrator") or {}
        presets = orch.get("presets") if isinstance(orch, dict) else None
        if not pid or not isinstance(presets, list):
            return False
        before = len(presets)
        orch["presets"] = [p for p in presets if not (isinstance(p, dict) and str(p.get("id") or "") == pid)]
        if len(orch["presets"]) != before:
            self.save_config()
            return True
        return False


_instance: Optional[SettingsManager] = None


def get_settings() -> SettingsManager:
    global _instance
    if _instance is None:
        _instance = SettingsManager()
    return _instance
