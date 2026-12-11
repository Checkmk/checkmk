#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

"""How the agent logs in to AWS.

The agent logs in once per run as the "hub": with an access key, with the boto3
default credential chain or with a named profile. Without spokes, it monitors the account of the login.

To monitor other accounts, the hub assumes a "spoke" role of the same name in each of
them. Every spoke is exactly one AssumeRole away from the login identity: the agent never
assumes a role from a spoke. If the login itself is an assumed role, for example from a
profile with role_arn or an instance profile, AWS counts the spoke as a chained role and
limits its session to one hour. The agent does not request a longer session (it passes no
DurationSeconds), so the limit never makes AssumeRole fail.

The spoke accounts are either listed in the rule or, for an organization, found by
ListAccounts on every run. The hub calls ListAccounts itself, or it assumes an account list
role in the management account for that one call. That role is also one AssumeRole away
from the login identity, and the spokes are not assumed through it.

If ListAccounts fails, the accounts of the last successful listing are monitored. A failed
listing says nothing about the accounts themselves, and without their data Checkmk would
show their services as vanished.
"""

import functools
import json
import re
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final, Literal

import boto3
import botocore
import botocore.loaders
import botocore.session
from botocore.credentials import CredentialResolver

from cmk.server_side_programs.v1 import Storage

from .api_calls import API_CALLS
from .config import (
    AGENT,
    AwsAccessError,
    BAD_CREDENTIAL_PROCESS_OUTPUT,
    describe_credential_failure,
)

# boto3 sessions are not thread-safe, their clients are. Create every client under this lock.
CLIENT_LOCK = threading.Lock()

# The secrets that the requests of the agent carry, masked in the VCR trace.
VCR_FILTER_HEADERS: Final = (
    ("authorization", "****"),  # SigV4 signature and access key ID
    ("x-amz-security-token", "****"),
    ("x-amz-sso_bearer_token", "****"),
    ("x-aws-ec2-metadata-token", "****"),
)
VCR_FILTER_POST_DATA_PARAMETERS: Final = (
    ("WebIdentityToken", "****"),  # STS AssumeRoleWithWebIdentity
    ("clientSecret", "****"),  # SSO OIDC CreateToken, when botocore refreshes an SSO token
    ("refreshToken", "****"),
)

# The secrets in the responses: JSON from the instance metadata service (and the container
# credential endpoints), lowerCamelCase JSON from SSO and SSO OIDC, XML from STS.
_JSON_CREDENTIAL = re.compile(
    rb'("(?:AccessKeyId|SecretAccessKey|SessionToken|Token'
    rb"|accessKeyId|secretAccessKey|sessionToken|accessToken|refreshToken|idToken)"
    rb'"\s*:\s*")[^"]*(")'
)
_XML_CREDENTIAL = re.compile(rb"(<(AccessKeyId|SecretAccessKey|SessionToken)>)[^<]*(</\2>)")


def redact_credentials(body: bytes) -> bytes:
    """Mask the credentials and tokens in an AWS response body, for the VCR trace.

    The structure stays valid, so the agent can still replay the trace.
    """
    body = _JSON_CREDENTIAL.sub(rb"\1****\2", body)
    return _XML_CREDENTIAL.sub(rb"\1****\3", body)


@dataclass(frozen=True)
class AccessKey:
    key_id: str
    secret: str


@dataclass(frozen=True)
class NativeIdentity:
    """AWS-native auth identity

    The instance profile, or the role of the EKS pod or ECS task, of the machine that runs
    the agent on AWS: the site or the Relay.
    """

    identity: Literal["instance", "workload"]


@dataclass(frozen=True)
class NamedProfile:
    """A profile of the ~/.aws files, for example one with a credential_process.

    Checkmk stores no secret. The profile is read on the system that runs the agent: the
    site or the Relay.
    """

    name: str


@dataclass(frozen=True)
class DefaultCredentials:
    """The default credential chain of the AWS SDK.

    Environment variables, the ~/.aws files, then the identity of the instance or workload,
    of the machine that runs the agent: the site or the Relay. The first that the SDK finds
    wins.
    """


@dataclass(frozen=True)
class HubCredentials:
    login: AccessKey | NativeIdentity | NamedProfile | DefaultCredentials
    session_name: str = "checkmk"


@dataclass(frozen=True)
class Organization:
    """Every active account of the organization, except the excluded ones."""

    excluded_ids: Sequence[str] = ()
    list_role_arn: str | None = None
    list_external_id: str | None = None
    include_management_account: bool = False


@dataclass(frozen=True)
class OwnAccount:
    """The account of the login, found by GetCallerIdentity."""


@dataclass(frozen=True)
class SpokeAccounts:
    accounts: Sequence[str] | Organization | OwnAccount
    role_name: str
    external_id: str | None = None


def role_session_name(site: str | None) -> str:
    """The RoleSessionName of every AssumeRole call. CloudTrail shows it to the customer.

    Site IDs only use letters, digits and underscores, which AWS accepts here. The Relay
    sets no OMD_SITE, so the special agent there sends only "checkmk".
    """
    return f"checkmk-{site}" if site else "checkmk"


@functools.cache
def _model_loader() -> botocore.loaders.Loader:
    """The loader of the AWS service models, shared by every session of the run.

    Each botocore session would otherwise parse and keep its own copy of the models. The
    EC2 model alone takes about 24 MiB, which a run over many accounts paid per account.
    The models are only read, so the sessions can share them.
    """
    return botocore.loaders.create_loader(
        botocore.session.get_session().get_config_variable("data_path")
    )


def _new_session(
    region: str,
    *,
    access_key_id: str | None = None,
    secret_access_key: str | None = None,
    session_token: str | None = None,
    profile_name: str | None = None,
    credential_resolvers: Sequence[str] = (),
) -> boto3.session.Session:
    loader = _model_loader()
    botocore_session = botocore.session.get_session()
    botocore_session.register_component("data_loader", loader)

    if credential_resolvers:
        default = botocore_session.get_component("credential_provider")
        botocore_session.register_component(
            "credential_provider",
            CredentialResolver([p for p in default.providers if p.METHOD in credential_resolvers]),
        )

    # Under the lock: boto3 appends its own data path to the shared loader, which other
    # threads read while they create clients.
    with CLIENT_LOCK:
        session = boto3.session.Session(
            aws_access_key_id=access_key_id,
            aws_secret_access_key=secret_access_key,
            aws_session_token=session_token,
            region_name=region,
            botocore_session=botocore_session,
            profile_name=profile_name,
        )
        loader.search_paths[:] = dict.fromkeys(loader.search_paths)
    return API_CALLS.watch(session)


# The boto3 credential providers of each native identity. The workload never gets the
# instance profile: in a pod or task, that is the role of the host, which every workload on
# the host shares.
_NATIVE_PROVIDERS: Final[Mapping[Literal["instance", "workload"], Sequence[str]]] = {
    "instance": ("iam-role",),  # EC2 IMDS
    "workload": (
        "container-role",  # EKS pod identity, ECS task role
        "assume-role-with-web-identity",  # IRSA
    ),
}


def _login_session(
    login: AccessKey | NativeIdentity | NamedProfile | DefaultCredentials, region: str
) -> boto3.session.Session:
    # Reads the shared config, so a missing profile or a bad config file raises a
    # BotoCoreError here. The callers build the session inside their own try.
    match login:
        case AccessKey(key_id=key_id, secret=secret):
            return _new_session(region, access_key_id=key_id, secret_access_key=secret)
        case NativeIdentity(identity=identity):
            return _new_session(region, credential_resolvers=_NATIVE_PROVIDERS[identity])
        case NamedProfile(name=name):
            return _new_session(region, profile_name=name)
        case DefaultCredentials():
            return _new_session(region)


def _assume_role(
    session: boto3.session.Session,
    role_arn: str,
    external_id: str | None,
    session_name: str,
    region: str,
    config: botocore.config.Config | None,
) -> tuple[boto3.session.Session, str]:
    """The session of the assumed role, and the account AWS says the role belongs to."""
    with CLIENT_LOCK:
        sts = session.client("sts", config=config)
    assumed_role_object = sts.assume_role(
        RoleArn=role_arn,
        RoleSessionName=session_name,
        **({"ExternalId": external_id} if external_id else {}),
    )
    credentials = assumed_role_object["Credentials"]
    # arn:<partition>:sts::<account>:assumed-role/<role>/<session>
    account_id = assumed_role_object["AssumedRoleUser"]["Arn"].split(":")[4]
    return _new_session(
        region,
        access_key_id=credentials["AccessKeyId"],
        secret_access_key=credentials["SecretAccessKey"],
        session_token=credentials["SessionToken"],
    ), account_id


class AccountListStore:
    """The answer of the last successful ListAccounts call of one rule host.

    The answer is only valid for the identity that listed the accounts: the hub account
    and the account list role. Other credentials may belong to another organization.
    """

    _KEY = "organization_accounts"

    def __init__(self, hostname: str) -> None:
        self._storage = Storage(AGENT, hostname)

    def read(self, lister: Sequence[str | None]) -> Sequence[Mapping[str, str]] | None:
        try:
            stored = json.loads(self._storage.read(self._KEY, "null"))
        except ValueError:
            return None
        if not isinstance(stored, dict) or stored.get("lister") != list(lister):
            return None
        accounts = stored.get("accounts")
        return accounts if isinstance(accounts, list) else None

    def write(self, lister: Sequence[str | None], accounts: Sequence[Mapping[str, str]]) -> None:
        self._storage.write(
            self._KEY,
            json.dumps(
                {
                    "lister": list(lister),
                    "accounts": [
                        {
                            key: account[key]
                            for key in ("Id", "Arn", "Name", "State", "Status")
                            if key in account
                        }
                        for account in accounts
                    ],
                }
            ),
        )


def _is_active(account: Mapping[str, str]) -> bool:
    # AWS replaces Status with State, which also knows PENDING_ACTIVATION and CLOSED.
    return account.get("State", account.get("Status")) == "ACTIVE"


def _is_management_account(account: Mapping[str, str]) -> bool:
    # arn:<partition>:organizations::<management account>:account/<org>/<account>
    # A listing stored before the ARN was kept has none, so no account is skipped then.
    return account.get("Arn", "").split(":")[4:5] == [account["Id"]]


@dataclass(frozen=True)
class AwsAccount:
    id: str
    session: boto3.session.Session
    # Only ListAccounts tells the name, so only the accounts of an organization have one.
    name: str | None = None


class AwsCredentials:
    """Owns the credentials for one agent run.

    One base session is built, and every region shares it. Credentials are therefore
    resolved once per run instead of once per region. That costs nothing with a static
    access key, but with the boto3 credential provider chain it is one provider lookup
    instead of N. A `credential_process` or IAM Roles Anywhere setup pays a subprocess or
    a signed HTTPS round trip for each of those lookups.

    The base session is pinned to the global service region. Clients override the region
    individually, so a shared session does not force a shared region. Keeping the base
    session in the configured global region also keeps the AssumeRole STS calls inside the
    partition being monitored, which is what us-gov-* and cn-* setups need.

    With spoke accounts, each account gets one more session from its role, also built
    once per run.
    """

    def __init__(
        self,
        hub: HubCredentials,
        global_service_region: str,
        client_config: botocore.config.Config | None,
        spokes: SpokeAccounts | None = None,
        account_list_store: AccountListStore | None = None,
    ) -> None:
        self._hub = hub
        self._spokes = spokes
        self._account_list_store = account_list_store
        self.account_listing_error: AwsAccessError | None = None
        self._global_service_region = global_service_region
        self._client_config = client_config
        self._session: boto3.session.Session | None = None
        self._account_id: str | None = None
        self._account_names: dict[str, str] = {}

    def session(self) -> boto3.session.Session:
        """The login (hub) session, built on first use and then reused.

        The sessions of spoke accounts come from open_account().
        """
        if self._session is None:
            self._session = _login_session(self._hub.login, self._global_service_region)
        return self._session

    def session_account_id(self) -> str:
        """The account of session(), the login's account.

        At most one STS call per run.
        """
        try:
            # The session is built inside the try on purpose. It does not resolve
            # credentials, but it does read the shared config, so a missing AWS_PROFILE or
            # an unparsable config file raises here rather than at the client call below.
            session = self.session()
            if (account_id := self._account_id) is None:
                with CLIENT_LOCK:
                    sts = session.client("sts", config=self._client_config)
                account_id = sts.get_caller_identity()["Account"]
                self._account_id = account_id
        except (botocore.exceptions.BotoCoreError, botocore.exceptions.ClientError, OSError) as e:
            # BotoCoreError covers most client-side failures, including most credential
            # ones. ClientError is not a BotoCoreError, so it stays listed.
            # OSError is a credential_process that cannot be started.
            raise AwsAccessError(describe_credential_failure(e))
        except ValueError, AttributeError:
            # botocore parses the output of a credential_process without wrapping these.
            # Its ValueErrors that are BotoCoreErrors, such as a bad region, end above.
            raise AwsAccessError(BAD_CREDENTIAL_PROCESS_OUTPUT)
        return account_id

    def monitored_account_ids(self) -> Sequence[str]:
        """The accounts this run monitors. Raises AwsAccessError if the hub login fails.

        If ListAccounts fails but an earlier listing is stored, its accounts are returned
        and account_listing_error tells why.
        """
        # Called also for spoke accounts, so that a broken login fails here, once.
        session_account_id = self.session_account_id()
        if self._spokes is None:
            return [session_account_id]
        accounts = self._spokes.accounts
        if isinstance(accounts, OwnAccount):
            return [session_account_id]
        if isinstance(accounts, Organization):
            return self._organization_account_ids(accounts, session_account_id)
        return accounts

    def _organization_account_ids(
        self, organization: Organization, session_account_id: str
    ) -> Sequence[str]:
        store = self._account_list_store
        lister = (session_account_id, organization.list_role_arn)
        try:
            accounts = self._list_accounts(organization)
        except AwsAccessError as error:
            if store is None or (stored := store.read(lister)) is None:
                raise
            self.account_listing_error = error
            accounts = stored
        else:
            if store is not None:
                store.write(lister, accounts)
        # open_account() gives each account its name from here.
        self._account_names = {
            account["Id"]: account["Name"] for account in accounts if account.get("Name")
        }
        return [
            account["Id"]
            for account in accounts
            if _is_active(account)
            and account["Id"] not in organization.excluded_ids
            and (organization.include_management_account or not _is_management_account(account))
        ]

    def _list_accounts(self, organization: Organization) -> Sequence[Mapping[str, str]]:
        try:
            session = self.session()
            if organization.list_role_arn is not None:
                session, _ = _assume_role(
                    session,
                    organization.list_role_arn,
                    organization.list_external_id,
                    self._hub.session_name,
                    self._global_service_region,
                    self._client_config,
                )
            with CLIENT_LOCK:
                client = session.client("organizations", config=self._client_config)
            return [*page["Accounts"] for page in client.get_paginator("list_accounts").paginate()]
        except Exception as e:
            raise AwsAccessError(
                f"Cannot list the accounts in the organization: {describe_credential_failure(e)}"
            )

    def open_account(self, account_id: str) -> AwsAccount:
        """One account of monitored_account_ids(), with the session to use for all its regions.

        A spoke role is assumed here, right before its account is monitored. Its
        credentials last one hour, which a long list of accounts could outlast if every
        role were assumed at the start of the run.
        """
        if self._spokes is None:
            return AwsAccount(account_id, self.session())
        return self._spoke_account(account_id, self._spokes)

    def _spoke_account(self, account_id: str, spokes: SpokeAccounts) -> AwsAccount:
        try:
            login = self.session()
            partition = login.get_partition_for_region(self._global_service_region)
            session, assumed_account_id = _assume_role(
                login,
                f"arn:{partition}:iam::{account_id}:role/{spokes.role_name}",
                spokes.external_id,
                self._hub.session_name,
                self._global_service_region,
                self._client_config,
            )
        except Exception as e:
            raise AwsAccessError(f"Account {account_id}: {describe_credential_failure(e)}")
        return AwsAccount(assumed_account_id, session, name=self._account_names.get(account_id))
