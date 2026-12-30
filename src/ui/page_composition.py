from __future__ import annotations

from app.page_names import PageName
from ui.page_deps.common import PageDepsSpec
from ui.page_deps.presets import (
    build_control_page_kwargs,
    build_preset_raw_editor_page_kwargs,
    build_preset_setup_page_kwargs,
    build_profile_order_page_kwargs,
    build_profile_setup_page_kwargs,
    build_user_presets_page_kwargs,
)
from ui.page_deps.system import (
    build_antigravity_page_kwargs,
    build_about_page_kwargs,
    build_blockcheck_page_kwargs,
    build_custom_dns_server_page_kwargs,
    build_configs_page_kwargs,
    build_hosts_file_page_kwargs,
    build_hosts_page_kwargs,
    build_logs_page_kwargs,
    build_network_page_kwargs,
    build_servers_page_kwargs,
    build_support_page_kwargs,
    build_telegram_proxy_page_kwargs,
    build_telegram_proxy_advanced_page_kwargs,
    build_vpn_page_kwargs,
    build_winws_log_analyzer_page_kwargs,
)
from ui.page_deps.types import DnsPageDeps, HostsPageDeps


PAGE_DEPS_BUILDERS: dict[PageName, PageDepsSpec] = {
    PageName.ZAPRET2_MODE_CONTROL: PageDepsSpec(
        build_control_page_kwargs,
        features=("presets", "profile", "runtime", "program_settings", "external_actions"),
        actions=(
            "set_status",
            "request_exit",
            "open_folder",
            "show_page",
            # Кнопка «Показать» обучающего тура. Без этого действия сборщик
            # главной падал на обязательном аргументе, и окно оставалось
            # чёрным: слияние с zapret потеряло строку, тесты не заметили.
            "start_onboarding_tour",
        ),
        include_ui_state_store=True,
    ),
    PageName.ZAPRET2_PRESET_SETUP: PageDepsSpec(
        build_preset_setup_page_kwargs,
        features=("profile", "external_actions", "hosts"),
        actions=("open_profile_setup", "show_page"),
        include_ui_state_store=True,
    ),
    PageName.ZAPRET2_PROFILE_SETUP: PageDepsSpec(
        build_profile_setup_page_kwargs,
        features=("profile", "hosts"),
        actions=("show_page", "on_profile_setup_changed"),
        include_ui_state_store=True,
    ),
    PageName.ZAPRET2_PROFILE_ORDER: PageDepsSpec(
        build_profile_order_page_kwargs,
        features=("profile",),
        actions=("show_page",),
        include_ui_state_store=True,
    ),
    PageName.ZAPRET2_USER_PRESETS: PageDepsSpec(
        build_user_presets_page_kwargs,
        features=("presets", "external_actions"),
        actions=("open_preset_raw_editor", "notify", "create_preset_scan_worker"),
        include_ui_state_store=True,
    ),
    PageName.ZAPRET2_PRESET_RAW_EDITOR: PageDepsSpec(
        build_preset_raw_editor_page_kwargs,
        features=("presets", "runtime"),
        actions=("show_page",),
        include_ui_state_store=True,
    ),
    PageName.NETWORK: PageDepsSpec(build_network_page_kwargs, features=("dns",), actions=("open_custom_dns_server",)),
    PageName.NETWORK_CUSTOM_DNS: PageDepsSpec(
        build_custom_dns_server_page_kwargs,
        features=("dns",),
        actions=("show_page",),
    ),
    PageName.HOSTS: PageDepsSpec(build_hosts_page_kwargs, features=("hosts",), actions=("show_page",)),
    PageName.HOSTS_FILE: PageDepsSpec(build_hosts_file_page_kwargs, features=("hosts",), actions=("show_page",)),
    PageName.SUPPORT: PageDepsSpec(build_support_page_kwargs, features=("external_actions",)),
    PageName.ABOUT: PageDepsSpec(
        build_about_page_kwargs,
        features=("external_actions", "updater"),
        actions=("show_page",),
        include_ui_state_store=True,
    ),
    PageName.SERVERS: PageDepsSpec(
        build_servers_page_kwargs,
        features=("runtime", "updater", "external_actions"),
        actions=("show_page", "request_exit"),
    ),
    PageName.BLOCKCHECK: PageDepsSpec(
        build_blockcheck_page_kwargs,
        features=("blockcheck", "dns", "runtime", "presets"),
        actions=("show_page", "notify", "open_profile_setup", "open_native_site"),
    ),
    PageName.WINWS_LOG_ANALYZER: PageDepsSpec(build_winws_log_analyzer_page_kwargs),
    PageName.LOGS: PageDepsSpec(
        build_logs_page_kwargs,
        features=("logs",),
    ),
    PageName.TELEGRAM_PROXY: PageDepsSpec(
        build_telegram_proxy_page_kwargs,
        features=("runtime", "telegram_proxy"),
        actions=("show_page",),
    ),
    PageName.TELEGRAM_PROXY_ADVANCED: PageDepsSpec(
        build_telegram_proxy_advanced_page_kwargs,
        features=("telegram_proxy",),
        actions=("show_page",),
    ),
    # VPN находит ресурсы сама; запись профилей ИИ из Antigravity проходит
    # через тот же фасад hosts, что и редактор.
    PageName.VPN: PageDepsSpec(build_vpn_page_kwargs),
    PageName.ANTIGRAVITY: PageDepsSpec(build_antigravity_page_kwargs, features=("hosts",), actions=("open_hosts_service",)),
    PageName.CONFIGS: PageDepsSpec(build_configs_page_kwargs),
}


def validate_page_deps_builder_coverage(page_names) -> None:
    missing = tuple(page_name for page_name in page_names if page_name not in PAGE_DEPS_BUILDERS)
    if missing:
        names = ", ".join(page_name.name for page_name in missing)
        raise RuntimeError(f"Missing page deps builders: {names}")


def build_page_deps(context, page_name: PageName) -> dict:
    """Возвращает зависимости страницы по явной карте."""
    spec = PAGE_DEPS_BUILDERS.get(page_name)
    if spec is None:
        raise RuntimeError(f"Missing page deps builder for {page_name.name}")
    return spec.build(context, page_name)


__all__ = [
    "DnsPageDeps",
    "HostsPageDeps",
    "PAGE_DEPS_BUILDERS",
    "build_page_deps",
    "validate_page_deps_builder_coverage",
]
