#!/usr/bin/env python3
# Copyright (C) 2023 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.


import os
import shlex
import subprocess
import sys
from pathlib import Path

from omdlib.config_choices import ApacheNetworkPortHasError, ApacheTCPAddrHasError
from omdlib.console import show_success
from omdlib.version_info import VersionInfo

__all__ = [
    "register_with_system_apache",
    "unregister_from_system_apache",
    "delete_apache_hook",
    "is_apache_hook_up_to_date",
]


def register_with_system_apache(
    version_info: VersionInfo,
    apache_config: Path,
    site_name: str,
    apache_tcp_addr: str,
    apache_tcp_port: str,
    forwarded_headers: str,
    apache_reload: bool,
    verbose: bool,
) -> None:
    """Apply the site specific configuration to the system global apache

    Basically update the apache configuration to register the mod_proxy configuration
    and the reload or restart the system apache.

    Root permissions are needed to make this work.
    """
    if (err := ApacheTCPAddrHasError()(apache_tcp_addr)).is_error():
        sys.exit(f"Invalid value for '{apache_tcp_addr}' for APACHE_TCP_ADDR'. {err.error}\n")
    if (err := ApacheNetworkPortHasError()(apache_tcp_port)).is_error():
        sys.exit(f"Invalid value for '{apache_tcp_port}' for APACHE_TCP_PORT'. {err.error}\n")

    create_apache_hook(
        apache_config,
        site_name,
        apache_tcp_addr,
        apache_tcp_port,
        apache_hook_version(),
        forwarded_headers,
    )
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


def is_apache_hook_up_to_date(apache_config: Path) -> bool:
    with open(apache_config) as f:
        header = f.readline()
        return header == apache_hook_header(apache_hook_version()) + "\n"


def apache_hook_header(version: int) -> str:
    return f"# version: {version}"


def apache_hook_version() -> int:
    return 7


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


def create_apache_hook(
    apache_config: Path,
    site_name: str,
    apache_tcp_addr: str,
    apache_tcp_port: str,
    version: int,
    forwarded_headers: str,
) -> None:
    """
    Note: If you change the content of this file, you will have to increase the
    apache_hook_version(). It will trigger a mechanism in `omd update` that notifies users about the
    fact that they have to call `omd update-apache-config SITE` afterwards.
    """

    headers = _forwarded_headers_directives(forwarded_headers)
    apache_config.parent.mkdir(parents=True, exist_ok=True)
    with open(apache_config, "w") as f:
        f.write(
            f"""{apache_hook_header(version)}
# This file is managed by 'omd' and will automatically be overwritten. Better do not edit manually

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
  ErrorDocument 503 "<!DOCTYPE html><html lang='en'><head><title>Checkmk: Site Not Started</title><meta http-equiv='refresh' content='60'></head><body><h1>Checkmk: Site Not Started</h1>You need to start this site in order to access the web interface.</body></html>"
</Location>
"""
        )
        os.chmod(apache_config, 0o644)  # Ensure the site user can read the files created by root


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
