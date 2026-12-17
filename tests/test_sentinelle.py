"""Tests de base de Sentinelle."""

from unittest.mock import patch

from homeassistant.components import persistent_notification as pn
from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.setup import async_setup_component

from custom_components.sentinelle.const import DOMAIN, EVENT_ATTEMPT
from custom_components.sentinelle.sources import find_ip

GEO = {
    "success": True, "country": "États-Unis", "country_code": "US", "city": "Mountain View",
    "latitude": 37.4, "longitude": -122.1, "connection": {"isp": "Google"}, "flag": {"emoji": "🇺🇸"},
}


def test_find_ip():
    assert find_ip("Login attempt from host (8.8.8.8). See") == "8.8.8.8"
    assert find_ip("Invalid TOTP code! Server time: 2026-12-08 10:00:00 IP: 9.9.9.9.") == "9.9.9.9"
    assert find_ip("IP address: 2001:db8::1") == "2001:db8::1"
    assert find_ip("Adresse IP : 1.1.1.1:51234") == "1.1.1.1"


async def _setup(hass: HomeAssistant, tmp_path):
    hass.config.components.add("frontend")
    await async_setup_component(hass, "persistent_notification", {})
    await async_setup_component(hass, "http", {})
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"local_networks": ["192.168.0.0/24"], "vpn_networks": ["192.168.27.0/24"],
         "history_size": 50, "notify_throttle_minutes": 60, "watch_homeassistant": True},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    return result["result"]


async def test_flow_and_ha_source(hass: HomeAssistant, tmp_path, aioclient_mock):
    aioclient_mock.get("https://ipwho.is/8.8.8.8?lang=fr", json=GEO)
    with patch("custom_components.sentinelle.add_extra_js_url"):
        entry = await _setup(hass, tmp_path)
    events = []
    hass.bus.async_listen(EVENT_ATTEMPT, lambda e: events.append(e.data))

    pn.async_create(hass, "Login attempt or request with invalid authentication from h (8.8.8.8). See the log for details.", "x", "http-login")
    pn.async_create(hass, "Login attempt or request with invalid authentication from 192.168.27.4 (192.168.27.4).", "x", "http-login")
    await hass.async_block_till_done()

    assert sorted(e["origin"] for e in events) == ["external", "vpn"]
    assert [e for e in events if e["origin"] == "external"][0]["country_code"] == "US"
    manager = entry.runtime_data.manager
    assert manager.stats()["external_24h"] == 1
    assert manager.stats()["local_7d"] == 1
    states = [s.entity_id for s in hass.states.async_all() if "sentinelle" in s.entity_id]
    assert len(states) == 8, states

    # Bannissement
    pn.async_create(hass, "Too many login attempts from 8.8.8.8", "Banning IP address", "ip-ban")
    await hass.async_block_till_done()
    assert events[-1]["reason"] == "banned"

    await hass.services.async_call(DOMAIN, "reset_history", {}, blocking=True)
    assert manager.attempts == []
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_options_logfile_vaultwarden(hass: HomeAssistant, tmp_path, aioclient_mock):
    aioclient_mock.get("https://ipwho.is/9.9.9.9?lang=fr", json=GEO)
    log = tmp_path / "vw.log"
    log.write_text("[2026-12-08 10:00:00.000][start][INFO] hello\n")
    with patch("custom_components.sentinelle.add_extra_js_url"):
        entry = await _setup(hass, tmp_path)

        result = await hass.config_entries.options.async_init(entry.entry_id)
        assert result["type"] is FlowResultType.MENU
        result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "add_vaultwarden"})
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"name": "Bitwarden", "path": str(tmp_path / "nope.log"), "scan_interval": 60})
        assert result["errors"] == {"path": "file_not_found"}
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"name": "Bitwarden", "path": str(log), "scan_interval": 60})
        assert result["type"] is FlowResultType.CREATE_ENTRY
        await hass.async_block_till_done()

    assert len(entry.options["sources"]) == 2
    entry = hass.config_entries.async_get_entry(entry.entry_id)
    manager = entry.runtime_data.manager
    source = [s for s in entry.runtime_data.sources if s.conf["type"] == "vaultwarden"][0]
    await hass.async_block_till_done()
    if "offset" not in source.state:
        await source._poll()
    with log.open("a") as fh:
        fh.write("[2026-12-08 10:01:00.000][vaultwarden::api::identity][ERROR] Username or password is incorrect. Try again. IP: 9.9.9.9. Username: x.\n")
        fh.write("[2026-12-08 10:02:00.000][vaultwarden::api::identity][ERROR] Invalid TOTP code! Server time: 2026-12-08 10:02:00 UTC IP: 9.9.9.9\n")
        fh.write("[2026-12-08 10:03:00.000][vaultwarden::api::admin][ERROR] Invalid admin token. IP: 192.168.0.12\n")
    await source._poll()
    await hass.async_block_till_done()
    reasons = [(a["ip"], a["reason"], a["origin"]) for a in manager.attempts]
    assert reasons == [
        ("192.168.0.12", "admin", "local"),
        ("9.9.9.9", "2fa", "external"),
        ("9.9.9.9", "failed", "external"),
    ]


async def test_jellyfin_source(hass: HomeAssistant, tmp_path, aioclient_mock):
    base = "http://jf:8096/System/Logs"
    head = b"[2026-12-16 10:00:00.000 +01:00] [INF] [1] Main: Jellyfin started\n"
    aioclient_mock.get(base, json=[
        {"Name": "log_20261215.log", "Size": 10, "DateModified": "2026-12-15T23:59:00Z"},
        {"Name": "log_20261216.log", "Size": len(head), "DateModified": "2026-12-16T10:00:00Z"},
    ])
    aioclient_mock.get(base + "/Log", params={"name": "log_20261216.log"}, content=head)
    with patch("custom_components.sentinelle.add_extra_js_url"):
        entry = await _setup(hass, tmp_path)
        result = await hass.config_entries.options.async_init(entry.entry_id)
        result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "add_jellyfin"})
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"name": "Jellyfin", "url": "http://jf:8096", "api_key": "k", "verify_ssl": True, "scan_interval": 60})
        assert result["type"] is FlowResultType.CREATE_ENTRY
        await hass.async_block_till_done()
    entry = hass.config_entries.async_get_entry(entry.entry_id)
    source = [s for s in entry.runtime_data.sources if s.conf["type"] == "jellyfin"][0]
    await source._poll()
    assert source.state == {"log_name": "log_20261216.log", "offset": len(head)}

    body = head + (
        b"[2026-12-16 10:05:00.000 +01:00] [INF] [42] Jellyfin.Server.Implementations.Users.UserManager: "
        b"Authentication request for eric has been denied (IP: \"1.1.1.1\").\n"
        b"[2026-12-16 10:05:01.000 +01:00] [INF] [42] Other: nothing\n"
        b"[2026-12-16 10:05:02.000 +01:00] [INF] [42] partial line without newline"
    )
    aioclient_mock.clear_requests()
    aioclient_mock.get(base, json=[{"Name": "log_20261216.log", "Size": len(body), "DateModified": "2026-12-16T10:05:02Z"}])
    aioclient_mock.get(base + "/Log", params={"name": "log_20261216.log"}, content=body)
    aioclient_mock.get("https://ipwho.is/1.1.1.1?lang=fr", json=GEO)
    await source._poll()
    manager = entry.runtime_data.manager
    assert [(a["ip"], a["service"], a["reason"]) for a in manager.attempts] == [("1.1.1.1", "Jellyfin", "failed")]
    assert source.state["offset"] == body.rfind(b"\n") + 1
    await source._poll()
    assert len(manager.attempts) == 1


def test_parse_dsm():
    from custom_components.sentinelle.sources import parse_dsm_message

    assert parse_dsm_message(
        "<38>Jun  9 10:30:15 NAS Connection: User [admin] from [8.8.4.4] failed to log in via [DSM] due to authorization failure."
    ) == ("8.8.4.4", "DSM", "failed")
    assert parse_dsm_message("Security: Host [8.8.4.4] was blocked via [SSH].") == ("8.8.4.4", "SSH", "banned")
    assert parse_dsm_message(
        "User [dfdgs] from [8.8.4.4] failed to sign in to [DSM] via [password] due to authorization failure."
    ) == ("8.8.4.4", "DSM", "failed")
    assert parse_dsm_message("System: User [admin] logged in from [1.2.3.4] via [DSM].") is None


async def test_syslog_source(hass: HomeAssistant, tmp_path, aioclient_mock, socket_enabled):
    import asyncio
    import socket

    aioclient_mock.get("https://ipwho.is/8.8.4.4?lang=fr", json=GEO)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    with patch("custom_components.sentinelle.add_extra_js_url"):
        entry = await _setup(hass, tmp_path)
        result = await hass.config_entries.options.async_init(entry.entry_id)
        result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "add_syslog"})
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"name": "DSM", "port": port, "allowed_senders": ["127.0.0.1"]})
        assert result["type"] is FlowResultType.CREATE_ENTRY
        await hass.async_block_till_done()
    entry = hass.config_entries.async_get_entry(entry.entry_id)
    manager = entry.runtime_data.manager
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.sendto(b"<38>Dec 17 10:00:00 NAS Connection: User [admin] from [8.8.4.4] failed to log in via [DSM] due to authorization failure.", ("127.0.0.1", port))
        s.sendto(b"<38>Dec 17 10:00:05 NAS Security: Host [8.8.4.4] was blocked via [SSH].", ("127.0.0.1", port))
    for _ in range(50):
        await asyncio.sleep(0.02)
        await hass.async_block_till_done()
        if len(manager.attempts) == 2:
            break
    assert sorted((a["service"], a["reason"]) for a in manager.attempts) == [("DSM", "failed"), ("DSM · SSH", "banned")]
    assert "8.8.4.4" in manager.banned
    assert "8.8.4.4" not in manager.ha_bans
    assert await hass.config_entries.async_unload(entry.entry_id)
