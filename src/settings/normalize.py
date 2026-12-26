from __future__ import annotations

import re
from ipaddress import IPv4Address, ip_address
from typing import Any

from settings import schema
from settings.mode import (
    SELECTED_SOURCE_PRESET_FILE_NAME_KEY_WINWS2,
)


def _as_panel_side(value, default: str) -> str:
    """Сторона панели расширенного режима.

    Проверку держим здесь, а не в ui: настройки должны нормализоваться
    без импорта интерфейса, иначе их нельзя прочитать в фоновом потоке.
    """
    key = str(value or "").strip().lower()
    return key if key in ("left", "right", "top") else str(default)

def as_dict(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def as_bool(value: object, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in {"1", "true", "yes", "on"}:
            return True
        if text in {"0", "false", "no", "off"}:
            return False
    return bool(default)


def as_int(value: object, default: int, *, minimum: int | None = None, maximum: int | None = None) -> int:
    try:
        result = int(value)  # type: ignore[arg-type]
    except Exception:
        result = int(default)
    if minimum is not None:
        result = max(minimum, result)
    if maximum is not None:
        result = min(maximum, result)
    return result


def as_nullable_int(value: object) -> int | None:
    try:
        return int(value)  # type: ignore[arg-type]
    except Exception:
        return None


def as_str(value: object, default: str = "") -> str:
    if value is None:
        return str(default or "")
    return str(value)


def as_clean_str(value: object, default: str = "") -> str:
    return as_str(value, default).strip()


def as_nullable_str(value: object) -> str | None:
    text = as_clean_str(value)
    return text or None


def as_str_in(value: object, allowed: frozenset[str], default: str) -> str:
    text = as_clean_str(value).lower()
    if text in allowed:
        return text
    return default


def normalize_hex_secret(value: object) -> str:
    text = as_clean_str(value).lower()
    if len(text) != 32:
        return ""
    if not all(ch in "0123456789abcdef" for ch in text):
        return ""
    return text


def normalize_domain(value: object) -> str:
    text = as_clean_str(value).strip(".").lower()
    if not text or len(text) > 253:
        return ""
    labels = text.split(".")
    if any(not label or len(label) > 63 for label in labels):
        return ""
    allowed = set("abcdefghijklmnopqrstuvwxyz0123456789-")
    for label in labels:
        if label.startswith("-") or label.endswith("-"):
            return ""
        if any(ch not in allowed for ch in label):
            return ""
    return text


def unique_str_list(value: object) -> list[str]:
    if not isinstance(value, (list, tuple, set)):
        return []
    result: list[str] = []
    seen: set[str] = set()
    for item in value:
        text = as_clean_str(item)
        if not text:
            continue
        normalized = text.lower()
        if normalized in seen:
            continue
        seen.add(normalized)
        result.append(text)
    return result


def _is_valid_domain(value: str) -> bool:
    if not value or len(value) > 253:
        return False
    if value.startswith(".") or value.endswith("."):
        return False
    labels = value.split(".")
    if len(labels) < 2:
        return False
    for label in labels:
        if not label or len(label) > 63:
            return False
        if label[0] == "-" or label[-1] == "-":
            return False
        if not all(ch.isalnum() or ch == "-" for ch in label):
            return False
    return len(labels[-1]) >= 2 and any(ch.isalpha() for ch in labels[-1])


def unique_domain_list(value: object) -> list[str]:
    if isinstance(value, str):
        raw_items = value.replace(",", " ").replace(";", " ").split()
    elif isinstance(value, (list, tuple, set)):
        raw_items = []
        for item in value:
            if isinstance(item, str):
                raw_items.extend(item.replace(",", " ").replace(";", " ").split())
    else:
        raw_items = []
    result: list[str] = []
    seen: set[str] = set()
    for item in raw_items:
        domain = item.strip().lower()
        if domain in seen or not _is_valid_domain(domain):
            continue
        seen.add(domain)
        result.append(domain)
    return result


def unique_dc_ip_list(value: object) -> list[str]:
    if isinstance(value, str):
        raw_items = value.replace(",", " ").replace(";", " ").split()
    elif isinstance(value, (list, tuple, set)):
        raw_items = []
        for item in value:
            if isinstance(item, str):
                raw_items.extend(item.replace(",", " ").replace(";", " ").split())
    else:
        raw_items = []

    by_dc: dict[int, str] = {}
    order: list[int] = []
    for item in raw_items:
        text = item.strip()
        if ":" not in text:
            continue
        dc_text, ip_text = text.split(":", 1)
        try:
            dc = int(dc_text.strip())
            ip = str(IPv4Address(ip_text.strip()))
        except Exception:
            continue
        if dc not in {1, 2, 3, 4, 5, 203}:
            continue
        if dc not in by_dc:
            order.append(dc)
        by_dc[dc] = ip
    return [f"{dc}:{by_dc[dc]}" for dc in order]


def unique_int_list(value: object) -> list[int]:
    if not isinstance(value, (list, tuple, set)):
        return []
    result: list[int] = []
    seen: set[int] = set()
    for item in value:
        try:
            number = int(item)  # type: ignore[arg-type]
        except Exception:
            continue
        if number in seen:
            continue
        seen.add(number)
        result.append(number)
    return result


def unique_ip_list(value: object) -> list[str]:
    if isinstance(value, str):
        raw_items = value.replace(",", " ").replace(";", " ").split()
    elif isinstance(value, (list, tuple, set)):
        raw_items = []
        for item in value:
            if isinstance(item, str):
                raw_items.extend(item.replace(",", " ").replace(";", " ").split())
            else:
                raw_items.append(str(item))
    else:
        raw_items = []

    result: list[str] = []
    seen: set[str] = set()
    for item in raw_items:
        try:
            normalized = str(ip_address(str(item).strip()))
        except Exception:
            continue
        if normalized in seen:
            continue
        seen.add(normalized)
        result.append(normalized)
    return result


def normalize_custom_dns_servers(value: object) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    result: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    seen_names: set[str] = set()
    for index, item in enumerate(value):
        raw = as_dict(item)
        server_id = as_clean_str(raw.get("id")) or f"custom-{index + 1}"
        name = as_clean_str(raw.get("name")) or "Свой DNS"
        ipv4 = [ip for ip in unique_ip_list(raw.get("ipv4")) if "." in ip]
        ipv6 = [ip for ip in unique_ip_list(raw.get("ipv6")) if ":" in ip]
        if not ipv4 and not ipv6:
            continue
        # Адрес шифрованного DNS (DoH): только https и без пробелов, иначе его нет.
        doh = as_clean_str(raw.get("doh"))
        if not doh.lower().startswith("https://") or any(char.isspace() for char in doh):
            doh = ""
        server_id_key = server_id.lower()
        name_key = name.lower()
        if server_id_key in seen_ids or name_key in seen_names:
            continue
        seen_ids.add(server_id_key)
        seen_names.add(name_key)
        result.append({
            "id": server_id,
            "name": name,
            "ipv4": ipv4,
            "ipv6": ipv6,
            "doh": doh,
        })
    return result


def normalize_lookup_key(value: object) -> str:
    return as_clean_str(value).lower()


def normalize_program(data: object) -> dict[str, Any]:
    raw = as_dict(data)
    defaults = schema.default_program()
    return {
        "dpi_autostart": as_bool(raw.get("dpi_autostart"), defaults["dpi_autostart"]),
        "gui_autostart_enabled": as_bool(raw.get("gui_autostart_enabled"), defaults["gui_autostart_enabled"]),
        "strategy_launch_method": as_str_in(raw.get("strategy_launch_method"), schema.VALID_LAUNCH_METHODS, defaults["strategy_launch_method"]),
        SELECTED_SOURCE_PRESET_FILE_NAME_KEY_WINWS2: as_clean_str(
            raw.get(SELECTED_SOURCE_PRESET_FILE_NAME_KEY_WINWS2),
            defaults[SELECTED_SOURCE_PRESET_FILE_NAME_KEY_WINWS2],
        ),
        "auto_update_enabled": as_bool(raw.get("auto_update_enabled"), defaults["auto_update_enabled"]),
        "discord_auto_restart": as_bool(raw.get("discord_auto_restart"), defaults["discord_auto_restart"]),
        "max_blocked": as_bool(raw.get("max_blocked"), defaults["max_blocked"]),
        "russian_state_media_blocked": as_bool(
            raw.get("russian_state_media_blocked"),
            defaults["russian_state_media_blocked"],
        ),
        "defender_disabled": as_bool(raw.get("defender_disabled"), defaults["defender_disabled"]),
        # Без строки здесь настройка не сохраняется вовсе: раздел
        # пересобирается по этому списку, и ключ, которого в нём нет,
        # молча выбрасывается. Переключатель «весь трафик» именно так и
        # терялся — на экране «Вкл.», а в журнале «режим только браузер».
        "vpn_tun_mode": as_bool(raw.get("vpn_tun_mode"), defaults["vpn_tun_mode"]),
        "last_seen_version": as_clean_str(raw.get("last_seen_version"), defaults["last_seen_version"]),
        "telegram_proxy_with_bypass": as_bool(
            raw.get("telegram_proxy_with_bypass"),
            defaults["telegram_proxy_with_bypass"],
        ),
    }


def normalize_window(data: object) -> dict[str, Any]:
    raw = as_dict(data)
    defaults = schema.default_window()
    return {
        "x": as_nullable_int(raw.get("x")),
        "y": as_nullable_int(raw.get("y")),
        "width": as_nullable_int(raw.get("width")),
        "height": as_nullable_int(raw.get("height")),
        "maximized": as_bool(raw.get("maximized"), defaults["maximized"]),
        "opacity": as_int(raw.get("opacity"), defaults["opacity"], minimum=0, maximum=100),
        "tray_close_mode": as_str_in(
            raw.get("tray_close_mode"),
            schema.VALID_TRAY_CLOSE_MODES,
            defaults["tray_close_mode"],
        ),
    }


def normalize_appearance(data: object) -> dict[str, Any]:
    raw = as_dict(data)
    defaults = schema.default_appearance()
    return {
        "display_mode": as_str_in(raw.get("display_mode"), schema.VALID_DISPLAY_MODES, defaults["display_mode"]),
        "ui_language": as_str_in(raw.get("ui_language"), schema.VALID_UI_LANGUAGES, defaults["ui_language"]),
        "mica_enabled": as_bool(raw.get("mica_enabled"), defaults["mica_enabled"]),
        "accent_color": as_nullable_str(raw.get("accent_color")),
        "follow_windows_accent": as_bool(raw.get("follow_windows_accent"), defaults["follow_windows_accent"]),
        "tinted_background": as_bool(raw.get("tinted_background"), defaults["tinted_background"]),
        "tinted_background_intensity": as_int(
            raw.get("tinted_background_intensity"),
            defaults["tinted_background_intensity"],
            minimum=0,
            maximum=schema.MAX_TINTED_INTENSITY,
        ),
        "background_preset": as_str_in(raw.get("background_preset"), schema.VALID_BACKGROUND_PRESETS, defaults["background_preset"]),
        "animations_enabled": as_bool(raw.get("animations_enabled"), defaults["animations_enabled"]),
        "live_animations_enabled": as_bool(raw.get("live_animations_enabled"), defaults["live_animations_enabled"]),
        "smooth_scroll_enabled": as_bool(raw.get("smooth_scroll_enabled"), defaults["smooth_scroll_enabled"]),
        "editor_smooth_scroll_enabled": as_bool(raw.get("editor_smooth_scroll_enabled"), defaults["editor_smooth_scroll_enabled"]),
        "sidebar_icon_style": as_str_in(
            raw.get("sidebar_icon_style"),
            schema.VALID_SIDEBAR_ICON_STYLES,
            defaults["sidebar_icon_style"],
        ),
    }


def normalize_warnings(data: object) -> dict[str, Any]:
    raw = as_dict(data)
    defaults = schema.default_warnings()
    return {
        "tray_hint_shown": as_bool(raw.get("tray_hint_shown"), defaults["tray_hint_shown"]),
        "disable_telega_warning": as_bool(raw.get("disable_telega_warning"), defaults["disable_telega_warning"]),
        "disable_kaspersky_warning": as_bool(raw.get("disable_kaspersky_warning"), defaults["disable_kaspersky_warning"]),
        "isp_dns_info_shown": as_bool(raw.get("isp_dns_info_shown"), defaults["isp_dns_info_shown"]),
        "tg_proxy_deeplink_done": as_bool(raw.get("tg_proxy_deeplink_done"), defaults["tg_proxy_deeplink_done"]),
        "onboarding_tour_done": as_bool(raw.get("onboarding_tour_done"), defaults["onboarding_tour_done"]),
        "profile_display_order_hint_shown": as_bool(
            raw.get("profile_display_order_hint_shown"),
            defaults["profile_display_order_hint_shown"],
        ),
    }


def normalize_telegram_proxy(data: object) -> dict[str, Any]:
    raw = as_dict(data)
    defaults = schema.default_telegram_proxy()
    mode = as_str_in(raw.get("mode"), schema.VALID_TG_PROXY_MODES, defaults["mode"])
    return {
        "enabled": as_bool(raw.get("enabled"), defaults["enabled"]),
        "host": as_clean_str(raw.get("host"), defaults["host"]) or defaults["host"],
        "port": as_int(raw.get("port"), defaults["port"], minimum=1024, maximum=65535),
        "mode": mode,
        "upstream_enabled": as_bool(raw.get("upstream_enabled"), defaults["upstream_enabled"]),
        "upstream_host": as_clean_str(raw.get("upstream_host"), defaults["upstream_host"]),
        "upstream_port": as_int(
            raw.get("upstream_port"),
            defaults["upstream_port"],
            minimum=1,
            maximum=65535,
        ),
        "upstream_preset_id": as_clean_str(raw.get("upstream_preset_id"), defaults["upstream_preset_id"]),
        "upstream_mode": as_str_in(
            raw.get("upstream_mode"),
            schema.VALID_TG_PROXY_UPSTREAM_MODES,
            defaults["upstream_mode"],
        ),
        "upstream_udp_enabled": as_bool(
            raw.get("upstream_udp_enabled"),
            defaults["upstream_udp_enabled"],
        ),
        "upstream_user": as_clean_str(raw.get("upstream_user"), defaults["upstream_user"]),
        "upstream_pass": as_str(raw.get("upstream_pass"), defaults["upstream_pass"]),
        "cloudflare_enabled": as_bool(raw.get("cloudflare_enabled"), defaults["cloudflare_enabled"]),
        "cloudflare_domains": unique_domain_list(raw.get("cloudflare_domains")),
        "cloudflare_worker_enabled": as_bool(
            raw.get("cloudflare_worker_enabled"),
            defaults["cloudflare_worker_enabled"],
        ),
        "cloudflare_worker_domains": unique_domain_list(raw.get("cloudflare_worker_domains")),
        "mtproxy_secret": normalize_hex_secret(raw.get("mtproxy_secret")),
        "dc_ip": unique_dc_ip_list(raw.get("dc_ip")),
        "pool_size": as_int(raw.get("pool_size"), defaults["pool_size"], minimum=0, maximum=32),
        "buffer_kb": as_int(raw.get("buffer_kb"), defaults["buffer_kb"], minimum=4, maximum=4096),
        "fake_tls_domain": normalize_domain(raw.get("fake_tls_domain")),
        "proxy_protocol": as_bool(raw.get("proxy_protocol"), defaults["proxy_protocol"]),
        "auto_deeplink": as_bool(raw.get("auto_deeplink"), defaults["auto_deeplink"]),
    }


def normalize_dns(data: object) -> dict[str, Any]:
    raw = as_dict(data)
    return {
        "custom_servers": normalize_custom_dns_servers(raw.get("custom_servers")),
    }


def _global_ipv4_list(value: object, limit: int) -> list[str]:
    result: list[str] = []
    for item in value if isinstance(value, list) else []:
        try:
            address = ip_address(str(item).strip())
        except ValueError:
            continue
        if address.version == 4 and address.is_global and address.compressed not in result:
            result.append(address.compressed)
    return result[:limit]




def normalize_hosts(data: object) -> dict[str, Any]:
    raw = as_dict(data)
    selection_raw = as_dict(raw.get("selection"))
    selection: dict[str, str] = {}
    for raw_service_name, raw_profile_name in selection_raw.items():
        service_name = as_clean_str(raw_service_name)
        profile_name = as_clean_str(raw_profile_name)
        if service_name and profile_name:
            selection[service_name] = profile_name
    return {
        "active_domains": unique_str_list(raw.get("active_domains")),
        "selection": selection,
        "engine": _normalize_hosts_engine(raw.get("engine")),
        "smart_addresses": as_bool(raw.get("smart_addresses"), False),
    }


def normalize_ui_state(data: object) -> dict[str, Any]:
    raw = as_dict(data)
    defaults = schema.default_ui_state()
    return {
        "sidebar_expanded": as_bool(raw.get("sidebar_expanded"), defaults["sidebar_expanded"]),
        "advanced_mode": as_bool(raw.get("advanced_mode"), defaults["advanced_mode"]),
        "wizard_completed": as_bool(raw.get("wizard_completed"), defaults["wizard_completed"]),
        "wizard_services": sorted(
            {
                str(item)
                for item in (raw.get("wizard_services") or [])
                if isinstance(item, str) and str(item).strip()
            }
        ),
        "advanced_panel_side": _as_panel_side(
            raw.get("advanced_panel_side"), defaults["advanced_panel_side"]
        ),
        "autotune_enabled": as_bool(raw.get("autotune_enabled"), defaults["autotune_enabled"]),
        "provider_key": as_clean_str(raw.get("provider_key"), defaults["provider_key"]),
        "hosts_defaults_version": as_int(
            raw.get("hosts_defaults_version"),
            # Старый булев флаг означал «применена версия 1».
            1 if as_bool(raw.get("hosts_defaults_applied"), False) else defaults["hosts_defaults_version"],
        ),
    }


_STRATEGY_GROUP_KEY = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
# Группировка списка готовых стратегий (profile.strategy_list). Обычная,
# по способу обхода, не записывается.
_STRATEGY_LIST_GROUPINGS = frozenset({"series", "source"})


def normalize_profile_strategy_state(data: object) -> dict[str, Any]:
    raw = as_dict(data)

    profiles: dict[str, Any] = {}
    raw_profiles = as_dict(raw.get("profiles"))
    for raw_profile_key, raw_profile_row in raw_profiles.items():
        profile_key = as_clean_str(raw_profile_key)
        # uid: — ключ из реестра идентичности профилей, им сейчас помечено почти
        # всё; name:/sig: — ключи старых сохранений. Без uid: здесь каждая запись
        # настроек молча выбрасывала оценки и избранное у таких профилей:
        # profile/strategy_state.py их принимал, а эта нормализация — нет.
        if not (
            profile_key.startswith("uid:")
            or profile_key.startswith("name:")
            or profile_key.startswith("sig:")
        ):
            continue
        profile_row = as_dict(raw_profile_row)
        raw_strategies = as_dict(profile_row.get("strategies"))
        strategies: dict[str, Any] = {}
        for raw_strategy_id, raw_strategy_row in raw_strategies.items():
            strategy_id = as_clean_str(raw_strategy_id)
            if not strategy_id or strategy_id in {"none", "custom"}:
                continue
            strategy_row = as_dict(raw_strategy_row)
            rating = as_clean_str(strategy_row.get("rating")).lower()
            if rating not in {"", "work", "notwork"}:
                rating = ""
            favorite = as_bool(strategy_row.get("favorite"), False)
            if not rating and not favorite:
                continue
            normalized_row: dict[str, Any] = {
                "favorite": favorite,
                "rating": rating,
            }
            updated_at = as_clean_str(strategy_row.get("updated_at"))
            if updated_at:
                normalized_row["updated_at"] = updated_at
            strategies[strategy_id] = normalized_row
        normalized_profile_row: dict[str, Any] = {}
        if strategies:
            normalized_profile_row["strategies"] = strategies
        # Группа стратегий, оставленная открытой у профиля: ключ группы или ""
        # (все группы свёрнуты).
        raw_open_group = profile_row.get("open_group")
        if isinstance(raw_open_group, str):
            open_group = raw_open_group.strip()
            if not open_group or _STRATEGY_GROUP_KEY.match(open_group):
                normalized_profile_row["open_group"] = open_group
        if normalized_profile_row:
            profiles[profile_key] = normalized_profile_row

    normalized: dict[str, Any] = {
        "version": 1,
        "profiles": profiles,
    }
    grouping = as_clean_str(raw.get("grouping")).lower()
    if grouping in _STRATEGY_LIST_GROUPINGS:
        normalized["grouping"] = grouping
    return normalized


def normalize_user_fakes(data: object) -> dict[str, Any]:
    """Свои фейки: строка без обязательных полей или с чужим форматом отбрасывается.

    Правила имени и файла — те же, что проверяет ``fakes.user_fakes`` при
    добавлении, поэтому здесь отсекается только испорченная запись.
    """
    from fakes.user_fakes import normalize_user_fake_row

    raw = as_dict(data)
    fakes: dict[str, Any] = {}
    for raw_name, raw_row in as_dict(raw.get("fakes")).items():
        name = str(raw_name or "").strip()
        row = normalize_user_fake_row(name, raw_row)
        if row is not None:
            fakes[name] = row
    return {
        "version": 1,
        "fakes": fakes,
    }


def _normalize_remote_preset_binding(data: object) -> dict[str, Any] | None:
    raw = as_dict(data)
    url = str(raw.get("url") or "").strip()
    if not url:
        return None
    return {
        "url": url,
        "etag": str(raw.get("etag") or ""),
        "last_modified": str(raw.get("last_modified") or ""),
        "synced_hash": str(raw.get("synced_hash") or ""),
        "checked_at": str(raw.get("checked_at") or ""),
        "updated_at": str(raw.get("updated_at") or ""),
        "error": str(raw.get("error") or ""),
        "auto": bool(raw.get("auto", True)),
        "detached": bool(raw.get("detached", False)),
    }


def normalize_remote_presets(data: object) -> dict[str, Any]:
    raw = as_dict(data)
    result: dict[str, Any] = {}
    for scope in ("winws2", "winws1"):
        scope_bindings: dict[str, Any] = {}
        for file_name, binding in as_dict(raw.get(scope)).items():
            key = str(file_name or "").strip()
            normalized = _normalize_remote_preset_binding(binding)
            if key and normalized is not None:
                scope_bindings[key] = normalized
        result[scope] = scope_bindings
    return result


def normalize_preset_registry(data: object) -> dict[str, Any]:
    raw = as_dict(data)
    result: dict[str, Any] = {}
    for scope in ("winws2", "winws1"):
        entries: dict[str, str] = {}
        for file_name, uid in as_dict(raw.get(scope)).items():
            key = str(file_name or "").strip()
            value = str(uid or "").strip()
            if key and value:
                entries[key] = value
        result[scope] = entries
    return result


def normalize_user_profiles(data: object) -> dict[str, Any]:
    raw = as_dict(data)
    profiles: dict[str, Any] = {}
    for raw_profile_id, raw_profile in as_dict(raw.get("profiles")).items():
        profile_id = normalize_lookup_key(raw_profile_id)
        profile = as_dict(raw_profile)
        name = as_clean_str(profile.get("name"))
        protocol = as_clean_str(profile.get("protocol")).lower()
        ports = as_clean_str(profile.get("ports"))
        hostlist = as_clean_str(profile.get("hostlist"))
        ipset = as_clean_str(profile.get("ipset"))
        if not profile_id or not name or protocol not in {"tcp", "udp", "l7"} or not ports or not hostlist or not ipset:
            continue
        profiles[profile_id] = {
            "name": name,
            "protocol": protocol,
            "ports": ports,
            "hostlist": hostlist,
            "ipset": ipset,
        }
    return {
        "version": 1,
        "profiles": profiles,
    }


def _json_safe(value: object) -> object:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, dict):
        return {as_clean_str(key): _json_safe(item) for key, item in value.items() if as_clean_str(key)}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    return as_str(value)


def normalize_updater(data: object) -> dict[str, Any]:
    raw = as_dict(data)
    defaults = schema.default_updater()

    server_pool_raw = as_dict(raw.get("server_pool"))
    release_manager_raw = as_dict(raw.get("release_manager"))
    whats_new_raw = as_dict(raw.get("whats_new"))
    pending_history = _json_safe(whats_new_raw.get("pending_history"))

    return {
        "release_cache": as_dict(_json_safe(raw.get("release_cache"))),
        "rate_limit": as_dict(_json_safe(raw.get("rate_limit"))),
        "github_cache": {},
        "github_rate_limit_reset": as_nullable_int(raw.get("github_rate_limit_reset")),
        "server_pool": {
            "stats": as_dict(_json_safe(server_pool_raw.get("stats"))),
            "selected_server_id": as_nullable_str(server_pool_raw.get("selected_server_id")),
            "selected_at": as_nullable_int(server_pool_raw.get("selected_at")),
        },
        "release_manager": {
            "vps_block_until": as_int(
                release_manager_raw.get("vps_block_until"),
                defaults["release_manager"]["vps_block_until"],
                minimum=0,
            ),
            "server_stats": as_dict(_json_safe(release_manager_raw.get("server_stats"))),
        },
        "skipped_version": as_clean_str(raw.get("skipped_version")),
        "whats_new": {
            "seen_version": as_clean_str(whats_new_raw.get("seen_version")),
            "pending_version": as_clean_str(whats_new_raw.get("pending_version")),
            "pending_history": [item for item in pending_history if isinstance(item, dict)]
            if isinstance(pending_history, list)
            else [],
        },
    }


def normalize_blockcheck_strategy_history(data: object) -> dict[str, Any]:
    history: dict[str, dict[str, Any]] = {}
    for raw_key, raw_value in as_dict(data).items():
        key = as_clean_str(raw_key).lower()
        if not key:
            continue
        entry = as_dict(raw_value)
        confirmed = [item for item in unique_str_list(entry.get("confirmed")) if item]
        failed: dict[str, float] = {}
        for raw_id, raw_time in as_dict(entry.get("failed")).items():
            strategy_id = as_clean_str(raw_id)
            if not strategy_id:
                continue
            try:
                failed[strategy_id] = max(float(raw_time), 0.0)
            except (TypeError, ValueError):
                continue
        history[key] = {"confirmed": confirmed, "failed": failed}
    return history


def normalize_blockcheck(data: object) -> dict[str, Any]:
    raw = as_dict(data)
    return {
        "user_domains": [
            normalize_lookup_key(item)
            for item in unique_str_list(raw.get("user_domains"))
            if normalize_lookup_key(item)
        ],
        "strategy_history": normalize_blockcheck_strategy_history(raw.get("strategy_history")),
        "check_history": normalize_check_history(raw.get("check_history")),
        **{key: normalize_check_history(raw.get(key))[-schema.TAB_HISTORY_LIMIT:] for key in schema.TAB_HISTORY_KEYS},
    }


def normalize_folders(data: object) -> dict[str, Any]:
    from folders.defaults import build_default_preset_folders, build_default_profile_folders
    from folders.store import normalize_folder_state

    raw = as_dict(data)
    raw_presets = as_dict(raw.get("presets"))
    return {
        "version": 1,
        "presets": {
            "winws2": normalize_folder_state(raw_presets.get("winws2"), build_default_preset_folders("winws2")),
            "winws1": normalize_folder_state(raw_presets.get("winws1"), build_default_preset_folders("winws1")),
        },
        "profiles": normalize_folder_state(raw.get("profiles"), build_default_profile_folders()),
    }


def normalize_profile_identity(data: object) -> dict[str, Any]:
    from profile.identity import normalize_identity_registry

    raw = as_dict(data)
    return {
        "winws2": normalize_identity_registry(raw.get("winws2")),
        "winws1": normalize_identity_registry(raw.get("winws1")),
    }


def normalize_probe_gate(data: object) -> dict[str, Any]:
    last_run: dict[str, float] = {}
    for key, value in as_dict(as_dict(data).get("last_run")).items():
        name = str(key or "").strip()
        try:
            when = float(value)
        except (TypeError, ValueError):
            continue
        if name and when > 0:
            last_run[name] = when
    return {"last_run": last_run}


def normalize_settings(data: object) -> dict[str, Any]:
    raw = as_dict(data)
    return {
        "version": schema.SETTINGS_VERSION,
        "program": normalize_program(raw.get("program")),
        "window": normalize_window(raw.get("window")),
        "appearance": normalize_appearance(raw.get("appearance")),
        "warnings": normalize_warnings(raw.get("warnings")),
        "telegram_proxy": normalize_telegram_proxy(raw.get("telegram_proxy")),
        "dns": normalize_dns(raw.get("dns")),
        "hosts": normalize_hosts(raw.get("hosts")),
        "ui_state": normalize_ui_state(raw.get("ui_state")),
        "profile_strategy_state": normalize_profile_strategy_state(raw.get("profile_strategy_state")),
        "user_profiles": normalize_user_profiles(raw.get("user_profiles")),
        "user_fakes": normalize_user_fakes(raw.get("user_fakes")),
        "remote_presets": normalize_remote_presets(raw.get("remote_presets")),
        "preset_registry": normalize_preset_registry(raw.get("preset_registry")),
        "updater": normalize_updater(raw.get("updater")),
        "blockcheck": normalize_blockcheck(raw.get("blockcheck")),
        "folders": normalize_folders(raw.get("folders")),
        "profile_identity": normalize_profile_identity(raw.get("profile_identity")),
        "probe_gate": normalize_probe_gate(raw.get("probe_gate")),
    }


def _history_text(value: object) -> str:
    return as_clean_str(value)[: schema.CHECK_HISTORY_TEXT_LIMIT]


def normalize_check_history(data: object) -> list[dict[str, Any]]:
    """История проверок сети: только известные поля, ограниченной длины, последние записи."""
    runs: list[dict[str, Any]] = []
    for raw_run in data if isinstance(data, list) else ():
        run = as_dict(raw_run)
        kind = as_clean_str(run.get("kind"))
        time_text = as_clean_str(run.get("time"))
        if not kind or not time_text:
            continue
        states: dict[str, str] = {}
        for raw_name, raw_level in as_dict(run.get("states")).items():
            name = _history_text(raw_name)
            level = as_clean_str(raw_level)
            if name and level in schema.CHECK_HISTORY_LEVELS and len(states) < schema.CHECK_HISTORY_STATES_LIMIT:
                states[name] = level
        problems = [
            text
            for text in (_history_text(item) for item in (run.get("problems") if isinstance(run.get("problems"), list) else ()))
            if text
        ][: schema.CHECK_HISTORY_PROBLEMS_LIMIT]
        runs.append(
            {
                "kind": kind[:40],
                "time": time_text[:40],
                "title": _history_text(run.get("title")),
                "level": as_str_in(run.get("level"), schema.CHECK_HISTORY_LEVELS, "unknown"),
                "headline": _history_text(run.get("headline")),
                "problems": problems,
                "states": states,
                "log_file": as_clean_str(run.get("log_file"))[:520],
                # Условия проверки: работал ли Zapret и с каким пресетом, были ли VPN, как ведёт себя фильтр.
                "zapret": as_str_in(run.get("zapret"), schema.CHECK_HISTORY_ZAPRET, ""),
                "preset": _history_text(run.get("preset")),
                "tools": run.get("tools") is True,
                "habit": as_clean_str(run.get("habit"))[:40],
            }
        )
    return runs[-schema.CHECK_HISTORY_LIMIT :]


def _normalize_hosts_engine(data: object) -> dict[str, Any]:
    """Набор проверенных адресов hosts: только строки и пары «имя, адрес». Смысл проверяет hosts.catalog_overlay."""
    raw = as_dict(data)
    services: dict[str, dict[str, list[list[str]]]] = {}
    for service_id, profiles in as_dict(raw.get("services")).items():
        kept: dict[str, list[list[str]]] = {}
        for profile_id, rows in as_dict(profiles).items():
            pairs = [
                [as_clean_str(row[0]), as_clean_str(row[1])]
                for row in (rows if isinstance(rows, list) else [])
                if isinstance(row, (list, tuple)) and len(row) == 2 and as_clean_str(row[0]) and as_clean_str(row[1])
            ]
            if pairs and as_clean_str(profile_id):
                kept[as_clean_str(profile_id)] = pairs
        if kept and as_clean_str(service_id):
            services[as_clean_str(service_id)] = kept
    pool: dict[str, dict[str, list[str]]] = {}
    for service_id, hosts in as_dict(raw.get("pool")).items():
        found = {
            as_clean_str(host): unique_str_list(addresses)
            for host, addresses in as_dict(hosts).items()
            if as_clean_str(host) and unique_str_list(addresses)
        }
        if found and as_clean_str(service_id):
            pool[as_clean_str(service_id)] = found
    return {
        "catalog": as_clean_str(raw.get("catalog")),
        "checked_at": as_clean_str(raw.get("checked_at")),
        "suspects": unique_str_list(raw.get("suspects")),
        "relay_suspects": [
            [item.strip() for item in row]
            for row in (raw.get("relay_suspects") if isinstance(raw.get("relay_suspects"), list) else ())
            if isinstance(row, (list, tuple)) and len(row) == 3 and all(isinstance(s, str) and s.strip() for s in row)
        ],
        "services": services,
        "pool": pool,
    }
