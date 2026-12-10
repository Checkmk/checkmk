#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
import pathlib
import re
from collections.abc import Sequence

GPL = r"""# Copyright \(C\) \d{4} Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk \(https://checkmk.com\). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package."""

ENTERPRISE = r"""# Copyright \(C\) \d{4} Checkmk GmbH - License: Checkmk Enterprise License
# This file is part of Checkmk \(https://checkmk.com\). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package."""

ENTERPRISE_HEADER = re.compile(rf"#!/usr/bin/env python3\n{ENTERPRISE}")
ENTERPRISE_HEADER_NO_SHEBANG = re.compile(rf"{ENTERPRISE}")

ENTERPRISE_HEADER_ALERT_HANDLERS = re.compile(
    rf"""#!/usr/bin/env python3
# .+

{ENTERPRISE}"""
)

ENTERPRISE_HEADER_NOTIFICATION = re.compile(
    rf"""#!/usr/bin/env python3
# .+(\n# Bulk: (yes|no))?

{ENTERPRISE}
"""
)


OMD_HEADER = re.compile(rf"#!/omd/versions/###OMD_VERSION###/bin/python3\n{GPL}")

GPL_HEADER = re.compile(rf"#!/usr/bin/env (python3|-S python3 -P)\n{GPL}")
GPL_HEADER_NO_SHEBANG = re.compile(rf"{GPL}")

GPL_HEADER_NOTIFICATION = re.compile(
    rf"""#!/usr/bin/env python3
# .+(\n# Bulk: (yes|no))?

{GPL}
"""
)


ignored_files = [
    # Vendored, Apache-2.0
    "bazel/tools/rules_mypy/mypy/private/mypy_runner.py",
    "bazel/tools/rules_mypy/mypy/private/py_type_library.py",
    "packages/cmk-notification-plugins/cmk/notification_plugins/ilert.py",
    "packages/cmk-notification-plugins/cmk/notification_plugins/signl4.py",
    "tests/system/redfish/mockup-server/redfishMockupServer.py",
    "tests/system/redfish/mockup-server/rfSsdpServer.py",
    # Remove when CMK-31227 is implemented
    "packages/cmk-agent-receiver/cmk/agent_receiver/relay/api/__init__.py",
    "packages/cmk-agent-receiver/cmk/agent_receiver/relay/api/routers/relays/handlers/cert_retriever.py",
    "packages/cmk-agent-receiver/cmk/testlib/agent_receiver/schema.py",
    "packages/cmk-agent-receiver/cmk_agent_receiver_tests/component/relay/test_cert_refresh.py",
    "packages/cmk-agent-receiver/cmk_agent_receiver_tests/component/relay/test_create_task_unknown_relay.py",
    "packages/cmk-agent-receiver/cmk_agent_receiver_tests/component/relay/test_forward_monitoring_data.py",
    "packages/cmk-agent-receiver/cmk_agent_receiver_tests/component/relay/test_get_tasks_should_not_fail.py",
    "packages/cmk-agent-receiver/cmk_agent_receiver_tests/unit/agent_receiver/relay/test_cert_retriever.py",
    "packages/cmk-agent-receiver/cmk_agent_receiver_tests/unit/testlib/__init__.py",
]

# Similar logic to our partial GitHub sync approach. Both select enterprise files or directories
# based on their name.
enterprise_names = [
    "non-free",
    "nonfree",
    "pro",
    "ultimate",
    "ultimatemt",
    "cloud",
]


notification_dirs = [
    "notifications/",
    "packages/cmk-notification-plugins/notifications/",
    "non-free/packages/cmk-notification-plugins-nonfree/notifications/",
]


def is_notification_file(path: str) -> bool:
    return any(path.startswith(d) for d in notification_dirs)


def needs_enterprise_license(path: str) -> bool:
    parts = set(path.split("/"))
    return any(name in parts for name in enterprise_names)


def get_file_header(path: str, length: int = 30) -> str:
    with open(path) as file:
        head = [file.readline() for x in range(length)]
        return "".join(head)


def check_for_license_header_violation(file_path: str) -> str | None:
    if file_path.startswith("omd/non-free/packages/alert-handling/alert_handlers/"):
        if not ENTERPRISE_HEADER_ALERT_HANDLERS.match(get_file_header(file_path, length=8)):
            return "enterprise header with alert handler not matching"
    elif is_notification_file(file_path) and needs_enterprise_license(file_path):
        if not ENTERPRISE_HEADER_NOTIFICATION.match(get_file_header(file_path, length=10)):
            return "enterprise header with notification not matching"
    elif needs_enterprise_license(file_path):
        header = get_file_header(file_path, length=4)
        if not (ENTERPRISE_HEADER.match(header) or ENTERPRISE_HEADER_NO_SHEBANG.match(header)):
            return "enterprise header not matching"
    elif file_path in ("omd/packages/omd/omd.bin.py", "omd/packages/omd/omd_site_user.py"):
        if not OMD_HEADER.match(get_file_header(file_path, length=23)):
            return "omd gpl license header not matching"
    elif is_notification_file(file_path):
        if not GPL_HEADER_NOTIFICATION.match(get_file_header(file_path, length=10)):
            return "gpl header with notification not matching"
    else:
        header = get_file_header(file_path, length=4)
        if not (GPL_HEADER.match(header) or GPL_HEADER_NO_SHEBANG.match(header)):
            return "gpl header not matching"
    return None


def find_violations(src_paths: Sequence[str]) -> list[tuple[str, str]]:
    """The files without the right header, each with its resolved path and the reason."""
    violations = []
    for src_path in src_paths:
        if src_path in ignored_files:
            continue
        res = check_for_license_header_violation(src_path)
        if res:
            violations.append((str(pathlib.Path(src_path).resolve()), res))
    return violations


def sarif_run(violations: Sequence[tuple[str, str]]) -> dict[str, object]:
    return {
        "tool": {
            "driver": {
                "name": "LicenseHeaderCheck",
                "rules": [
                    {
                        "id": "license-header",
                        "shortDescription": {"text": "License header must be present and correct"},
                    }
                ],
            }
        },
        "results": [
            {
                "ruleId": "license-header",
                "level": "error",
                "message": {"text": f"{src_path}: {reason}"},
                "locations": [{"physicalLocation": {"artifactLocation": {"uri": src_path}}}],
            }
            for src_path, reason in violations
        ],
    }


def human_report(violations: Sequence[tuple[str, str]]) -> str:
    """Human-readable findings block; empty string without violations."""
    if not violations:
        return ""
    lines = [f"  {src_path}: {res}" for src_path, res in violations]
    return "LICENSE HEADER VIOLATIONS:\n" + "\n".join(lines) + "\n"
