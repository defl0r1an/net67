// Таблица опций поставляемого winws2, коммит d839b9af7ccf0f2c25453ac8d266bcbad3a11030.
// https://raw.githubusercontent.com/zapret-discordyoutube/zapret2-fork/d839b9af7ccf0f2c25453ac8d266bcbad3a11030/nfq2/nfqws.c
static const struct option long_options[] = {
	[IDX_DEBUG] = {"debug", optional_argument, 0, 0},
	[IDX_DRY_RUN] = {"dry-run", no_argument, 0, 0},
	[IDX_INTERCEPT] = {"intercept", optional_argument, 0, 0},
	[IDX_INTERPRETER] = {"interpreter", no_argument, 0, 0},
	[IDX_LUA_MODS] = {"lua-mods", required_argument, 0, 0},
	[IDX_FUZZ] = {"fuzz", required_argument, 0, 0},
	[IDX_VERSION] = {"version", no_argument, 0, 0},
	[IDX_COMMENT] = {"comment", optional_argument, 0, 0},
#ifdef __linux__
	[IDX_QNUM] = {"qnum", required_argument, 0, 0},
	[IDX_BIND_FIX4] = {"bind-fix4", no_argument, 0, 0},
	[IDX_BIND_FIX6] = {"bind-fix6", no_argument, 0, 0},
#elif defined(BSD)
	[IDX_PORT] = {"port", required_argument, 0, 0},
#endif
	[IDX_DAEMON] = {"daemon", no_argument, 0, 0},
	[IDX_CHDIR] = {"chdir", optional_argument, 0, 0},
	[IDX_PIDFILE] = {"pidfile", required_argument, 0, 0},
	[IDX_READY_FD] = {"ready-fd", required_argument, 0, 0},
#ifndef __CYGWIN__
	[IDX_USER] = {"user", required_argument, 0, 0},
	[IDX_UID] = {"uid", required_argument, 0, 0},
#endif
	[IDX_CTRACK_TIMEOUTS] = {"ctrack-timeouts", required_argument, 0, 0},
	[IDX_CTRACK_DISABLE] = {"ctrack-disable", optional_argument, 0, 0},
	[IDX_PAYLOAD_DISABLE] = {"payload-disable", optional_argument, 0, 0},
	[IDX_SERVER] = {"server", optional_argument, 0, 0},
	[IDX_IPCACHE_LIFETIME] = {"ipcache-lifetime", required_argument, 0, 0},
	[IDX_IPCACHE_HOSTNAME] = {"ipcache-hostname", optional_argument, 0, 0},
	[IDX_REASM_DISABLE] = {"reasm-disable", optional_argument, 0, 0},
#ifdef __linux__
	[IDX_FWMARK] = {"fwmark", required_argument, 0, 0},
#elif defined(SO_USER_COOKIE)
	[IDX_SOCKARG] = {"sockarg", required_argument, 0, 0},
#endif
	[IDX_WRITABLE] = {"writable", optional_argument, 0, 0},
	[IDX_BLOB] = {"blob", required_argument, 0, 0},
	[IDX_LUA_INIT] = {"lua-init", required_argument, 0, 0},
	[IDX_LUA_GC] = {"lua-gc", required_argument, 0, 0},
	[IDX_HOSTLIST] = {"hostlist", required_argument, 0, 0},
	[IDX_HOSTLIST_DOMAINS] = {"hostlist-domains", required_argument, 0, 0},
	[IDX_HOSTLIST_EXCLUDE] = {"hostlist-exclude", required_argument, 0, 0},
	[IDX_HOSTLIST_EXCLUDE_DOMAINS] = {"hostlist-exclude-domains", required_argument, 0, 0},
	[IDX_HOSTLIST_AUTO] = {"hostlist-auto", required_argument, 0, 0},
	[IDX_HOSTLIST_AUTO_FAIL_THRESHOLD] = {"hostlist-auto-fail-threshold", required_argument, 0, 0},
	[IDX_HOSTLIST_AUTO_FAIL_TIME] = {"hostlist-auto-fail-time", required_argument, 0, 0},
	[IDX_HOSTLIST_AUTO_RETRANS_THRESHOLD] = {"hostlist-auto-retrans-threshold", required_argument, 0, 0},
	[IDX_HOSTLIST_AUTO_RETRANS_MAXSEQ] = {"hostlist-auto-retrans-maxseq", required_argument, 0, 0},
	[IDX_HOSTLIST_AUTO_RETRANS_RESET] = {"hostlist-auto-retrans-reset", optional_argument, 0, 0},
	[IDX_HOSTLIST_AUTO_INCOMING_MAXSEQ] = {"hostlist-auto-incoming-maxseq", required_argument, 0, 0},
	[IDX_HOSTLIST_AUTO_UDP_IN] = {"hostlist-auto-udp-in", required_argument, 0, 0},
	[IDX_HOSTLIST_AUTO_UDP_OUT] = {"hostlist-auto-udp-out", required_argument, 0, 0},
	[IDX_HOSTLIST_AUTO_DEBUG] = {"hostlist-auto-debug", required_argument, 0, 0},
	[IDX_NEW] = {"new", optional_argument, 0, 0},
	[IDX_SKIP] = {"skip", no_argument, 0, 0},
	[IDX_NAME] = {"name", required_argument, 0, 0},
	[IDX_TEMPLATE] = {"template", optional_argument, 0, 0},
	[IDX_IMPORT] = {"import", required_argument, 0, 0},
	[IDX_COOKIE] = {"cookie", required_argument, 0, 0},
	[IDX_FILTER_L3] = {"filter-l3", required_argument, 0, 0},
	[IDX_FILTER_TCP] = {"filter-tcp", required_argument, 0, 0},
	[IDX_FILTER_UDP] = {"filter-udp", required_argument, 0, 0},
	[IDX_FILTER_ICMP] = {"filter-icmp", required_argument, 0, 0},
	[IDX_FILTER_IPP] = {"filter-ipp", required_argument, 0, 0},
	[IDX_FILTER_L7] = {"filter-l7", required_argument, 0, 0},
#if HAS_FILTER_SSID == 1
	[IDX_FILTER_SSID] = {"filter-ssid", required_argument, 0, 0},
	[IDX_FILTER_SSID_NEG] = {"filter-ssid-neg", optional_argument, 0, 0},
#endif
#if HAS_APPLIST == 1
	[IDX_FILTER_APPLIST] = {"filter-applist", required_argument, 0, 0},
	[IDX_FILTER_APPLIST_NEG] = {"filter-applist-neg", optional_argument, 0, 0},
	[IDX_FILTER_APP_STATUS] = {"filter-app-status", required_argument, 0, 0},
#endif
#ifdef __linux__
	[IDX_FILTER_MARK] = {"filter-mark", required_argument, 0, 0},
#endif
	[IDX_IPSET] = {"ipset", required_argument, 0, 0},
	[IDX_IPSET_IP] = {"ipset-ip", required_argument, 0, 0},
	[IDX_IPSET_EXCLUDE] = {"ipset-exclude", required_argument, 0, 0},
	[IDX_IPSET_EXCLUDE_IP] = {"ipset-exclude-ip", required_argument, 0, 0},

	[IDX_PAYLOAD] = {"payload", required_argument, 0, 0},
	[IDX_IN_RANGE] = {"in-range", required_argument, 0, 0},
	[IDX_OUT_RANGE] = {"out-range", required_argument, 0, 0},
	[IDX_LUA_DESYNC] = {"lua-desync", required_argument, 0, 0},

#ifdef __CYGWIN__
	[IDX_WF_IFACE] = {"wf-iface", required_argument, 0, 0},
	[IDX_WF_L3] = {"wf-l3", required_argument, 0, 0},
	[IDX_WF_TCP_IN] = {"wf-tcp-in", required_argument, 0, 0},
	[IDX_WF_TCP_OUT] = {"wf-tcp-out", required_argument, 0, 0},
	[IDX_WF_UDP_IN] = {"wf-udp-in", required_argument, 0, 0},
	[IDX_WF_UDP_OUT] = {"wf-udp-out", required_argument, 0, 0},
	[IDX_WF_TCP_EMPTY] = {"wf-tcp-empty", optional_argument, 0, 0},
	[IDX_WF_ICMP_IN] = {"wf-icmp-in", required_argument, 0, 0},
	[IDX_WF_ICMP_OUT] = {"wf-icmp-out", required_argument, 0, 0},
	[IDX_WF_IPP_IN] = {"wf-ipp-in", required_argument, 0, 0},
	[IDX_WF_IPP_OUT] = {"wf-ipp-out", required_argument, 0, 0},
	[IDX_WF_RAW] = {"wf-raw", required_argument, 0, 0},
	[IDX_WF_RAW_PART] = {"wf-raw-part", required_argument, 0, 0},
	[IDX_WF_RAW_FILTER] = {"wf-raw-filter", required_argument, 0, 0},
	[IDX_WF_FILTER_LAN] = {"wf-filter-lan", required_argument, 0, 0},
	[IDX_WF_FILTER_LOOPBACK] = {"wf-filter-loopback", required_argument, 0, 0},
	[IDX_WF_PRIORITY] = {"wf-priority", required_argument, 0, 0},
	[IDX_WF_SAVE] = {"wf-save", required_argument, 0, 0},
	[IDX_WF_DUP_CHECK] = {"wf-dup-check", optional_argument, 0, 0},
	[IDX_SSID_FILTER] = {"ssid-filter", required_argument, 0, 0},
	[IDX_SSID_FILTER_NEG] = {"ssid-filter-neg", optional_argument, 0, 0},
	[IDX_NLM_FILTER] = {"nlm-filter", required_argument, 0, 0},
	[IDX_NLM_FILTER_NEG] = {"nlm-filter-neg", optional_argument, 0, 0},
	[IDX_NLM_LIST] = {"nlm-list", optional_argument, 0, 0},
#endif

#if HAS_APPLIST == 1
	[IDX_APPLIST] = {"applist", required_argument, 0, 0},
#endif

	[IDX_LAST] = {NULL, 0, NULL, 0},
};
