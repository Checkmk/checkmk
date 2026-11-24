#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from cmk.web.utils import permission_verification as permissions

PERMISSIONS = permissions.AllPerm(
    [
        permissions.Perm("wato.rulesets"),
        permissions.Optional(permissions.Perm("wato.add_or_modify_executables")),
        permissions.Optional(permissions.OkayToIgnorePerm("wato.agent_deploy_custom_files")),
    ]
)

# Rendering or validating a form checks which stored passwords the user may use.
FORM_PERMISSIONS = permissions.AllPerm(
    [
        *PERMISSIONS.perms,
        permissions.Optional(permissions.Perm("wato.edit_all_passwords")),
    ]
)
