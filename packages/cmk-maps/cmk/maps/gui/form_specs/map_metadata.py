#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""FormSpec for the metadata subset of a map.

Covers the fields the Pilot vendor renders cleanly: alias, connection,
icon-size override, rotation, templates, click action and visibility.

Type-specific view geometry (geo map lat/lng/zoom, flow root, radar
filter) plus background image stay in the existing custom Vue surface
because they need live previews / pickers FormSpec doesn't ship.
"""

from collections import Counter
from collections.abc import Sequence

from cmk.maps.gui.form_specs import MapsDictGroup
from cmk.maps.shared.map_name import MAP_NAME_MAX_LENGTH, MAP_NAME_PATTERN
from cmk.maps.shared.validators import MAX_ROTATION_POOLS, POOL_INTERVAL
from cmk.rulesets.v1 import Help, Label, Message, Title
from cmk.rulesets.v1.form_specs import (
    BooleanChoice,
    CascadingSingleChoice,
    CascadingSingleChoiceElement,
    DefaultValue,
    DictElement,
    Dictionary,
    FieldSize,
    FixedValue,
    InputHint,
    Integer,
    List,
    SingleChoice,
    SingleChoiceElement,
    String,
)
from cmk.rulesets.v1.form_specs.validators import (
    LengthInRange,
    MatchRegex,
    NumberInRange,
    ValidationError,
)

_IDENTIFICATION = MapsDictGroup(
    title=Title("Identification"),
    help_text=Help("Display name and the monitoring connection this map pulls data from."),
)
_BEHAVIOR = MapsDictGroup(
    title=Title("Behavior"),
    help_text=Help("How the map appears in the rotation and reacts to clicks."),
)
_DISPLAY = MapsDictGroup(
    title=Title("Display defaults"),
    help_text=Help("Per-map overrides of the global object defaults."),
)
_TEMPLATES = MapsDictGroup(
    title=Title("Templates"),
    help_text=Help(
        "Per-map overrides for the global hover / context-menu fallback. "
        "Placeholders: {{name}}, {{state}}, {{output}}, {{host}}, {{service}}, "
        "and {{labels}} or {{label:KEY}} for the host and service labels from "
        "Checkmk."
    ),
)


def _check_for_duplicate_pools(pools: Sequence[str]) -> None:
    if any(count > 1 for count in Counter(pools).values()):
        raise ValidationError(Message("Each rotation pool can be listed only once."))


def _connection_form(
    choices: Sequence[tuple[str, str]] | None,
) -> SingleChoice | String:
    # Empty list keeps the form editable on fresh installs that have no
    # connections registered yet — falls back to free-text so the operator
    # can still type the ID they're about to create.
    if not choices:
        return String(
            title=Title("Connection"),
            help_text=Help(
                "Connection ID this map pulls monitoring data from. "
                "Individual objects can override this."
            ),
            prefill=InputHint("live_1"),
            field_size=FieldSize.LARGE,
        )
    return SingleChoice(
        title=Title("Connection"),
        help_text=Help(
            "Monitoring connection this map pulls data from. Individual objects can override this."
        ),
        elements=[
            SingleChoiceElement(
                name=cid,
                title=Title(label or cid),  # astrein: disable=localization
            )
            for cid, label in choices
        ],
    )


def map_metadata_spec(
    connection_choices: Sequence[tuple[str, str]] | None = None,
) -> Dictionary:
    return Dictionary(
        title=Title("Map settings"),
        help_text=Help(
            "Metadata that applies to the whole map. Type-specific "
            "view geometry and the background image stay in the custom "
            "editor."
        ),
        elements={
            "alias": DictElement(
                required=True,
                group=_IDENTIFICATION,
                parameter_form=String(
                    title=Title("Display name"),
                    help_text=Help(
                        "Shown on map cards and in the header. Leave blank to "
                        "fall back to the technical name."
                    ),
                    field_size=FieldSize.LARGE,
                ),
            ),
            "connection_id": DictElement(
                required=True,
                group=_IDENTIFICATION,
                parameter_form=_connection_form(connection_choices),
            ),
            "icon_size": DictElement(
                group=_DISPLAY,
                parameter_form=Integer(
                    title=Title("Icon size override"),
                    help_text=Help(
                        "Leave the field disabled to inherit the global Icon "
                        "defaults. Individual objects on the map can still "
                        "override this."
                    ),
                    unit_symbol="px",
                    prefill=DefaultValue(30),
                ),
            ),
            "label_visibility": DictElement(
                group=_DISPLAY,
                parameter_form=SingleChoice(
                    title=Title("Label visibility"),
                    help_text=Help(
                        "Shows or hides the label of every object on this map that "
                        "shows a state; decorations keep their own setting. If not "
                        "set, the global setting applies, and without one each object "
                        "decides."
                    ),
                    elements=[
                        SingleChoiceElement(
                            name="always", title=Title("Show on every object with a state")
                        ),
                        SingleChoiceElement(
                            name="never", title=Title("Hide on every object with a state")
                        ),
                    ],
                    prefill=DefaultValue("always"),
                ),
            ),
            "default_z": DictElement(
                required=True,
                group=_DISPLAY,
                parameter_form=Integer(
                    title=Title("Default layer (z)"),
                    help_text=Help(
                        "Layer for objects that have no explicit z value. Higher "
                        "numbers render on top. Lets unset objects share a sensible "
                        "layer instead of all collapsing into the background."
                    ),
                    prefill=DefaultValue(1),
                    custom_validate=(NumberInRange(min_value=0),),
                ),
            ),
            "render_mode": DictElement(
                required=True,
                group=_DISPLAY,
                parameter_form=SingleChoice(
                    title=Title("Rendering style"),
                    help_text=Help(
                        "Maps renders objects centered on their coordinates, "
                        "but hangs a text box on a geo map by its top-left "
                        "corner. NagVis-classic places them as NagVis does, in "
                        "the same look: on a static map anchored top-left, with "
                        "labels at their own offset and the background at its "
                        "own size; on a geo map with text boxes centered. It is "
                        "selected automatically for a map imported from NagVis."
                    ),
                    elements=[
                        SingleChoiceElement(name="default", title=Title("Maps (default)")),
                        SingleChoiceElement(name="nagvis_classic", title=Title("NagVis-classic")),
                    ],
                    prefill=DefaultValue("default"),
                ),
            ),
            "rotation_interval": DictElement(
                required=True,
                group=_BEHAVIOR,
                # Modeled as CascadingSingleChoice so the default is a branch
                # instead of the magic value 0; the API endpoint
                # (and the host modal) flattens it back to the on-wire int.
                parameter_form=CascadingSingleChoice(
                    title=Title("Time in rotation pools"),
                    help_text=Help(
                        "How long this map is shown when one of its rotation pools "
                        "rotates, before the next map of the pool. By default %(seconds)s "
                        "seconds, as in NagVis. A map rotates only in a rotation pool."
                    )
                    % {"seconds": str(POOL_INTERVAL)},
                    prefill=DefaultValue("default"),
                    elements=[
                        CascadingSingleChoiceElement(
                            name="default",
                            title=Title("Default (%(seconds)s seconds)")
                            % {"seconds": str(POOL_INTERVAL)},
                            parameter_form=FixedValue(value=None),
                        ),
                        CascadingSingleChoiceElement(
                            name="own",
                            title=Title("Own time"),
                            parameter_form=Integer(
                                title=Title("Interval"),
                                unit_symbol="s",
                                prefill=DefaultValue(30),
                                custom_validate=(NumberInRange(min_value=1),),
                            ),
                        ),
                    ],
                ),
            ),
            "rotation_pools": DictElement(
                required=True,
                group=_BEHAVIOR,
                parameter_form=List(
                    title=Title("Rotation pools"),
                    help_text=Help(
                        "The rotation pools this map takes part in, as in NagVis. "
                        "A map opened with the URL parameter rotation set to a pool name "
                        "rotates through the maps of that pool in the order of the maps "
                        "list, each for its time in rotation pools."
                    ),
                    element_template=String(
                        title=Title("Pool"),
                        custom_validate=(
                            LengthInRange(max_value=MAP_NAME_MAX_LENGTH),
                            MatchRegex(
                                regex=MAP_NAME_PATTERN,
                                error_msg=Message(
                                    "Use letters, digits, underscores and hyphens only."
                                ),
                            ),
                        ),
                    ),
                    add_element_label=Label("Add pool"),
                    editable_order=False,
                    custom_validate=(
                        LengthInRange(max_value=MAX_ROTATION_POOLS),
                        _check_for_duplicate_pools,
                    ),
                ),
            ),
            "click_action": DictElement(
                required=True,
                group=_BEHAVIOR,
                parameter_form=BooleanChoice(
                    title=Title("Interactive"),
                    label=Label("Clicks open object details or follow links"),
                    help_text=Help(
                        "Turn off for read-only lobby / TV displays where clicks "
                        "should do nothing. When on (default), clicks open the "
                        "details slide-in, follow an object URL, or navigate to "
                        "a linked sub-map."
                    ),
                    prefill=DefaultValue(True),
                ),
            ),
            "hover_template": DictElement(
                group=_TEMPLATES,
                parameter_form=String(
                    title=Title("Hover template"),
                    help_text=Help(
                        "Leave unchecked to inherit the global Hover template "
                        "(Settings → Object defaults). When enabled, overrides "
                        "the global default for this map only. "
                        "Placeholders: {{name}}, {{state}}, {{output}}, "
                        "{{host}}, {{service}}, and {{labels}} or {{label:KEY}} "
                        "for the host and service labels from Checkmk. "
                        "Example: '{{name}}: {{state}}' renders as 'db-prod-01: CRIT'."
                    ),
                    prefill=InputHint("e.g. {{name}} is {{state}}"),
                    field_size=FieldSize.LARGE,
                ),
            ),
            "label_template": DictElement(
                group=_TEMPLATES,
                parameter_form=String(
                    title=Title("Label template"),
                    help_text=Help(
                        "The label of every object without a label text of its "
                        "own. Unchecked, the global template applies. Same "
                        "placeholders as the hover template."
                    ),
                    prefill=InputHint("e.g. {{name}} ({{alias}})"),
                    field_size=FieldSize.LARGE,
                ),
            ),
            "context_template": DictElement(
                group=_TEMPLATES,
                parameter_form=String(
                    title=Title("Context template"),
                    help_text=Help(
                        "Leave unchecked to inherit the global Context template "
                        "(Settings → Object defaults). When enabled, overrides "
                        "the global default for this map only. Same "
                        "placeholders as the hover template. "
                        "Example: 'Service {{service}} on {{host}}' renders as "
                        "'Service HTTP on web-srv-01'."
                    ),
                    prefill=InputHint("e.g. {{name}} is {{state}}"),
                    field_size=FieldSize.LARGE,
                ),
            ),
        },
    )


_TOPOLOGY = MapsDictGroup(
    title=Title("Hosts & Layer"),
    help_text=Help(
        "Which hosts this flow map shows, how they are arranged, and how "
        "many services are drawn per host."
    ),
)


def flow_view_spec() -> Dictionary:
    """FormSpec for the per-map fields of :class:`schemas.map.FlowView`.

    Mirrors the field ranges declared on the Pydantic model so the
    serialized schema and the on-wire validation can't drift.
    Every field is optional — unchecked means "use the global default".
    """
    return Dictionary(
        title=Title("Hosts & Layer"),
        elements={
            "host_layout": DictElement(
                required=True,
                group=_TOPOLOGY,
                parameter_form=SingleChoice(
                    title=Title("Host layout"),
                    help_text=Help(
                        "How the hosts are arranged. Tree runs from each site to "
                        "the right, shows hosts with problems first and collapses "
                        "large groups into one node. Network draws every host, "
                        "placed by its links to its parents, as OrbVis did. A map "
                        "without parent relations looks the same in both."
                    ),
                    elements=[
                        SingleChoiceElement(name="tree", title=Title("Tree")),
                        SingleChoiceElement(name="network", title=Title("Network")),
                    ],
                    prefill=DefaultValue("tree"),
                ),
            ),
            "root": DictElement(
                group=_TOPOLOGY,
                parameter_form=String(
                    title=Title("Root host"),
                    help_text=Help(
                        "Host the topology is anchored on. Leave unchecked "
                        "to render the full topology."
                    ),
                    prefill=InputHint("Choose root host…"),
                    field_size=FieldSize.LARGE,
                ),
            ),
            "child_layers": DictElement(
                group=_TOPOLOGY,
                parameter_form=Integer(
                    title=Title("Child layers"),
                    help_text=Help(
                        "Hops downward from the root. -1 means unlimited "
                        "(default), 0–20 otherwise. Leave unchecked to "
                        "inherit the global default."
                    ),
                    unit_symbol="layers",
                    prefill=DefaultValue(-1),
                    custom_validate=(NumberInRange(min_value=-1, max_value=20),),
                ),
            ),
            "parent_layers": DictElement(
                group=_TOPOLOGY,
                parameter_form=Integer(
                    title=Title("Parent layers"),
                    help_text=Help(
                        "Hops upward from the root. -1 means unlimited, "
                        "0 means none (default), max 20. Leave unchecked "
                        "to inherit the global default."
                    ),
                    unit_symbol="layers",
                    prefill=DefaultValue(0),
                    custom_validate=(NumberInRange(min_value=-1, max_value=20),),
                ),
            ),
            "top_affected_hosts": DictElement(
                group=_TOPOLOGY,
                parameter_form=Integer(
                    title=Title("Hosts with service detail"),
                    help_text=Help(
                        "How many top-affected hosts get service detail "
                        "(0–1000). Leave unchecked to inherit the global "
                        "default (25)."
                    ),
                    unit_symbol="hosts",
                    prefill=DefaultValue(25),
                    custom_validate=(NumberInRange(min_value=0, max_value=1000),),
                ),
            ),
            "max_services_per_host": DictElement(
                group=_TOPOLOGY,
                parameter_form=Integer(
                    title=Title("Services per host"),
                    help_text=Help(
                        "Maximum services rendered per host (0–500). "
                        "Leave unchecked to inherit the global default (50)."
                    ),
                    unit_symbol="services",
                    prefill=DefaultValue(50),
                    custom_validate=(NumberInRange(min_value=0, max_value=500),),
                ),
            ),
        },
    )
