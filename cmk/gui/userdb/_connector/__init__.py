#!/usr/bin/env python3
# Copyright (C) 2023 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from ._base import CheckCredentialsResult as CheckCredentialsResult
from ._base import ConnectorType as ConnectorType
from ._base import CredentialFailure as CredentialFailure
from ._base import LoadUsersFunction as LoadUsersFunction
from ._base import SaveUsersFunction as SaveUsersFunction
from ._base import UserConnector as UserConnector
from ._registry import user_connector_registry as user_connector_registry
from ._registry import UserConnectorRegistry as UserConnectorRegistry
