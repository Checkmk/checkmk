"""Plugin families and active checks supported by the relay component."""

# Every plug-in family in packages/cmk-plugins runs on the relay, except these.
# Family name -> why its special agent cannot run there.
# After changing this, run 'make relock_venv'
# to update the Python dependencies of the relay
RELAY_UNSUPPORTED_PLUGIN_FAMILIES = {
    "elasticsearch": "the special agent shares its name with the elasticsearch active check, which would be confusing",
    "ibm_svc": "the special agent logs in with the site user's ~/.ssh key, which no relay has",
}

def relay_plugin_families(families):
    """Filter out the families that cannot run on the relay.

    Args:
        families: All plug-in families of packages/cmk-plugins.

    Returns:
        The families that run on the relay.
    """
    unknown = [family for family in RELAY_UNSUPPORTED_PLUGIN_FAMILIES if family not in families]
    if unknown:
        fail("RELAY_UNSUPPORTED_PLUGIN_FAMILIES names unknown families: %s" % unknown)
    return [family for family in families if family not in RELAY_UNSUPPORTED_PLUGIN_FAMILIES]

# Single source of truth for the relay-supported active checks:
# check name -> the Bazel target that provides its binary.
# The keys drive the cmk.active_check_supported_on_relay entry-point group
# (cmk/BUILD, read by the site-side dispatch gate); the values are the
# active-check binaries bundled into the relay image (omd/non-free/relay/BUILD).
# cmk_inv is deliberately absent: HW/SW Inventory runs on the SITE and uses the
# relay only as a fetcher, so it must never be dispatched to a relay.
RELAY_SUPPORTED_ACTIVE_CHECKS = {
    "cert": "//omd/packages/check-cert:check-cert",
    "httpv2": "//packages/check-http:check_http_tar",
    "icmp": "//omd/packages/monitoring-plugins:check_icmp",
}
