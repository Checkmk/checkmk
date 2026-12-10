#!/bin/bash
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# shellcheck source=agents/plugins/mk_mysql
MK_SOURCE_ONLY=true source "${UNIT_SH_PLUGINS_DIR}/mk_mysql"

# The uid the "mysql" account resolves to while a test runs. setUp resets it to
# the default; a test that wants the socket of the suite to count as trusted
# sets it to SOCKET_UID.
DEFAULT_TRUSTED_ACCOUNT_UID=114
TRUSTED_ACCOUNT_UID="${DEFAULT_TRUSTED_ACCOUNT_UID}"

# The command line of every process the faked ps reports, uid first.
FAKE_PS_OUTPUT=""

ATTACKER_UID=1000
SOCKET_OF_A_SERVER="/var/run/mysqld/mysqld.sock"

# The owner the test socket gets where the suite runs as root. trusted_uids
# always reports 0, so a socket of root would be accepted and the tests that
# expect a refusal would pass for the wrong reason.
UID_OF_NOBODY=65534

# The account lookup of this host. setUp reinstalls it, so a test may replace it.
fake_id() {
    case "$2" in
        mysql) echo "${TRUSTED_ACCOUNT_UID}" ;;
        *) return 1 ;; # mariadb has no account on this host
    esac
}

ps() {
    printf '%s' "${FAKE_PS_OUTPUT}"
}

# Skips the tests that need a real socket file where no python3 can create one.
require_socket_file() {
    [ -S "${SOCKET}" ] || startSkipping
}

oneTimeSetUp() {
    SOCKET="${SHUNIT_TMPDIR}/mysqld.sock"
    PLAIN_FILE="${SHUNIT_TMPDIR}/plain_file"
    DIRECTORY="${SHUNIT_TMPDIR}/directory"
    MISSING_PATH="${SHUNIT_TMPDIR}/absent.sock"
    LINK_TO_SOCKET="${SHUNIT_TMPDIR}/link_to_socket"
    DANGLING_LINK="${SHUNIT_TMPDIR}/dangling_link"

    touch "${PLAIN_FILE}"
    mkdir -p "${DIRECTORY}"
    ln -sf "${MISSING_PATH}" "${DANGLING_LINK}"
    command -v python3 >/dev/null 2>&1 &&
        python3 -c 'import socket, sys; socket.socket(socket.AF_UNIX).bind(sys.argv[1])' "${SOCKET}"
    ln -sf "${SOCKET}" "${LINK_TO_SOCKET}"

    [ "${UID}" -eq 0 ] && [ -S "${SOCKET}" ] && chown "${UID_OF_NOBODY}" "${SOCKET}"
    SOCKET_UID=$(stat -Lc %u -- "${SOCKET}" 2>/dev/null)

    # The faked service account and the owner of the socket have to stay two
    # different uids, whoever runs the suite.
    [ "${SOCKET_UID:-}" = "${DEFAULT_TRUSTED_ACCOUNT_UID}" ] && DEFAULT_TRUSTED_ACCOUNT_UID=115
    return 0
}

setUp() {
    endSkipping
    TRUSTED_ACCOUNT_UID="${DEFAULT_TRUSTED_ACCOUNT_UID}"
    FAKE_PS_OUTPUT=""
    # shellcheck disable=SC2317 # overwritten function called indirectly
    id() { fake_id "$@"; }
}

#   .--process list--------------------------------------------------------.

test_socket_of_an_untrusted_process_is_ignored() {
    # Any local user may name a binary "mysqld" and advertise a socket of their own.
    FAKE_PS_OUTPUT=" ${ATTACKER_UID} /home/attacker/mysqld rogue.py --socket=/tmp/evil.sock
"
    assertEquals "" "$(sockets_from_process_list)"
}

test_socket_of_a_mysqld_running_as_root_is_taken() {
    FAKE_PS_OUTPUT="    0 /usr/sbin/mysqld --socket=${SOCKET_OF_A_SERVER}
"
    assertEquals "${SOCKET_OF_A_SERVER}" "$(sockets_from_process_list)"
}

test_socket_of_a_mysqld_running_as_the_service_account_is_taken() {
    FAKE_PS_OUTPUT="  ${TRUSTED_ACCOUNT_UID} /usr/sbin/mysqld --socket=${SOCKET_OF_A_SERVER}
"
    assertEquals "${SOCKET_OF_A_SERVER}" "$(sockets_from_process_list)"
}

test_only_the_trusted_process_survives() {
    FAKE_PS_OUTPUT=" ${ATTACKER_UID} /home/attacker/mysqld rogue.py --socket=/tmp/evil.sock
  ${TRUSTED_ACCOUNT_UID} /usr/sbin/mysqld --socket=${SOCKET_OF_A_SERVER}
"
    assertEquals "${SOCKET_OF_A_SERVER}" "$(sockets_from_process_list)"
}

test_a_mysqld_without_a_socket_argument_yields_nothing() {
    FAKE_PS_OUTPUT="  ${TRUSTED_ACCOUNT_UID} /usr/sbin/mysqld --datadir=/var/lib/mysql
"
    assertEquals "" "$(sockets_from_process_list)"
}

test_an_empty_process_list_yields_nothing() {
    assertEquals "" "$(sockets_from_process_list)"
}

#   .--socket owner--------------------------------------------------------.

test_a_socket_an_untrusted_user_owns_is_rejected() {
    # A trusted mysqld may advertise an untrusted path, so the file is checked too.
    require_socket_file
    assertFalse "is_trusted_socket '${SOCKET}'"
}

test_a_socket_a_trusted_account_owns_is_accepted() {
    require_socket_file
    TRUSTED_ACCOUNT_UID="${SOCKET_UID}"
    assertTrue "is_trusted_socket '${SOCKET}'"
}

test_a_regular_file_is_rejected() {
    # A path that is no socket is refused whoever owns it.
    assertFalse "is_trusted_socket '${PLAIN_FILE}'"
}

test_a_directory_is_rejected() {
    assertFalse "is_trusted_socket '${DIRECTORY}'"
}

test_a_path_that_does_not_exist_is_rejected() {
    assertFalse "is_trusted_socket '${MISSING_PATH}'"
}

test_a_symbolic_link_is_judged_by_its_target() {
    # -S resolves the link, so the ownership lookup has to resolve it as well.
    require_socket_file
    TRUSTED_ACCOUNT_UID="${SOCKET_UID}"
    assertTrue "is_trusted_socket '${LINK_TO_SOCKET}'"
}

test_a_dangling_symbolic_link_is_rejected() {
    assertFalse "is_trusted_socket '${DANGLING_LINK}'"
}

test_a_host_without_the_service_accounts_still_trusts_root() {
    # The lookup fails for every account here, which is normal on such a host.
    # setUp reinstalls the stub for the next test.
    id() { return 1; }
    assertEquals "0" "$(trusted_uids)"
    assertTrue "the lookup failure must not fail the function" "trusted_uids >/dev/null"
}

test_the_filter_keeps_only_the_trusted_socket() {
    require_socket_file
    TRUSTED_ACCOUNT_UID="${SOCKET_UID}"
    assertEquals \
        "${SOCKET}" \
        "$(printf '%s\n' "${SOCKET}" "${PLAIN_FILE}" "${MISSING_PATH}" | keep_trusted_sockets)"
}

test_the_filter_drops_a_socket_of_an_untrusted_owner() {
    require_socket_file
    assertEquals "" "$(printf '%s\n' "${SOCKET}" | keep_trusted_sockets)"
}

# shellcheck disable=SC1090 # Can't follow
. "$UNIT_SH_SHUNIT2"
