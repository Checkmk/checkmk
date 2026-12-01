#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""A map's vocabulary, and its flat wire shape as a plain mapping.

The ``Literal`` aliases below are the one definition of the map vocabulary:
the daemon's pydantic model (``cmk.maps.backend.schemas``) and the REST mirror
(``cmk.maps.rest_api.models.map``) both import them from here.

The ``TypedDict``s serve the GUI-side producers — the NagVis ``.cfg`` importer
and the built-in maps — which build a map as a plain mapping and used to pass it
around as ``dict[str, object]``. They cannot use the daemon's pydantic model
directly: ``cmk.maps.gui`` may not import ``cmk.maps.backend``, and the REST
mirror is out of reach too because ``cmk.maps.rest_api`` depends on
``cmk.maps.gui``, not the other way round. (The schemas themselves are
dependency-free pydantic, so promoting them to a layer all three may import
would remove this mapping entirely — a bigger move than an initial release
warrants.)

They are deliberately a subset: only what those producers actually write.
``test_map_payload_contract`` pins the key names, which keys are mandatory, and
every ``Literal`` domain against the daemon model, so a rename on either side
fails the build instead of silently producing a map the daemon rejects. Value
types and the daemon's numeric constraints are not pinned — a producer that can
emit an out-of-range number has to clamp it itself.
"""

from typing import Final, Literal, NotRequired, TypedDict

# Stable wire tokens — kept in English, never localised.
ObjectType = Literal[
    "host",
    "service",
    "hostgroup",
    "servicegroup",
    "dyngroup",
    "map",
    "image",
    "line",
    "textbox",
    "cmk_label",
    "graph",
    "aggregation",
    "grid",
]

LineStyle = Literal[
    "plain",
    "arrow_end",
    "arrow_start",
    "arrow_both",
    "arrow_inward",
    "dashed",
]

LinePerfdataLabel = Literal["none", "percent", "bandwidth", "both"]

# The objects with a monitoring state. A line can show any of them, since NagVis
# draws each of them as a line on request.
MonitoredObjectType = Literal[
    "host", "service", "hostgroup", "servicegroup", "dyngroup", "map", "aggregation"
]

DisplayMode = Literal["icon", "text", "gadget"]

GadgetType = Literal["gauge", "bar", "trafficlight", "value"]

LabelWeight = Literal["normal", "bold"]

LabelAlign = Literal["left", "right", "center", "justify"]

ClickAction = Literal["link", "none"]

RenderMode = Literal["default", "nagvis_classic"]

LabelVisibility = Literal["always", "never"]

BackgroundStyle = Literal["single", "zoom", "stretch", "tile"]

BackgroundPosition = Literal["top_left", "center"]


class MapLabel(TypedDict):
    """A map object's label. The daemon rejects a partial one, so all of
    ``show``/``x``/``y``/``size``/``color``/``background`` are required here."""

    show: bool
    x: int
    y: int
    size: int
    color: str
    background: str
    text: NotRequired[str | None]
    width: NotRequired[int | None]
    weight: NotRequired[LabelWeight]
    align: NotRequired[LabelAlign]


class MapDisplay(TypedDict):
    mode: DisplayMode
    image_size: NotRequired[int | None]
    gadget_type: NotRequired[GadgetType]
    gadget_metric: NotRequired[str | None]
    text_color: NotRequired[str | None]
    state_border: NotRequired[bool]
    state_background: NotRequired[bool]


MapViewType = Literal[
    "static",
    "geo",
    "radar",
    "flow",
    "foldertree",
    "presentation",
]

RadarFilter = Literal["hostgroup", "servicegroup", "all_hosts", "all_services"]

GridObjectType = Literal["host", "service"]
GridSort = Literal["name", "state"]
GridOrder = Literal["asc", "desc"]

# The daemon generates objects with this id prefix and never stores them.
AUTO_OBJECT_ID_PREFIX: Final = "auto:"

# A static map draws every member one by one, without virtual scrolling.
GRID_MEMBER_LIMIT: Final = 1000
GRID_OFFSET_MAX: Final = 10000
GRID_PER_ROW_MAX: Final = GRID_MEMBER_LIMIT
# Each grid queries its members on every update.
GRID_MAX_PER_MAP: Final = 10
# A member's id carries its grid's.
GRID_ID_PATTERN: Final = r"^[A-Za-z0-9_-]{1,64}$"

# Every state update resolves each of them.
MAP_OBJECTS_MAX: Final = 5000
PRESENTATION_ELEMENTS_MAX: Final = MAP_OBJECTS_MAX
FLOW_POSITIONS_MAX: Final = 10000
BUNDLE_HOSTS_MAX: Final = 1000
MAP_BUNDLE_HOSTS_MAX: Final = 10000
BUNDLE_PRECISION_MAX: Final = 8
FLOW_LAYERS_MIN: Final = -1
FLOW_LAYERS_MAX: Final = 20
FLOW_TOP_AFFECTED_HOSTS_MAX: Final = 1000
FLOW_SERVICES_PER_HOST_MAX: Final = 500
FOLDER_EXPAND_DEPTH_MAX: Final = 20
OBJECT_EXPAND_DEPTH_MAX: Final = 10
LINE_WIDTH_MIN: Final = 1
LINE_WIDTH_MAX: Final = 20
SLIDE_SIZE_MIN: Final = 320
SLIDE_SIZE_MAX: Final = 8192
STROKE_WIDTH_MAX: Final = 64
FONT_SIZE_MIN: Final = 4
FONT_SIZE_MAX: Final = 512
# A NagVis shape shows at the size of its file, a floor plan's included.
IMAGE_SIZE_MAX: Final = 4096
LINE_HEIGHT_MIN: Final = 0.5
LINE_HEIGHT_MAX: Final = 4
# Every page that lists the maps loads each stored one, and the daemon takes its
# signed config, a third larger in base64, in a request of at most 16 MiB.
MAP_CONFIG_MAX_BYTES: Final = 4 * 1024 * 1024

PresentationTheme = Literal["midnight", "paper", "ops", "aurora"]

PresentationObjectType = Literal["host", "service", "hostgroup", "servicegroup", "aggregation"]


class ElementDisplay(TypedDict, total=False):
    mode: DisplayMode
    gadget_type: GadgetType


class ElementLabel(TypedDict, total=False):
    """A presentation element's label — unlike :class:`MapLabel` it carries no
    position of its own (the element's geometry places it)."""

    show: bool
    text: str | None
    size: int
    weight: LabelWeight


class _ElementBase(TypedDict):
    id: str
    x: float
    y: float
    w: float
    h: float
    rotation: float
    z: int
    opacity: float
    locked: bool
    hidden: bool


class TextElement(_ElementBase):
    kind: Literal["text"]
    text: str
    font_size: float
    font_weight: LabelWeight
    font_style: Literal["normal", "italic"]
    text_align: LabelAlign
    line_height: float
    letter_spacing: float


class DataElement(_ElementBase):
    kind: Literal["data"]
    object_type: PresentationObjectType
    service_description: str | None
    auto_host: bool
    only_hard_states: bool
    display: ElementDisplay
    label: ElementLabel


PresentationElement = TextElement | DataElement


class StaticView(TypedDict):
    type: Literal["static"]


class GeoView(TypedDict):
    type: Literal["geo"]
    lat: float
    lng: float
    zoom: int
    tile_saturate: NotRequired[float]
    auto_source: NotRequired[Literal["all_hosts", "hostgroup", "servicegroup"]]
    auto_filter_value: NotRequired[str]


class RadarView(TypedDict):
    type: Literal["radar"]
    filter: RadarFilter
    filter_value: str
    object_filter: NotRequired[str | None]
    problems_only: NotRequired[bool]


class FlowView(TypedDict):
    type: Literal["flow"]
    root: NotRequired[str]
    child_layers: NotRequired[int]
    parent_layers: NotRequired[int]


class FolderTreeView(TypedDict):
    type: Literal["foldertree"]


class PresentationView(TypedDict):
    type: Literal["presentation"]
    width: int
    height: int
    theme: PresentationTheme
    elements: list[PresentationElement]


MapView = StaticView | GeoView | RadarView | FlowView | FolderTreeView | PresentationView


class MapObject(TypedDict):
    """One placed object. Everything past the identity and position is
    per-type, hence not required."""

    id: str
    type: ObjectType
    x: int
    y: int
    x2: NotRequired[int]
    y2: NotRequired[int]
    mid_x: NotRequired[int]
    mid_y: NotRequired[int]
    # Where the object sits on a geographic map, and where its line ends.
    lat: NotRequired[float]
    lng: NotRequired[float]
    lat2: NotRequired[float]
    lng2: NotRequired[float]
    # The ids of the objects a line's ends follow.
    start_ref: NotRequired[str]
    end_ref: NotRequired[str]
    z: NotRequired[int]
    label: NotRequired[MapLabel]
    display: NotRequired[MapDisplay]
    label_border: NotRequired[str]
    # Per-object connection; absent inherits the map's. NagVis' per-object
    # ``backend_id``: the daemon batches its state fetch per connection, so one
    # map can mix monitoring sources (two Checkmk sites, ...).
    connection_id: NotRequired[str | None]
    host_name: NotRequired[str | None]
    service_description: NotRequired[str | None]
    group_name: NotRequired[str | None]
    map_name: NotRequired[str | None]
    aggregation_id: NotRequired[str | None]
    object_types: NotRequired[Literal["host", "service"]]
    object_filter: NotRequired[str | None]
    only_hard_states: NotRequired[bool]
    recognize_services: NotRequired[bool]
    exclude_members: NotRequired[str | None]
    exclude_member_states: NotRequired[str | None]
    # A grid: the hosts or services its filter matches, laid out from x/y.
    grid_per_row: NotRequired[int]
    grid_offset_x: NotRequired[int]
    grid_offset_y: NotRequired[int]
    grid_sort: NotRequired[GridSort]
    grid_order: NotRequired[GridOrder]
    # A host or service: the grid it was pinned out of, which leaves it out.
    grid_id: NotRequired[str | None]
    label_maxlen: NotRequired[int | None]
    image_src: NotRequired[str | None]
    line_style: NotRequired[LineStyle]
    line_width: NotRequired[int]
    line_color: NotRequired[str | None]
    line_color_border: NotRequired[str]
    line_perfdata_label: NotRequired[LinePerfdataLabel]
    line_weather_color: NotRequired[bool]
    line_object_type: NotRequired[MonitoredObjectType | None]
    weathermap_metric: NotRequired[str]
    weathermap_metric_out: NotRequired[str]
    textbox_background: NotRequired[str]
    textbox_border: NotRequired[str]
    textbox_width: NotRequired[int]
    textbox_height: NotRequired[int]
    graph_url: NotRequired[str | None]
    graph_embed_type: NotRequired[Literal["img", "iframe"]]
    graph_width: NotRequired[int]
    graph_height: NotRequired[int]
    url: NotRequired[str]
    url_target: NotRequired[str]
    hover_url: NotRequired[str | None]


class MapPayload(TypedDict):
    name: str
    alias: str
    connection_id: str
    icon_size: int | None
    rotation_interval: int
    rotation_pools: NotRequired[list[str]]
    sort_order: int
    click_action: ClickAction
    render_mode: RenderMode
    default_z: int
    view: MapView
    objects: list[MapObject]
    hover_template: NotRequired[str | None]
    context_template: NotRequired[str | None]
    label_visibility: NotRequired[LabelVisibility | None]
    label_template: NotRequired[str | None]
    background_image: NotRequired[str | None]
    background_color: NotRequired[str]
    background_style: NotRequired[BackgroundStyle]
    background_position: NotRequired[BackgroundPosition]
    version: NotRequired[int]


class _MapFieldDefaults(TypedDict):
    """The map-level keys the daemon defaults; see :data:`MAP_FIELD_DEFAULTS`."""

    alias: str
    icon_size: int | None
    rotation_interval: int
    sort_order: int
    click_action: ClickAction
    render_mode: RenderMode
    default_z: int
    background_style: BackgroundStyle
    background_position: BackgroundPosition


class _ObjectFieldDefaults(TypedDict):
    """The object keys the daemon defaults; see :data:`OBJECT_FIELD_DEFAULTS`."""

    x: int
    y: int
    url_target: str


class _RadarViewFieldDefaults(TypedDict):
    """The radar view keys the daemon defaults; see :data:`RADAR_VIEW_FIELD_DEFAULTS`."""

    filter: RadarFilter
    filter_value: str


class _GridFieldDefaults(TypedDict):
    """The grid keys the daemon defaults; see :data:`GRID_FIELD_DEFAULTS`."""

    grid_per_row: int
    grid_offset_x: int
    grid_offset_y: int
    grid_sort: GridSort
    grid_order: GridOrder


# What the daemon assumes for a key left out. A producer that does not go
# through the SPA completes a map with these, as the REST API requires most of
# them; ``test_map_payload_contract`` pins them against the daemon model.
MAP_FIELD_DEFAULTS: Final[_MapFieldDefaults] = {
    "alias": "",
    "icon_size": None,
    "rotation_interval": 0,
    "sort_order": 0,
    "click_action": "link",
    "render_mode": "default",
    "default_z": 1,
    "background_style": "single",
    "background_position": "top_left",
}
OBJECT_FIELD_DEFAULTS: Final[_ObjectFieldDefaults] = {"x": 0, "y": 0, "url_target": "_blank"}
LABEL_FIELD_DEFAULTS: Final[MapLabel] = {
    "show": True,
    "x": 0,
    "y": 0,
    "size": 11,
    "color": "#ffffff",
    "background": "transparent",
}
DISPLAY_FIELD_DEFAULTS: Final[MapDisplay] = {"mode": "icon"}
RADAR_VIEW_FIELD_DEFAULTS: Final[_RadarViewFieldDefaults] = {
    "filter": "hostgroup",
    "filter_value": "",
}
# NagVis' dynmap defaults.
GRID_FIELD_DEFAULTS: Final[_GridFieldDefaults] = {
    "grid_per_row": 30,
    "grid_offset_x": 30,
    "grid_offset_y": 30,
    "grid_sort": "name",
    "grid_order": "asc",
}
