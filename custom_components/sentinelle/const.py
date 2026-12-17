"""Constantes de l'intégration Sentinelle."""

from __future__ import annotations

from typing import Final

DOMAIN: Final = "sentinelle"
VERSION: Final = "0.3.1"

PLATFORMS: Final = ["sensor", "switch", "button"]

STORAGE_KEY: Final = DOMAIN
STORAGE_VERSION: Final = 1

# Options générales
CONF_LOCAL_NETWORKS: Final = "local_networks"
CONF_VPN_NETWORKS: Final = "vpn_networks"
CONF_IGNORED_IPS: Final = "ignored_ips"
CONF_HISTORY_SIZE: Final = "history_size"
CONF_NOTIFY_ENTITIES: Final = "notify_entities"
CONF_NOTIFY_SERVICE: Final = "notify_service"
CONF_NOTIFY_THROTTLE: Final = "notify_throttle_minutes"
CONF_SOURCES: Final = "sources"

DEFAULT_LOCAL_NETWORKS: Final = [
    "10.0.0.0/8",
    "172.16.0.0/12",
    "192.168.0.0/16",
    "127.0.0.0/8",
    "fc00::/7",
    "fe80::/10",
    "::1/128",
]
DEFAULT_HISTORY_SIZE: Final = 200
DEFAULT_NOTIFY_THROTTLE: Final = 60

# Sources
CONF_SOURCE_ID: Final = "id"
CONF_SOURCE_TYPE: Final = "type"
CONF_SOURCE_NAME: Final = "name"
CONF_URL: Final = "url"
CONF_API_KEY: Final = "api_key"
CONF_VERIFY_SSL: Final = "verify_ssl"
CONF_PATH: Final = "path"
CONF_REGEX: Final = "regex"
CONF_SCAN_INTERVAL: Final = "scan_interval"
CONF_PORT: Final = "port"
CONF_ALLOWED_SENDERS: Final = "allowed_senders"
DEFAULT_SYSLOG_PORT: Final = 5514

SOURCE_HOMEASSISTANT: Final = "homeassistant"
SOURCE_JELLYFIN: Final = "jellyfin"
SOURCE_VAULTWARDEN: Final = "vaultwarden"
SOURCE_LOGFILE: Final = "logfile"
SOURCE_SYSLOG: Final = "syslog"
SOURCE_TYPES: Final = [
    SOURCE_HOMEASSISTANT,
    SOURCE_JELLYFIN,
    SOURCE_VAULTWARDEN,
    SOURCE_LOGFILE,
    SOURCE_SYSLOG,
]
DEFAULT_SCAN_INTERVAL: Final = 60

# Classement des adresses
ORIGIN_EXTERNAL: Final = "external"
ORIGIN_LOCAL: Final = "local"
ORIGIN_VPN: Final = "vpn"

# Motifs
REASON_FAILED: Final = "failed"
REASON_BANNED: Final = "banned"
REASON_2FA: Final = "2fa"
REASON_ADMIN: Final = "admin"

# Événements, signaux, services
EVENT_ATTEMPT: Final = f"{DOMAIN}_tentative"
SIGNAL_UPDATED: Final = f"{DOMAIN}_updated"
SERVICE_RESET_HISTORY: Final = "reset_history"
SERVICE_RECORD_ATTEMPT: Final = "record_attempt"

GEOLOC_URL: Final = "https://ipwho.is/{ip}?lang=fr"
GEOLOC_CACHE_DAYS: Final = 30

FRONTEND_URL: Final = f"/{DOMAIN}_static"
CARD_FILENAME: Final = "sentinelle-card.js"
