#!/usr/bin/env python3
# Copyright (C) 2023 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.


import enum
import json
import os
import shlex
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple

import pydantic

from omdlib.config_api import Config, Error, Hook, null_action, PortHook
from omdlib.console import show_success
from omdlib.utils import is_containerized
from omdlib.version_info import VersionInfo

__all__ = [
    "ApacheHookState",
    "ApacheHookStatus",
    "ApacheSettings",
    "apache_hook_is_outdated",
    "apache_hook_status",
    "apache_settings",
    "register_with_system_apache",
    "unregister_from_system_apache",
    "delete_apache_hook",
    "write_apache_listen_conf",
]


_CONF_HEADER = (
    "# This file is managed by 'omd config set APACHE_TCP_PORT'"
    " and 'omd config set APACHE_TCP_ADDR'.\n"
    "# Better do not edit manually\n"
)

_HOOK_HEADER = (
    "# This file is managed by 'omd' and will automatically be overwritten. "
    "Better do not edit manually\n"
)

# Increase it with every change to the hook that needs root to run 'omd update-apache-config', so
# 'omd update' asks before updating. 2.5 numbers its hook the same way: a 2.5 hook of version 7
# proxies the same.
_HOOK_VERSION_LINE = "# version: 7\n"

# Records the settings the hook was written with, so 'omd_site_user check-apache-config' can tell
# when the site's settings changed without root rewriting it
_HOOK_SETTINGS_PREFIX = "# settings: "


class ApacheSettings(NamedTuple):
    mode: str
    tcp_addr: str
    tcp_port: str
    forwarded_headers: str

    @property
    def proxies_site(self) -> bool:
        return self.mode != "none"


def apache_settings(config: Config) -> ApacheSettings:
    return ApacheSettings(
        mode=config["APACHE_MODE"],
        tcp_addr=config["APACHE_TCP_ADDR"],
        tcp_port=config["APACHE_TCP_PORT"],
        forwarded_headers=config["APACHE_FORWARDED_HEADERS"],
    )


def write_apache_listen_conf(_site_name: str, site_home: Path, config: Config) -> None:
    port = config.get("APACHE_TCP_PORT", "0")
    addr = config.get("APACHE_TCP_ADDR", "127.0.0.1")
    conf_path = os.path.join(site_home, "etc", "apache", "listen-port.conf")

    if addr.startswith("["):
        content = f"{_CONF_HEADER}Listen {addr}:{port}\n"
    else:
        content = f"{_CONF_HEADER}ServerName {addr}:{port}\nListen {addr}:{port}\n"

    with open(conf_path, "w") as f:
        f.write(content)


def apache_TCP_addr_has_error(value: str) -> None | Error:
    url = f"http://{value}:80"
    try:
        pydantic.TypeAdapter(pydantic.HttpUrl).validate_python(url)
        return None
    except pydantic.ValidationError as e:
        message = f"""OMD uses APACHE_TCP_ADDR and APACHE_TCP_PORT to construct an Apache
Listen directive. For example, setting APACHE_TCP_PORT to 80 results in: {url}.
This is invalid because of: """
        message += ", ".join([error["ctx"]["error"] for error in e.errors()])
        return Error(message)


def apache_network_port_has_error(value: str) -> None | Error:
    try:
        port = int(value)
    except ValueError:
        return Error("Invalid port number")

    if port < 1 or port > 99999:
        return Error("Invalid port number")

    return None


APACHE_TCP_PORT = PortHook(
    name="APACHE_TCP_PORT",
    display_name="Apache port",
    default_port=5000,
    activation=write_apache_listen_conf,
    choices=lambda _edition: apache_network_port_has_error,
    depends=lambda c: c.get("APACHE_MODE") == "own",
)


def register_with_system_apache(
    version_info: VersionInfo,
    apache_config: Path,
    site_name: str,
    settings: ApacheSettings,
    apache_reload: bool,
    verbose: bool,
) -> None:
    """Apply the site specific configuration to the system global apache

    Basically update the apache configuration to register the mod_proxy configuration
    and the reload or restart the system apache. With APACHE_MODE 'none' the hook has no
    mod_proxy configuration, but the site stays registered (see omdlib.sites.is_disabled).

    Root permissions are needed to make this work.
    """
    if settings.proxies_site:
        if (err := apache_TCP_addr_has_error(settings.tcp_addr)) is not None:
            sys.exit(f"Invalid value for '{settings.tcp_addr}' for 'APACHE_TCP_ADDR'. {err}\n")
        if (err := apache_network_port_has_error(settings.tcp_port)) is not None:
            sys.exit(f"Invalid value for '{settings.tcp_port}' for 'APACHE_TCP_PORT'. {err}\n")

    create_apache_hook(apache_config, site_name, settings)
    apply_apache_config(version_info, apache_reload, verbose)


def unregister_from_system_apache(
    version_info: VersionInfo, apache_config: Path, apache_reload: bool, verbose: bool
) -> None:
    delete_apache_hook(apache_config)
    apply_apache_config(version_info, apache_reload, verbose)


def apply_apache_config(version_info: VersionInfo, apache_reload: bool, verbose: bool) -> None:
    if apache_reload:
        reload_apache(version_info)
    else:
        restart_apache(version_info, verbose)


def _site_not_started_html(site_name: str) -> str:
    """Self-contained HTML for the 503 error page when a site's Apache is not running.

    Everything is inlined (CSS, SVG logo) because the site has no running assets to serve.
    Must avoid double-quote characters — Apache's ErrorDocument wraps this in double quotes.
    """
    if os.path.exists("/etc/cma/cma.conf"):
        instructions = "<p>Start it via the Webconf.</p>"
    elif is_containerized():
        instructions = "<p>Restart the container to access the web interface.</p>"
    else:
        instructions = (
            "<p>Start it to access the web interface.</p>"
            "<p style='display: flex; gap: 5px; justify-content: center;'>Run <code>omd start </code> as the site user.</p>"
        )

    # fmt: off
    header = (
        "<!DOCTYPE html>"
        "<html lang='en'>"
        "<head>"
        "<title>Checkmk: Site Not Started</title>"
        "<meta http-equiv='refresh' content='60'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        "<link rel='icon' type='image/svg+xml' href='data:image/svg+xml;base64,"
        "PHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHZpZXdCb3g9IjAgMCAyOSAzNiI+"
        "PHBhdGggZmlsbD0iIzE1ZDFhMCIgZD0ibTE0LjE4NzEsMS42NDEzbDE0LjEzNzEsOC4xODI0djE2LjM1"
        "NjZsLTE0LjEzNzEsOC4xNzgzTC4wNSwyNi4xNzYyVjkuODE5NkwxNC4xODcxLDEuNjQxM1pNNC45MDcz"
        "LDEzLjU1MDZ2NS40Mjg3bDYuNjU4Ni00LjMwMjR2MTEuMjAxMmwyLjYyNTMsMS41MTU2LDIuNjIxMi0x"
        "LjUxNTZ2LTExLjIwMTJsNi42NTQ0LDQuMzAyNHYtNS40Mjg3bC05LjI3OTgtNS44MTM4LTkuMjc5OCw1"
        "LjgxMzhoMFoiLz48L3N2Zz4='>"
        "<style>"
        "*{margin:0;padding:0;box-sizing:border-box}"
        "body{background:rgb(28,34,40);color:#fff;"
        "font-family:Segoe UI,Roboto,Helvetica,Arial,sans-serif;"
        "display:flex;justify-content:center;align-items:center;min-height:100vh}"
        ".c{text-align:center;background:rgb(32,39,46);border-radius:12px;"
        "padding:48px;max-width:520px;width:90%}"
        ".l{margin-bottom:32px}"
        "h1{font-size:24px;font-weight:600;margin-bottom:16px}"
        "p{color:rgba(255,255,255,0.6);font-size:15px;line-height:1.6;margin-bottom:12px}"
        "code{background:rgba(255,255,255,0.1);padding:2px 8px;border-radius:4px;"
        "font-family:SFMono-Regular,Consolas,Liberation Mono,Menlo,monospace;"
        "font-size:14px;color:#15d1a0}"
        ".r{color:rgba(255,255,255,0.35);font-size:13px;margin-top:24px}"
        "</style>"
        "</head>"
        "<body>"
        "<div class='c'>"
        "<div class='l'>"
        "<svg xmlns='http://www.w3.org/2000/svg' width='180' height='54' viewBox='0 0 120 36'>"
        "<path fill='#15d1a0' d='m41.6868,24.1058c-2.7785,0-4.3314-1.5735-4.3314-4.497v-2.1119"
        "c0-2.9235,1.5363-4.497,4.3107-4.497,2.5715,0,4.0457,1.3499,4.145,3.673h-1.1222"
        "c-.1242-1.7806-1.1429-2.6543-2.9897-2.6543-2.1326,0-3.1926,1.1636-3.1926,3.5446v1.9918"
        "c0,2.3852,1.0559,3.5446,3.1926,3.5446,1.8468,0,2.8614-.8696,2.9897-2.6502h1.1222"
        "c-.0994,2.2775-1.5363,3.673-4.1243,3.673m6.8822-.2609v-15.1392h1.1636v6.3894"
        "c.7412-1.3417,2.1616-2.1491,3.6937-2.1119,2.1988,0,3.321,1.3292,3.321,3.8386v7.0271"
        "h-1.1677v-6.907c0-1.9462-.7454-2.9028-2.3438-2.9028-1.4949,0-2.6543.8282-3.5073,2.7578"
        "v7.0478h-1.1595Zm15.6775.2443c-2.9028,0-4.497-1.5735-4.497-4.497v-2.1119"
        "c0-2.9235,1.557-4.497,4.3976-4.497s4.3769,1.5735,4.3769,4.497v1.3085h-7.611v.7247"
        "c0,2.4059,1.0766,3.5653,3.2962,3.5653,1.909,0,2.9897-.8696,3.1098-2.3438h1.1222"
        "c-.1449,2.1781-1.6812,3.3624-4.1906,3.3624m-3.3376-6.3025h6.4888v-.2277"
        "c0-2.4059-1.0559-3.5653-3.2548-3.5653s-3.234,1.1636-3.234,3.5653v.2277Z"
        "m14.4932,6.3025c-2.7785,0-4.3314-1.5735-4.3314-4.497v-2.1119"
        "c0-2.9235,1.5363-4.497,4.3107-4.497,2.5715,0,4.0457,1.3499,4.145,3.673h-1.1222"
        "c-.1242-1.7806-1.1429-2.6543-2.9897-2.6543-2.1367,0-3.1926,1.1636-3.1926,3.5446v1.9918"
        "c0,2.3852,1.0559,3.5446,3.1926,3.5446,1.8468,0,2.8614-.8696,2.9897-2.6502h1.1222"
        "c-.0994,2.2775-1.5363,3.673-4.1243,3.673m6.8822-.265v-15.1433h1.1636v10.4351"
        "l5.9298-5.9132h1.4949l-4.3562,4.3314,4.4391,6.2818h-1.4079l-3.8593-5.4536-2.2402,2.1988"
        "v3.2548h-1.1595l-.0042.0083h0Zm10.6628,0v-10.7084h1.5528l.0663,1.6812"
        "c.6708-1.2216,1.9711-1.9669,3.3624-1.9255,1.4949,0,2.5094.6418,2.9442,1.8675"
        ".6998-1.1843,1.9835-1.9007,3.3624-1.8675,2.1367,0,3.321,1.2878,3.321,3.6481v7.3004"
        "h-1.8261v-7.1555c0-1.4286-.6253-2.1119-1.7392-2.1119s-2.0332.704-2.8241,2.2609v7.0106"
        "h-1.8261v-7.1555c0-1.4286-.6253-2.1119-1.7433-2.1119s-2.0332.704-2.8241,2.3645v6.907"
        "h-1.8303l.0041-.0041h0Zm17.8763,0v-15.1433h1.8261v9.7063l4.936-5.2672h2.2775"
        "l-4.1078,4.3562,4.1906,6.3439h-2.1781l-3.2755-5.0146-1.8468,1.9255v3.0891h-1.8261"
        "l.0042.0041h0Z'/>"
        "<path fill='#15d1a0' d='m14.1871,1.6413l14.1371,8.1824v16.3566l-14.1371,8.1783"
        "L.05,26.1762V9.8196L14.1871,1.6413ZM4.9073,13.5506v5.4287l6.6586-4.3024v11.2012"
        "l2.6253,1.5156,2.6212-1.5156v-11.2012l6.6544,4.3024v-5.4287l-9.2798-5.8138-9.2798,5.8138"
        "h0Z'/>"
        "</svg>"
        "</div>"
        "<h1>Site Not Started</h1>"
        f"<p>The site <code>{site_name}</code> is not running.</p>"
    )
    footer = (
        "<div class='r'>This page refreshes automatically every 60 seconds.</div>"
        "</div>"
        "</body></html>"
    )
    # fmt: on
    return header + instructions + footer


def _forwarded_headers_comment(forwarded_headers: str) -> str:
    if forwarded_headers == "manual":
        return (
            "# APACHE_FORWARDED_HEADERS is set to 'manual': Checkmk does not set\n"
            "# X-Forwarded-Proto/X-Forwarded-Ssl itself, so the values set by the proxy\n"
            "# or load balancer in front of this Apache reach the site unchanged. Set\n"
            "# them there, from the scheme of the client's connection to that proxy."
        )
    return (
        "# Tell the site whether the original client request came in via HTTP or HTTPS, since this\n"
        "# Apache is what terminates TLS (or forwards on to whatever does). The headers are set in\n"
        "# each of this site's Locations below instead of server-wide: every site's hook ends up in\n"
        "# the same system Apache, so a server-wide header would also apply to the other sites'\n"
        "# requests and override a site that has APACHE_FORWARDED_HEADERS set to 'manual'."
    )


def _forwarded_headers_directives(forwarded_headers: str) -> str:
    if forwarded_headers == "manual":
        return ""
    return (
        "\n    <IfModule headers_module>\n"
        "      RequestHeader set X-Forwarded-Proto expr=%{REQUEST_SCHEME}\n"
        "      RequestHeader set X-Forwarded-Ssl expr=%{HTTPS}\n"
        "    </IfModule>"
    )


def _hook_settings(settings: ApacheSettings) -> dict[str, str]:
    hook_settings = {"APACHE_MODE": settings.mode}
    if settings.proxies_site:
        hook_settings |= {
            "APACHE_TCP_ADDR": settings.tcp_addr,
            "APACHE_TCP_PORT": settings.tcp_port,
            "APACHE_FORWARDED_HEADERS": settings.forwarded_headers,
        }
    return hook_settings


def _render_apache_hook(site_name: str, settings: ApacheSettings) -> str:
    header = (
        _HOOK_VERSION_LINE
        + f"{_HOOK_SETTINGS_PREFIX}{json.dumps(_hook_settings(settings))}\n"
        + _HOOK_HEADER
    )
    if not settings.proxies_site:
        return header
    return header + _render_proxy_config(
        site_name, settings.tcp_addr, settings.tcp_port, settings.forwarded_headers
    )


def _render_proxy_config(
    site_name: str,
    apache_tcp_addr: str,
    apache_tcp_port: str,
    forwarded_headers: str,
) -> str:
    not_started_html = _site_not_started_html(site_name)
    headers = _forwarded_headers_directives(forwarded_headers)
    return f"""
# Make sure that symlink /omd does not make problems
<Directory />
  Options +FollowSymlinks
</Directory>

{_forwarded_headers_comment(forwarded_headers)}

<IfModule mod_proxy_http.c>
  ProxyRequests Off
  ProxyPreserveHost On

  <Proxy http://{apache_tcp_addr}:{apache_tcp_port}/{site_name}>
    Order allow,deny
    allow from all
  </Proxy>

  <Location /{site_name}>
    # Setting "retry=0" to prevent 60 second caching of problem states e.g. when
    # the site apache is down and someone tries to access the page.
    # "disablereuse=On" prevents the apache from keeping the connection which leads to
    # wrong devlivered pages sometimes
    ProxyPass http://{apache_tcp_addr}:{apache_tcp_port}/{site_name} retry=0 disablereuse=On timeout=120
    ProxyPassReverse http://{apache_tcp_addr}:{apache_tcp_port}/{site_name}{headers}
  </Location>

  # Reject "." and ".." segments, also URL-encoded, in requests to the site.
  # Apache resolves them before proxying, so the site only ever sees the
  # normalized path, and a request could name one URL and reach another one,
  # e.g. leave the REST API for a GUI page. Location matches the normalized
  # path, so the rule covers the whole site, in whichever direction a request
  # moves within it. THE_REQUEST is the raw request line sent by the client.
  <Location /{site_name}>
    <If "%{{THE_REQUEST}} =~ m#^\\S+\\s+[^?\\s]*/(\\.|%2e){{1,2}}(/|\\?|\\s)#i">
      Redirect 400
    </If>
  </Location>

  # RFC 7662 token introspection (cmk.gui.oauth.pages._introspect) is
  # deliberately unauthenticated, deviating from RFC 7662 section 2.1's
  # MUST-protect requirement -- it must never be reachable through this
  # public proxy. Location sections merge in file order, not by
  # specificity (that's Directory) -- this block must stay after the
  # proxy Location above, since that order is what lets this Require
  # win if the general Location ever gains one of its own.
  <Location /{site_name}/check_mk/oauth_introspect.py>
    Require all denied
  </Location>

  <Location /.well-known/oauth-authorization-server/oauth-{site_name}>
    # RFC 8414 authorization server metadata for this site. Single path
    # segment (oauth-{site_name}, not {site_name}/check_mk/...): MCP clients
    # (observed with Claude Code) don't reliably do RFC 8414's path insertion
    # for multi-segment issuer paths. Lives outside the /{site_name} prefix,
    # so it needs its own Location, but is served by the same site backend
    # (see cmk.gui's noauth:oauth_authorization_server page).
    ProxyPass http://{apache_tcp_addr}:{apache_tcp_port}/{site_name}/check_mk/oauth_authorization_server.py
    ProxyPassReverse http://{apache_tcp_addr}:{apache_tcp_port}/{site_name}/check_mk/oauth_authorization_server.py{headers}
  </Location>

  # The authorization server's own endpoints, nested under its issuer path
  # (/oauth-{site_name}/...) instead of under /{site_name}/check_mk/...: a
  # client that guesses endpoint paths from the issuer instead of reading
  # them out of the RFC 8414 metadata document lands on the real thing.
  <Location /oauth-{site_name}/authorize>
    ProxyPass http://{apache_tcp_addr}:{apache_tcp_port}/{site_name}/check_mk/oauth_authorize.py
    ProxyPassReverse http://{apache_tcp_addr}:{apache_tcp_port}/{site_name}/check_mk/oauth_authorize.py{headers}
  </Location>

  <Location /oauth-{site_name}/token>
    ProxyPass http://{apache_tcp_addr}:{apache_tcp_port}/{site_name}/check_mk/oauth_token.py
    ProxyPassReverse http://{apache_tcp_addr}:{apache_tcp_port}/{site_name}/check_mk/oauth_token.py{headers}
  </Location>

  <Location /oauth-{site_name}/register>
    ProxyPass http://{apache_tcp_addr}:{apache_tcp_port}/{site_name}/check_mk/oauth_client_registration.py
    ProxyPassReverse http://{apache_tcp_addr}:{apache_tcp_port}/{site_name}/check_mk/oauth_client_registration.py{headers}
  </Location>

  <Proxy http://{apache_tcp_addr}:{apache_tcp_port}/.well-known/oauth-protected-resource/{site_name}/check_mk/mcp>
    Order allow,deny
    allow from all
  </Proxy>

  # OAuth 2.0 Protected Resource Metadata (RFC 9728) for the MCP server. Public
  # discovery document at the origin root, routed to the site's own Apache which
  # proxies it on to the MCP server. Unknown site -> no such <site>.conf, so this
  # <Location> does not exist and the request 404s (never another site's data).
  <Location /.well-known/oauth-protected-resource/{site_name}/check_mk/mcp>
    ProxyPass http://{apache_tcp_addr}:{apache_tcp_port}/.well-known/oauth-protected-resource/{site_name}/check_mk/mcp retry=0 disablereuse=On timeout=120
    ProxyPassReverse http://{apache_tcp_addr}:{apache_tcp_port}/.well-known/oauth-protected-resource/{site_name}/check_mk/mcp{headers}
    Require all granted
  </Location>
</IfModule>

<IfModule !mod_proxy_http.c>
  Alias /{site_name} /omd/sites/{site_name}
  <Directory /omd/sites/{site_name}>
    Deny from all
    ErrorDocument 403 "<h1>Checkmk: Incomplete Apache Installation</h1>You need mod_proxy and
    mod_proxy_http in order to run the web interface of Checkmk."
  </Directory>
</IfModule>

<Location /{site_name}>
  ErrorDocument 503 "{not_started_html}"
</Location>
"""


def create_apache_hook(apache_config: Path, site_name: str, settings: ApacheSettings) -> None:
    apache_config.parent.mkdir(parents=True, exist_ok=True)
    with open(apache_config, "w") as f:
        f.write(_render_apache_hook(site_name, settings))
    os.chmod(apache_config, 0o644)  # Ensure the site user can read the files created by root


def apache_hook_is_outdated(apache_config: Path) -> bool:
    """Whether this version writes a hook that root has to install with 'omd update-apache-config'"""
    try:
        hook = apache_config.read_text()
    except OSError:
        # A site disabled with 'omd disable' has no hook on purpose, and 'omd update-apache-config'
        # would enable it again. An unreadable hook tells nothing.
        return False
    # Root wrote it by hand, and 'omd update-apache-config' would overwrite it
    if _HOOK_HEADER not in hook:
        return False
    return not hook.startswith(_HOOK_VERSION_LINE)


class ApacheHookState(enum.StrEnum):
    UP_TO_DATE = "up-to-date"
    CHANGED = "changed"
    # Written without settings, like by earlier releases: nothing tells what changed
    LEGACY = "legacy"
    UNREADABLE = "unreadable"
    # A site disabled with 'omd disable' has no hook on purpose, and 'omd update-apache-config'
    # would enable it again
    MISSING = "missing"
    # Root wrote it by hand, and 'omd update-apache-config' would overwrite it
    UNMANAGED = "unmanaged"


@dataclass(frozen=True)
class ApacheHookStatus:
    state: ApacheHookState
    # The settings the hook would be written with now, as far as they differ
    changed: dict[str, str] = field(default_factory=dict)


def _recorded_settings(hook: str) -> dict[str, object]:
    for line in hook.splitlines():
        if line.startswith(_HOOK_SETTINGS_PREFIX):
            try:
                recorded = json.loads(line.removeprefix(_HOOK_SETTINGS_PREFIX))
            except ValueError:
                return {}
            return recorded if isinstance(recorded, dict) else {}
    return {}


def apache_hook_status(apache_config: Path, settings: ApacheSettings) -> ApacheHookStatus:
    """Whether the hook still matches the settings of the site"""
    try:
        hook = apache_config.read_text()
    except FileNotFoundError:
        return ApacheHookStatus(ApacheHookState.MISSING)
    except OSError:
        return ApacheHookStatus(ApacheHookState.UNREADABLE)

    if _HOOK_HEADER not in hook:
        return ApacheHookStatus(ApacheHookState.UNMANAGED)
    if not (recorded := _recorded_settings(hook)):
        return ApacheHookStatus(ApacheHookState.LEGACY)

    expected = _hook_settings(settings)
    # The other settings only count in the mode the hook was written for
    if recorded.get("APACHE_MODE") != settings.mode:
        return ApacheHookStatus(ApacheHookState.CHANGED, {"APACHE_MODE": settings.mode})
    if changed := {name: value for name, value in expected.items() if recorded.get(name) != value}:
        return ApacheHookStatus(ApacheHookState.CHANGED, changed)
    return ApacheHookStatus(ApacheHookState.UP_TO_DATE)


def delete_apache_hook(apache_config: Path) -> None:
    try:
        os.remove(apache_config)
    except FileNotFoundError:
        return
    except Exception as e:
        sys.stderr.write(f"Cannot remove apache hook {apache_config}: {e}\n")


def init_cmd(version_info: VersionInfo, name: str, action: str) -> str:
    return version_info.INIT_CMD % {
        "name": name,
        "action": action,
    }


def reload_apache(version_info: VersionInfo) -> None:
    sys.stdout.write("Reloading Apache...")
    sys.stdout.flush()
    show_success(subprocess.call([version_info.APACHE_CTL, "graceful"]) >> 8)


def restart_apache(version_info: VersionInfo, verbose: bool) -> None:
    status_cmd = init_cmd(version_info, version_info.APACHE_INIT_NAME, "status")
    status_exit_code = subprocess.call(
        shlex.split(status_cmd), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )
    if status_exit_code == 0:
        sys.stdout.write("Restarting Apache...")
        sys.stdout.flush()
        restart_cmd = shlex.split(init_cmd(version_info, version_info.APACHE_INIT_NAME, "restart"))
        show_success(subprocess.call(restart_cmd, stdout=subprocess.DEVNULL))
    else:
        if verbose:
            sys.stdout.write(f"Non-zero exit code {status_exit_code} from {status_cmd}.\n")
        sys.stdout.write("Skipping Apache restart.\n")


APACHE_MODE = Hook(
    name="APACHE_MODE",
    choices=lambda _edition: [
        ("own", "Run an own webserver process for this instance"),
        ("none", "Do not run or configure a webserver"),
    ],
    default=lambda _edition: "own",
    activation=null_action,
)

APACHE_TCP_ADDR = Hook(
    name="APACHE_TCP_ADDR",
    choices=lambda _edition: apache_TCP_addr_has_error,
    default=lambda _edition: "127.0.0.1",
    depends=lambda c: c.get("APACHE_MODE") == "own",
    activation=write_apache_listen_conf,
)

APACHE_FORWARDED_HEADERS = Hook(
    name="APACHE_FORWARDED_HEADERS",
    choices=lambda _edition: [
        ("auto", "Automatically set X-Forwarded-Proto/-Ssl for sites"),
        ("manual", "I set X-Forwarded-Proto/-Ssl myself in the system Apache"),
    ],
    default=lambda _edition: "auto",
    depends=lambda c: c.get("APACHE_MODE") == "own",
    activation=null_action,
)
