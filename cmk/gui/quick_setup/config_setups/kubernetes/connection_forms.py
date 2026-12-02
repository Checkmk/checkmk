#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import ipaddress
import re
from collections.abc import Callable, Sequence
from dataclasses import replace
from urllib.parse import urlsplit

from cmk.ccc.hostaddress import HostName
from cmk.gui.form_specs.unstable import TwoColumnDictionary
from cmk.gui.form_specs.unstable.validators import HostAddress, validate_ip_network
from cmk.gui.watolib.form_spec_generators import create_full_path_folder_choice
from cmk.rulesets.v1 import Help, Message, Title
from cmk.rulesets.v1.form_specs import (
    CascadingSingleChoice,
    CascadingSingleChoiceElement,
    DefaultValue,
    DictElement,
    Dictionary,
    FixedValue,
    Integer,
    List,
    String,
    validators,
)


def host_configuration(folder_choices: Callable[[], Sequence[tuple[str, str]]]) -> Dictionary:
    return TwoColumnDictionary(
        elements={
            "host_name_source": DictElement(
                required=True,
                parameter_form=CascadingSingleChoice(
                    title=Title("Checkmk host name"),
                    prefill=DefaultValue("cluster_name"),
                    help_text=Help(
                        "For a new setup, use the cluster name. When migrating, record the old "
                        "source host name and delete that host before running this setup, then "
                        "enter it as an explicit host name to retain monitoring history."
                    ),
                    elements=[
                        CascadingSingleChoiceElement(
                            name="cluster_name",
                            title=Title("Use the cluster name as the host name"),
                            parameter_form=FixedValue(value=None),
                        ),
                        CascadingSingleChoiceElement(
                            name="explicit",
                            title=Title("Use an explicit host name"),
                            parameter_form=String(
                                title=Title("Explicit host name"),
                                custom_validate=(
                                    validators.LengthInRange(min_value=1, max_value=240),
                                    validators.MatchRegex(
                                        regex=HostName.REGEX_HOST_NAME,
                                        error_msg=Message(
                                            "Use only letters, numbers, dots, hyphens and underscores, "
                                            "starting with a letter, number or underscore."
                                        ),
                                    ),
                                ),
                            ),
                        ),
                    ],
                ),
            ),
            "host_path": DictElement(
                required=True,
                parameter_form=create_full_path_folder_choice(
                    title=Title("Folder"),
                    allow_new_folder_creation=False,
                    folder_choices=folder_choices,
                    help_text=Help(
                        "Select the folder for the source host. Create a new folder first if needed."
                    ),
                ),
            ),
        }
    )


def connection_configuration(
    *, receiver_host: str, shared_secret: str, push_supported: bool = True
) -> CascadingSingleChoice:
    """Keep generated defaults in form state, without displaying the shared secret as a field."""
    spec = CascadingSingleChoice(
        title=Title("How should the Kubernetes agent connect to Checkmk?"),
        prefill=DefaultValue("push" if push_supported else "pull"),
        help_text=None if push_supported else Help("This Checkmk edition supports pull mode only."),
        elements=[
            CascadingSingleChoiceElement(
                name="push",
                title=Title("Push mode"),
                parameter_form=Dictionary(
                    elements={
                        "receiver_host": DictElement(
                            required=True,
                            render_only=True,
                            parameter_form=String(
                                prefill=DefaultValue(receiver_host),
                            ),
                        ),
                        "receiver_host_override": DictElement(
                            parameter_form=String(
                                title=Title("Override push receiver host name"),
                                custom_validate=(HostAddress(),),
                                help_text=Help(
                                    "Enter the host name or IP address reachable from the cluster, without a scheme or port."
                                ),
                            )
                        ),
                    }
                ),
            ),
            CascadingSingleChoiceElement(
                name="pull",
                title=Title("Pull mode"),
                parameter_form=Dictionary(
                    elements={
                        "shared_secret": DictElement(
                            required=True,
                            render_only=True,
                            parameter_form=String(
                                prefill=DefaultValue(shared_secret),
                                custom_validate=(validators.LengthInRange(min_value=1),),
                            ),
                        ),
                        "service_exposure": DictElement(
                            required=True,
                            parameter_form=_service_exposure(),
                        ),
                    }
                ),
            ),
        ],
    )
    return replace(
        spec,
        elements=[element for element in spec.elements if push_supported or element.name == "pull"],
    )


def _service_exposure() -> CascadingSingleChoice:
    return CascadingSingleChoice(
        title=Title("Pull service exposure"),
        prefill=DefaultValue("node_port"),
        elements=[
            CascadingSingleChoiceElement(
                name="node_port",
                title=Title("NodePort"),
                parameter_form=Dictionary(
                    elements={
                        "port": DictElement(
                            required=True,
                            parameter_form=Integer(
                                title=Title("NodePort"),
                                prefill=DefaultValue(30050),
                                custom_validate=(
                                    validators.NumberInRange(min_value=30000, max_value=32767),
                                ),
                            ),
                        ),
                        "tls_secret_name": _pod_tls_secret(),
                    }
                ),
            ),
            CascadingSingleChoiceElement(
                name="load_balancer",
                title=Title("LoadBalancer"),
                parameter_form=Dictionary(
                    elements={
                        "source_ranges": DictElement(
                            parameter_form=List(
                                title=Title("Allowed source ranges"),
                                help_text=Help(
                                    "Restrict access to the load balancer to these networks, "
                                    "for example the address of the Checkmk site as 192.0.2.10/32. "
                                    "Without this, every client that can reach the load balancer can "
                                    "reach the pull endpoint."
                                ),
                                element_template=String(custom_validate=(_validate_cidr,)),
                                custom_validate=(validators.LengthInRange(min_value=1),),
                            ),
                        ),
                        "tls_secret_name": _pod_tls_secret(),
                    }
                ),
            ),
            CascadingSingleChoiceElement(
                name="cluster_ip",
                title=Title("ClusterIP Service only"),
                parameter_form=Dictionary(
                    help_text=Help(
                        "Deploy only a ClusterIP Service and make it reachable from Checkmk yourself, "
                        "for example with the Gateway API or an OpenShift Route."
                    ),
                    elements={"tls_secret_name": _pod_tls_secret()},
                ),
            ),
            CascadingSingleChoiceElement(
                name="ingress",
                title=Title("Ingress"),
                parameter_form=Dictionary(
                    help_text=Help(
                        "Requires an installed Ingress controller. Add controller-specific "
                        "annotations to values.yaml if needed."
                    ),
                    elements={
                        "host": DictElement(
                            required=True,
                            parameter_form=String(
                                title=Title("Host name"),
                                custom_validate=(_validate_ingress_host,),
                            ),
                        ),
                        "class_name": DictElement(
                            parameter_form=String(
                                title=Title("Ingress class"),
                                custom_validate=(validators.LengthInRange(min_value=1),),
                                help_text=Help(
                                    "Without this, the cluster's default IngressClass is used."
                                ),
                            ),
                        ),
                        "tls_secret_name": DictElement(
                            parameter_form=String(
                                title=Title("Existing TLS Secret"),
                                custom_validate=(validators.LengthInRange(min_value=1),),
                                help_text=Help(
                                    "A Secret in the deployment namespace containing tls.crt and "
                                    "tls.key for the host name. TLS terminates at the Ingress "
                                    "controller. Without this, the Ingress serves HTTP."
                                ),
                            ),
                        ),
                    },
                ),
            ),
        ],
    )


def _validate_ingress_host(value: str) -> None:
    # Kubernetes rejects IP addresses, upper case letters and trailing dots in Ingress hosts.
    try:
        ipaddress.ip_address(value)
        is_ip_address = True
    except ValueError:
        is_ip_address = False
    if (
        is_ip_address
        or len(value) > 253
        or any(len(label) > 63 for label in value.split("."))
        or not re.fullmatch(
            r"[a-z0-9]([-a-z0-9]*[a-z0-9])?(\.[a-z0-9]([-a-z0-9]*[a-z0-9])?)*", value
        )
    ):
        raise validators.ValidationError(
            Message("Enter a lowercase DNS name, for example checkmk-agent.example.com.")
        )


def _pod_tls_secret() -> DictElement[str]:
    return DictElement(
        parameter_form=String(
            title=Title("Existing TLS Secret"),
            custom_validate=(validators.LengthInRange(min_value=1),),
            help_text=Help(
                "A Secret in the deployment namespace containing tls.crt and tls.key. "
                "Its certificate must cover the host name used by Checkmk. Without this, "
                "the pull endpoint serves HTTP: use a trusted network or external TLS termination."
            ),
        )
    )


def _validate_cidr(value: str) -> None:
    # Kubernetes rejects bare addresses in loadBalancerSourceRanges.
    if "/" not in value:
        raise validators.ValidationError(
            Message("Enter a network in CIDR notation, for example 192.0.2.10/32.")
        )
    validate_ip_network(value)


def _validate_pull_base_url(value: str) -> None:
    validators.Url(protocols=[validators.UrlProtocol.HTTP, validators.UrlProtocol.HTTPS])(value)
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        raise validators.ValidationError(Message("Enter a valid pull mode base URL.")) from None
    if (
        not parts.hostname
        or parts.username is not None
        or "?" in value
        or "#" in value
        or any(character.isspace() for character in value)
        or port == 0
    ):
        raise validators.ValidationError(
            Message("Enter a base URL without credentials, whitespace, a query or a fragment.")
        )
    if parts.path.rstrip("/").endswith("/pull/sections"):
        raise validators.ValidationError(
            Message("Remove /pull/sections from the URL; Checkmk appends it automatically.")
        )


def pull_url_configuration() -> Dictionary:
    return TwoColumnDictionary(
        elements={
            "base_url": DictElement(
                required=True,
                parameter_form=String(
                    title=Title("Pull mode base URL"),
                    custom_validate=(
                        validators.LengthInRange(min_value=1),
                        _validate_pull_base_url,
                    ),
                    help_text=Help(
                        "After deploying the agent, enter its URL as reachable from the monitoring site. "
                        "Checkmk appends /pull/sections automatically. For a private CA, add the CA to "
                        "Trusted certificate authorities for SSL in global settings."
                    ),
                ),
            ),
        }
    )
