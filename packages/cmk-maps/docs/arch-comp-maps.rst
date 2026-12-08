====================
Checkmk Maps (maps)
====================

Introduction and goals
======================

Checkmk Maps shows live monitoring state on maps that users draw themselves:
static maps with a background image, geo maps, radar views, flow/topology
graphs, folder trees and full-screen presentations. A map is a set of
*objects* (among others hosts, services, host and service groups, dynamic
groups, BI aggregations, links to other maps, lines, text boxes, images and
embedded graphs), each drawn with the state Checkmk currently knows for it.

Maps is split into five parts. The Python code lives in one package,
``packages/cmk-maps``; the browser application ships inside the regular
``cmk-frontend-vue`` bundle.

.. list-table::
   :header-rows: 1
   :widths: 25 75

   * - Part
     - What it does
   * - **Maps SPA**
     - The Vue application the user sees. It is shipped as the ``cmk-maps``
       web component inside ``cmk-frontend-vue`` (source:
       ``packages/cmk-frontend-vue/src/maps``) and mounted by the GUI page
       ``maps.py``.
   * - **GUI integration** (``cmk.maps.gui``)
     - Everything that needs Checkmk's application logic: storing maps,
       permissions, the settings page, monitoring commands, BI, metric
       display, image uploads, and telling the daemon who may see which map.
   * - **REST API** (``cmk.maps.rest_api``)
     - The HTTP endpoints the SPA uses to talk to the GUI integration: a public
       ``map`` family (create, read, update, delete maps) and an internal family
       for everything else.
   * - **Maps daemon** (``cmk.maps.backend``)
     - A FastAPI process inside the site. It fetches live states from
       Livestatus and streams them to the browsers that show a map. It has no
       write access to monitoring and imports no GUI code.
   * - **Shared layer** (``cmk.maps.shared``)
     - Plain Python both the GUI and the daemon import: the map-config signature,
       config-variable names, URL/colour/asset validators, the map vocabulary
       with its defaults and the shims for earlier spellings, row extractors,
       state and severity tables, the geo resolver, the Livestatus filter
       allow-list and the perf-data parser.

Who should read what
--------------------

* For an overview, read this introduction, `Overview`_ and `Opening a map`_.
* Developers find the internal structure under `Architecture`_ and the
  interfaces with every endpoint under `Interfaces`_.
* Security reviews and penetration tests start with `Security concept`_. It
  lists the actors, trust boundaries, authentication, permissions, stored data, limits
  and the anonymous surface.

Glossary
--------

Map
  A Checkmk *pagetype* instance of type ``map``, stored per user like graph
  collections or dashboards. It has an owner, a name, a title, a visibility
  (private, published to all, to contact groups or to sites) and a
  specification (objects, view type, templates, …).
Built-in map
  One of five maps shipped in code (``all_hosts``, ``service_problems``,
  ``infrastructure``, ``monitoring_folders``, ``noc_wall``). Owner is the
  empty built-in user.
Session
  The normal Checkmk GUI login (session cookie ``auth_<site>``). The browser
  sends it with every call, to the GUI, the REST API and the daemon.
AuthUser
  The Livestatus header that makes Livestatus return only the hosts and
  services the named user is a contact for. It is the security boundary for
  monitoring data.
Connection
  A Livestatus endpoint the daemon queries: by default the local site (which
  also reaches all remote sites in a distributed setup), optionally further
  Livestatus endpoints configured in the Maps settings.
SSE
  Server-sent events: one long-lived HTTP response per browser tab over which
  the daemon pushes state changes.

Requirements overview
---------------------

* Live state for hundreds of objects per map, faster than a check interval.
  All viewers of a map share one poll loop; states arrive over SSE.
* Checkmk's security model must hold: role permissions, per-user
  contact-group visibility of hosts and services, and the publish permissions
  of pagetypes.
* Maps behave like other Checkmk pagetypes: per-user storage, built-in maps,
  publishing, and replication with Activate Changes.
* Boards of the earlier OrbVis extension must survive an update (see
  `Update from OrbVis`_).

Architecture
============

Overview
--------

The browser talks to three applications behind the site Apache: the GUI page
``maps.py``, the Checkmk REST API, and the Maps daemon; it also fetches static
images from the site and map tiles directly from the configured tile servers.
The GUI decides *who may see which map*; the daemon only delivers *live
states*, and Livestatus filters them per user (users with ``general.see_all``
see everything). The daemon asks the GUI of its site, over the loopback with the
site-internal secret, who is behind a session and which map a name means for
that user. The GUI never calls the daemon. Besides that, they share the
site-internal secret, with which the GUI signs map configs and the daemon
verifies them, and the files under ``etc/check_mk/maps.d/``, which the GUI
writes and the daemon reads.

.. uml::

    actor "User" as user
    [Browser\n(cmk-maps web component)] as spa
    [Site Apache] as apache
    [GUI pages\nmaps.py, maps_settings.py] as pages
    [REST API\n(cmk.maps.rest_api)] as rest
    [GUI integration\n(cmk.maps.gui)] as gui
    [Maps daemon\n(cmk.maps.backend)] as daemon
    () "unix socket\ntmp/run/maps.sock" as sock
    [Livestatus] as livestatus
    [cmk.bi] as bi
    folder "var/check_mk/web/<user>/\nuser_maps.mk" as mapstore
    folder "var/maps/images\nvar/maps/backgrounds" as files
    folder "etc/check_mk/maps.d/" as mapsd
    file "etc/site_internal.secret" as secret

    user --> spa
    spa ..> apache
    apache ..> pages : check_mk/maps.py\n(session)
    apache ..> rest : check_mk/api/{internal,unstable}/…\n(session)
    apache ..> sock : check_mk/maps/api/…\n(session)
    apache ..> files : check_mk/maps/{images,backgrounds}\n(static, no login)
    pages ..> gui
    rest ..> gui : data providers
    sock - daemon
    gui ..> mapstore : read/write maps
    gui ..> files : uploads
    gui ..> mapsd : settings, folder\npermissions, site specs
    gui ..> secret : sign map configs
    gui ..> livestatus : commands, lookups\n(sites.live())
    gui ..> bi : BIManager
    daemon ..> secret : verify,\nauthenticate to the GUI
    daemon ..> rest : identify session,\nresolve map access
    daemon ..> mapsd : read
    daemon ..> livestatus : AuthUser per query\n(none for see_all users)

Composition root
----------------

Maps plugs into the GUI as a ``GuiFeaturePlugin`` (``feature_plugin_maps`` in
``cmk.maps.registration``). ``cmk.gui.main_modules`` lists the module name
``cmk.maps.registration`` for each edition in ``_FEATURE_PLUGIN_MODULES`` and
hands it the registries it asks for. The editions' ``registration.py`` do not
call into Maps.

The OpenAPI spec generator is the one place in ``cmk.gui`` that imports Maps
directly: the edition modules under ``cmk/gui/openapi/spec/editions/`` register
the Maps permissions, ``MapPage`` and both endpoint families, so that the
generated spec contains them.

``cmk.maps.registration`` is also the only module of the package that
registers both halves of the feature, the GUI integration and the REST
endpoints. That is why it sits next to them rather than inside either: the REST
endpoints use the GUI integration, but ``cmk.maps.gui`` may not import
``cmk.maps.rest_api``.

Module layers
-------------

The six top-level modules of the package are separate components in
``module_layers.toml``, so the layering is enforced by a check rather than by
convention (abridged, the file is authoritative):

=========================  =====================================================
Component                  May import
=========================  =====================================================
``cmk.maps.shared``        ``cmk.ccc``, ``cmk.utils``. Kept minimal so that both
                           a GUI request and the daemon process can load it
                           (the code currently uses the standard library only)
``cmk.maps.backend``       ``cmk.ccc``, the Livestatus client, ``cmk.trace``,
                           ``cmk.crash``, ``cmk.utils``, ``cmk.maps.shared``
                           (and still ``cmk.bi``, which it no longer imports).
                           **No** ``cmk.gui``
``cmk.maps.gui``           ``cmk.gui`` internals, the Livestatus client,
                           ``cmk.bi``, the graphing engine, the plug-in APIs,
                           ``cmk.maps.shared``
``cmk.maps.rest_api``      ``cmk.gui`` (``openapi`` framework), ``cmk.maps.gui``,
                           ``cmk.maps.shared``
``cmk.maps.registration``  ``cmk.gui_plugins.internal``, ``cmk.maps.gui``,
                           ``cmk.maps.rest_api``
``cmk.maps.migration``     ``cmk.gui`` internals, ``cmk.maps.gui``,
                           ``cmk.maps.rest_api``, ``cmk.maps.shared``. Nothing
                           of the package imports it
=========================  =====================================================

That ``cmk.maps.gui`` imports ``cmk.gui`` internals is not an exception granted
to Maps: there is no clean public ``cmk.gui`` API.

Division of responsibility
--------------------------

The rule is simple: the **daemon owns data access and fan-out**, the **GUI owns
application semantics**. Anything that needs Checkmk's registries, the user's
permissions or the configuration lives in ``cmk.maps.gui`` and is reached over
the GUI session, as ordinary Checkmk REST endpoints.

* **Map CRUD** is the public ``map`` family (``APIVersion.UNSTABLE``, doc group
  *Monitoring*), so maps can be provisioned and version-controlled like any
  other Checkmk object. It applies the pagetype permission model (own, foreign,
  built-in) and ETag concurrency control.
* **Everything else the SPA asks Checkmk for** is the internal family
  (``APIVersion.INTERNAL``, doc group *Checkmk Internal*). It is not public API
  because its shapes follow what the SPA renders.
* **Metric display** (Perf-O-Meter, units, titles, graph groups) is computed
  with ``cmk.gui.graphing``, the same pipeline the monitoring views use. The SPA
  sends the raw ``perf_data`` and ``check_command`` it already has from the
  state stream.
* **BI aggregations** are resolved in the GUI with Checkmk's own
  ``cmk.gui.bi.bi_manager.BIManager``. The daemon does not touch BI; it skips
  ``aggregation`` objects in the state stream.
* **Monitoring commands** run in the GUI, never in the daemon. The daemon has
  no write path into monitoring.

Consequently the daemon needs no ``cmk.gui`` imports and holds no user
database, no map store and no permission logic of its own. It asks the GUI
for everything it needs to know about the user.

Interfaces
==========

This section lists every entry point. All paths are relative to
``/<site>/check_mk/``.

GUI pages
---------

.. list-table::
   :header-rows: 1
   :widths: 25 35 40

   * - Page
     - Required permission
     - Purpose
   * - ``maps.py``
     - ``maps.use``
     - Mounts the SPA. Hands it only the settings page URL and the
       breadcrumb; no map data. Checkmk's kiosk mode (``?kiosk=true``) shows a
       map alone, as on a wall, and ``?preview=1`` does for the live preview in
       the settings dialog; both still require login. In kiosk mode a map of the
       NagVis-compatible renderer is scaled to fill the screen.
       ``?rotation=<pool>`` opens the first map of the rotation pool the user
       sees, in the order of the map list, or the map list without one. Each
       load seeds the built-in icons into ``var/maps/images``.
   * - ``maps_settings.py``
     - Setup enabled, provider site, ``wato.use`` and ``maps.configure`` to
       view; ``wato.edit`` in addition to save. The connections are shown only
       with ``wato.passwords``, which listing the password store needs.
     - The Maps settings, rendered with Checkmk's global settings editor.

REST API
--------

The SPA calls ``api/internal/…`` through the shared ``lib/rest-api-client``.
The internal version is the highest one and inherits all endpoints of the lower
versions, so one base URL reaches both families. Authentication is the normal
GUI session cookie (``SameSite=Lax``). The REST API accepts automation-user
credentials as well, so these endpoints are not session-only. Every Maps handler
first requires ``maps.use``. The SPA's types come from the GUI's generated
OpenAPI types, not from hand-written copies.

**Public map family** (``api/unstable`` and above):

.. list-table::
   :header-rows: 1
   :widths: 10 35 55

   * - Method
     - Path
     - Checks and behaviour
   * - GET
     - ``domain-types/map/collections/all``
     - Lists the maps the user may see (``map.<name>`` checked per map).
   * - GET
     - ``objects/map/{name}``
     - Returns one map: the parsed config, plus its **signed config**
       (``config_b64``, ``sig``).
   * - POST
     - ``domain-types/map/collections/all``
     - Needs ``general.edit_map``. Name must match ``[a-zA-Z0-9_-]{1,100}``;
       400 for the name of a built-in map or ``other``, 409 if the caller
       already owns a map of that name (another user's map of that name is
       shadowed, not refused). The requested visibility is clamped to what
       the user's publish permissions allow.
   * - PUT
     - ``objects/map/{name}``
     - Own map: needs ``general.edit_map``. Built-in map: needs
       ``general.edit_map`` and is saved as an own copy that shadows it.
       Foreign map: needs ``general.edit_foreign_map``. With ETag locking on
       (global setting, default) ``If-Match`` is required.
   * - DELETE
     - ``objects/map/{name}``
     - Own map: ``general.edit_map``; foreign map:
       ``general.delete_foreign_map``; built-ins never. Also deletes the map's
       background files.

**Internal family** (``api/internal`` only):

.. list-table::
   :header-rows: 1
   :widths: 10 45 45

   * - Method
     - Path
     - Checks and behaviour
   * - GET
     - ``domain-types/maps_session/collections/all``
     - The user, their language and what the SPA may offer them (edit,
       configure, commands, publish scopes with the contact groups and sites to
       publish to).
   * - POST
     - ``domain-types/maps_access/actions/resolve/invoke``
     - **Only for the daemon** (site-internal secret, no session). Which map a
       user sees under a name, and its owner. See `Authentication`_.
   * - GET
     - ``objects/maps_signed_map/{name}``
     - Needs ``maps.use``; 404 for a map the user may not see. Returns the
       **signed config** (``config_b64``, ``sig``) that the SPA renders from
       and hands to the daemon, and the user's rights on the map. 409 for a
       stored config the current map model no longer accepts. Writes nothing.
   * - POST
     - ``domain-types/maps_link_targets/actions/resolve/invoke``
     - **Only for the daemon** (site-internal secret, no session). Which maps
       the names of map links mean to a user, or among the built-in maps, with
       the signed config of each the daemon does not hold. See
       `Map configs in the daemon`_.
   * - POST
     - ``domain-types/maps_command/actions/run/invoke``
     - Monitoring commands Checkmk's REST API has no endpoint for. See
       `Monitoring commands`_.
   * - POST
     - ``objects/map/{name}/actions/upload-background/invoke``
     - Needs edit rights on the map. See `Handling untrusted input`_.
   * - POST
     - ``objects/map/{name}/actions/delete-background/invoke``
     - Needs edit rights on the map. Request has no body.
   * - POST
     - ``domain-types/map/actions/parse-cfg/invoke``
     - NagVis ``.cfg`` import, needs ``general.edit_map``. Returns an unsaved
       draft; nothing is stored until the user saves the map.
   * - GET
     - ``domain-types/maps_image/collections/all``
     - Lists the image library, needs ``general.edit_map`` or
       ``general.edit_foreign_map``.
   * - POST
     - ``domain-types/maps_image/collections/all``
     - Uploads a library image, needs ``maps.configure`` and
       ``general.edit_map``.
   * - GET
     - ``objects/maps_image/{name}/actions/usage/invoke``
     - Which maps the user sees use an image, as icon, background or slide
       element, and how many others do; needs ``maps.configure`` and
       ``general.edit_map``.
   * - DELETE
     - ``objects/maps_image/{name}[?force=]``
     - Deletes a library image, needs ``maps.configure`` and
       ``general.edit_map``. Built-in images cannot be deleted; an image any
       map uses needs ``force``.
   * - GET
     - ``domain-types/maps_settings/collections/all``
     - Authoring defaults and allowed tile sources.
   * - POST
     - ``objects/maps_form/{spec}/actions/{schema,parse}/invoke``
     - ``FormSpec`` schemas for the authoring dialogs and translation of their
       values (``map_metadata``, ``flow_view``).
   * - POST
     - ``domain-types/maps_metric_info/actions/{resolve,bulk-resolve}/invoke``
     - Metric display semantics for perf data the SPA sends. Lookups without
       graphs of one state tick go out as one ``bulk-resolve``.
   * - GET / POST
     - ``domain-types/maps_aggregation/…`` (list, ``show-tree``,
       ``show-states``)
     - BI aggregations. See `BI aggregations`_.
   * - GET
     - ``objects/maps_host_geo/{host_name}``
     - Geo coordinates of a host.
   * - GET
     - ``domain-types/maps_perf_metrics/collections/all``
     - Available perf metrics of an object.
   * - GET
     - ``domain-types/maps_member/collections/{group,dyngroup}``
     - Members of a host/service group, or of a dynamic group defined by
       Livestatus filter lines.
   * - GET
     - ``domain-types/maps_folder/collections/all``
     - Setup folders as Setup's folder lists show them.
   * - GET
     - ``domain-types/maps_site/collections/all``
     - Sites the user is authorized for.

All lookups that return monitoring data (geo, perf metrics, group members) run
through ``sites.live()`` under the user's Livestatus scope.

Maps daemon
-----------

The site Apache forwards ``check_mk/maps/api`` to the daemon's Unix socket
(``ProxyPass … flushpackets=on retry=0 timeout=3600``). The SPA uses the shared
``lib/fastapi-client``. Except for ``health``, every route needs the GUI
session cookie, see `Authentication`_. Responses are gzip-compressed for clients
that accept it, the event stream too: each event is flushed on its own, so it
reaches the browser without delay.

.. list-table::
   :header-rows: 1
   :widths: 8 37 55

   * - Method
     - Path (below ``maps/api``)
     - Checks and behaviour
   * - GET
     - ``health``
     - **No authentication.** Returns ``{"status":"ok"}``.
   * - POST
     - ``v1/maps/{name}/register``
     - Hands the daemon a map config to stream and answers with its full
       state. Takes the same settings-preview parameters as
       ``v1/maps/{name}/states``; they change only the answer, not the stored
       config. See `Map configs in the daemon`_.
   * - POST
     - ``v1/maps/{name}/saved``
     - Like ``register`` for a signed config just saved, without the state:
       tells the open streams of the map which version is saved.
   * - POST
     - ``v1/maps/{name}/withdrawn``
     - Sent by the GUI over the daemon's socket when a map is deleted or its
       visibility changed. Authenticated by the site-internal secret, not by a
       session. See `Authentication`_.
   * - GET
     - ``v1/maps/{name}/states``
     - Full state of all objects of a registered map. The settings preview
       passes the unsaved view settings of a radar or folder-tree map as
       parameters; they are taken only from a user who may save the map (a
       built-in one with ``general.edit_map``), anyone else gets ``403``.
   * - GET
     - ``v1/maps/{name}/auto-objects``
     - Hosts with geo coordinates for geo maps that place hosts
       automatically.
   * - GET
     - ``v1/maps/{name}/bundle-members``
     - Hosts a geo bundle's state is computed from, for its drawer and hover:
       a location bundle also covers the hosts at its coordinates.
   * - GET
     - ``v1/maps/{name}/folder-host-services``
     - Services of one host (folder-tree maps).
   * - GET
     - ``v1/maps/{name}/folder-search``
     - Service search in a folder-tree map.
   * - GET
     - ``v1/maps/{name}/topology``
     - The parent/child topology of a flow map, as far as the map reaches, for a
       client without the stream. Fetched once per interval for all viewers of
       the map who see the same, shared with the stream.
   * - GET
     - ``v1/sse/maps/{name}``
     - The live state stream (SSE).
   * - GET
     - ``v1/connections``
     - The configured connections. Needs ``may_edit`` or ``configure``;
       technical fields only with ``configure``, secrets never.
   * - GET
     - ``v1/connections/{id}/metric-history``
     - Metric time series for the object detail panel.
   * - GET
     - ``v1/connections/{id}/object-details``
     - Long output, groups, labels, comments and downtimes of one object.

Map names in paths must match ``[a-zA-Z0-9_-]{1,100}``. The routes below
``v1/maps/{name}`` and the SSE route serve only a map the GUI says the user
sees under that name. The daemon serves no OpenAPI schema, no ``/docs`` and no
``/redoc``.

Static files
------------

``check_mk/maps/images`` and ``check_mk/maps/backgrounds`` are plain Apache
``Alias`` es onto the GUI-owned directories ``var/maps/images`` and
``var/maps/backgrounds``. The daemon serves no files. See
`Unauthenticated surface`_ for who can fetch them.

* **Images** are the shared image library: the vendored Tabler icons plus icons
  uploaded by users with ``maps.configure`` and ``general.edit_map`` or copied
  by the OrbVis migration.
* **Backgrounds** belong to one map each. The file name is
  ``<sha256(owner)[:16]>__<map>.<random token><suffix>``. The token
  (``secrets.token_urlsafe(16)``) makes the URL unguessable, so the URL itself
  is the permission to fetch it. A map saved with the background of another
  map the user sees, as a clone is, gets a copy of its own; a map takes no
  other background file than its own, neither as background nor by URL as
  presentation image, graph or tile. The backgrounds of a deleted user's maps
  stay as long as Checkmk keeps the user's profile with the maps in it (30
  days); an hourly GUI job then removes them.

Monitoring commands
-------------------

Commands always run with the user's GUI session and Checkmk's own permission
checks. The daemon cannot trigger them.

* **Acknowledge, remove acknowledgement, schedule downtime, add comment** use
  Checkmk's regular REST endpoints (``domain-types/acknowledge``,
  ``domain-types/downtime``, ``domain-types/comment``). Single-object calls go
  to the page's own site, as does removing an acknowledgement. Group commands
  (host and service groups), the downtime list and downtime deletion go to
  ``api/1.0`` at the ``checkmk_url`` of the object's connection; only
  same-origin URLs work in practice, because the page's CSP allows
  ``connect-src`` only for ``'self'`` (and the Checkmk crash report server).
  The child hosts a downtime includes are looked up where the downtime goes:
  for a host on the page's own site, for a host group, like the group's hosts,
  at the connection's site. Maps takes the command forms and
  ``ScheduleDowntimeApi`` from ``monitoring/shared``, the same ones the
  monitoring pages use.
* **Reschedule check, enable/disable notifications, enable/disable active
  checks** have no Checkmk REST endpoint. Maps offers them through
  ``maps_command``. The endpoint requires ``general.act`` plus the verb's
  permission (``action.reschedule``, ``action.notifications``,
  ``action.enablechecks``), checks under the user's Livestatus scope that the
  target exists and is visible. That query runs only against the sites the
  user is authorized for, limited to the given site, so an unknown or
  unauthorized site is answered like an invisible target. The toggles require
  a site; a reschedule without one goes to
  the local site. These verbs should move to Checkmk's REST API once it offers
  them.

The ``maps_session`` endpoint lists the commands the user may run, but only so
that the SPA can hide menu entries.

BI aggregations
---------------

BI aggregations are resolved in the GUI request with ``BIManager`` (the same
compiler and computer the ``aggr`` views use), always against the local site's
compiled BI configuration. Aggregations are addressed by title. A user without
``bi.see_all`` gets only the aggregations that contain at least one host
they can see; leaf states are fetched under the ``bi`` auth domain (no AuthUser
with ``bi.see_all``). Trees are returned up to depth 10.

Daemon to Livestatus and Checkmk
--------------------------------

* **Livestatus** is queried with ``cmk.livestatus_client``. The default
  connection ``cmk_<site>`` targets *this site*: each site the setting is
  replicated to uses its own socket ``tmp/run/live``. On a central site this
  connection fans out to all sites, using the site specs the GUI writes to
  ``etc/check_mk/maps.d/sitespecs.mk``. Further connections (this site, a Unix
  socket or TCP, optionally TLS) can be configured in the Maps settings.
* **Checkmk REST API**, only for metric history: if a connection has a
  ``checkmk_url``, an automation user and a secret, the daemon fetches metric
  series through ``api/1.0`` of that site with these credentials. It does so
  only after it has checked under the user's AuthUser that the object is
  visible. Without credentials it uses Livestatus ``rrddata`` columns, which are
  scoped by AuthUser anyway. With credentials, the ``checkmk_url`` is a path on
  this site or names the connection's TCP host (this machine for a socket), and
  the secret is a password the saving user may use from the password store. The
  connection list names a configured secret without looking it up.

Configuration
-------------

All Maps settings live in one package-owned config domain, ``ConfigDomainMaps``
(like ``dcd`` or ``liveproxyd``: a standalone package owns its own domain). It
is edited on ``maps_settings.py`` (needs ``maps.configure``) and written to
``etc/check_mk/maps.d/wato/global.mk`` (``sitespecific.mk`` for site-specific
values). It holds:

* the connections (``maps_connections``),
* the daemon's log level and state refresh interval (1–300 s, default 5 s),
* the authoring defaults for new maps and objects, including the default
  tile server for geo maps.

The directory is a registered replication path, so remote sites receive the
same settings with Activate Changes. The daemon ignores the keys it does not
use. A map's states carry the Checkmk labels only where a template of the
map, of one of its objects or of the authoring defaults shows them, so of the
authoring defaults the daemon reads the label, hover and context template. It
re-reads the refresh interval on every poll and the connections on
every lookup of one, once the file changed: a new or changed connection is set
up, a removed one is closed. Of two connections with the same ID it uses the
first; the GUI refuses to save such a list. The log level is set only at start
(see `Daemon lifecycle`_).

The GUI writes two more files for the daemon:

* ``etc/check_mk/maps.d/wato/folder_perms.mk`` on every Activate Changes: path,
  title and permitted contact groups of every Setup folder, and the global
  setting ``wato_hide_folders_without_read_permissions``. Folder-tree maps show
  the folders as Setup's folder lists do: a folder the user may not read is
  hidden only with that setting, and only when no subfolder is shown. The
  hosts of a hidden folder the user may see move to the nearest shown folder.
  While the file cannot be read, folder-tree maps show their connection as
  failed; the daemon reads it again on every update.
* ``etc/check_mk/maps.d/sitespecs.mk`` when sites are saved and on Activate
  Changes: the Livestatus address of every enabled site (encoded socket,
  timeout, persistence, status host, proxy cache flag or TLS settings), without
  login secrets. It is empty for a single site, lies outside ``wato/`` and is
  not replicated.

Type generation
---------------

Neither side of the wire is typed by hand:

* The **daemon's** schema is dumped from ``create_app().openapi()``
  (``//packages/cmk-maps:openapi_spec``) and fed through the same
  ``openapi-typescript`` rule in ``cmk-shared-typing`` that produces the GUI's
  internal API types. Nothing is committed and nothing is served at runtime.
  The response model names of the daemon are therefore part of the SPA's type
  contract.
* The **REST API's** types come from the GUI's existing generated OpenAPI
  types.

Building the app needs no site or process state: ``app.py`` is a pure factory,
and everything that touches a running site (logging, tracing, crash reporting,
the start-up lifespan) lives in ``main.py``.

Security concept
================

This section is meant to be read on its own. It builds on the site-wide promise
in :doc:`sec-boundaries`.

What Maps promises
------------------

* A user sees only the maps Checkmk's pagetype rules let them see, and on any
  map only the monitoring data (states, output, metrics) of hosts and services
  they are a contact for (or of all of them with ``general.see_all``). The map
  configuration itself, including the object names the author placed, is
  visible to everyone the map is published to.
* The daemon never grants more than the user's GUI session grants. A logout or
  a permission change takes effect in the daemon within 60 s, and on an open
  stream within 90 s. A deleted map, or a map whose visibility changed, ends
  its open streams on the same site at once.
* Monitoring data (plug-in output, aliases, labels, …) is data, not markup: a
  monitored host cannot inject active content into a map.
* The daemon cannot change monitoring or configuration. Commands run only with
  the user's GUI session.

Actors and default permissions
------------------------------

.. list-table::
   :header-rows: 1
   :widths: 35 30 35

   * - Permission
     - Default roles
     - Grants
   * - ``maps.use``
     - admin, user, guest
     - Open Maps at all; required by ``maps.py``, every Maps REST endpoint and
       the daemon.
   * - ``maps.configure``
     - admin
     - Maps settings (view: with ``wato.use``; save: also ``wato.edit``),
       image library uploads and deletions (with ``general.edit_map``), full
       connection details.
   * - ``general.edit_map``
     - admin, user
     - Create and edit own maps; list the image library (as does
       ``general.edit_foreign_map``); register unsigned previews in the daemon.
   * - ``general.see_user_map``
     - admin, user, guest
     - See maps others published.
   * - ``general.publish_map``
     - admin, user
     - Publish to all users.
   * - ``general.publish_to_groups_map``
     - admin, user
     - Publish to own contact groups.
   * - ``general.publish_to_foreign_groups_map``
     - admin
     - Publish to any contact group.
   * - ``general.publish_to_sites_map``
     - admin
     - Publish to users of certain sites.
   * - ``general.force_map``
     - admin
     - Override built-in maps for everyone.
   * - ``general.edit_foreign_map``, ``general.delete_foreign_map``
     - admin
     - Edit or delete other users' maps.
   * - ``map.<name>``
     - admin, user, guest
     - One permission per published or built-in map name, shared by all maps
       of that name regardless of owner.
   * - ``general.act`` + ``action.*``
     - Checkmk defaults
     - Monitoring commands.
   * - ``general.see_all``
     - Checkmk defaults
     - See all hosts and services; the daemon then queries without AuthUser.
   * - ``wato.see_all_folders``
     - Checkmk defaults
     - See all Setup folders in folder-tree maps.

Besides human users there are two technical actors: **monitored hosts**, which
control the text Maps displays (output, alias, labels), and **remote sites** in
a distributed setup, whose Livestatus the daemon queries.

Trust boundaries
----------------

1. **Browser → site Apache.** Everything from the browser is untrusted. The GUI
   checks the session and permissions; the daemon has the GUI check them.
2. **Daemon → GUI.** The daemon calls the internal REST API of its own site
   over the loopback, with the site-internal secret. Proxy settings of the
   environment are ignored, so the secret does not leave the site. The GUI
   signs map configs with ``etc/site_internal.secret``; the browser carries
   them to the daemon, which verifies the signature against the owner the GUI
   names. The browser can therefore relay a config it received again, but
   cannot alter it, nor have it replace a later one.
3. **Daemon → Livestatus.** Livestatus enforces contact-group visibility for
   every query that carries ``AuthUser``. The daemon adds it from the user the
   GUI named for the session, never from request parameters.
4. **Monitored host → browser.** Host-controlled text reaches the SPA and is
   escaped before it is placed into any HTML template.
5. **Local socket.** ``tmp/run/maps.sock`` is mode 0660 (site user and group).
   The daemon still requires a session on every call except ``health``.

Authentication
--------------

**GUI and REST API** use the normal Checkmk session cookie (``SameSite=Lax``).
There is no separate CSRF token for REST calls. Endpoints with a body require
``Content-Type: application/json``, which a cross-site form cannot send;
bodyless POSTs (``delete-background``) rely on ``SameSite=Lax`` alone.

**The daemon** does no login, session or password handling of its own. It
reads the session cookie from each request and asks the GUI about it:

* ``gui_session/identify`` (the endpoint the AI Control Plane uses too) answers
  who is behind the session, which of the permissions the daemon asks for they
  hold (``maps.use``, ``general.edit_map``, ``maps.configure``,
  ``general.see_all``, ``wato.see_all_folders``) and their contact groups. A
  refused session is answered with 401, a user without ``maps.use`` with 403.
* ``maps_monitored_sites/show`` answers the sites the GUI queries for the user,
  as set in "Monitored sites", or all sites.
* ``maps_access/resolve`` answers which map the user sees under a name, and its
  owner, with the same pagetype logic as the GUI. A name the user sees no map
  under is answered with 404.
* ``maps_link_targets/resolve`` answers the same for the names of map links,
  see `Map configs in the daemon`_.

These endpoints accept only the site-internal secret. If the GUI cannot be asked
or gives an unexpected answer, the daemon answers 503 and does not cache it.

The daemon keeps the identity per session (keyed by a hash of the cookie) and the
map owner per user and map, each for at most 60 s. So a logout, a permission change or a user deletion takes effect
in the daemon within 60 s. An open SSE stream asks again every 30 s and ends
when the session is refused, the user no longer sees the map, or the map's
owner or the user's scope changed. Without an answer of the GUI the stream stays
open and asks again next time.

When the Maps store deletes a map or changes its visibility, the GUI tells the
daemon of its own site directly over ``tmp/run/maps.sock``. The notice names the
owner, the map and the time, signed with the site-internal secret in a context
of its own, so no signed map config passes as one; the daemon acts only on a
notice of the last 60 s. A signature rather than core's ``InternalToken``
header: the daemon already verifies the GUI's signatures for map configs, and a
signed notice cannot be replayed later or for another map. Maps that leave the
store another way, such as with a deleted user, end their streams on the next
recheck. It then resolves the owner of
that map anew for every user, ends the map's open streams (a browser that may
still see the map reconnects), and drops a deleted map from its cache. If the
daemon is not running, the GUI goes on; the 30 s and 60 s above still apply,
as they do on remote sites, which receive maps by replication.

The daemon refuses every request whose ``Sec-Fetch-Site`` is not
``same-origin``, and a request body that is not ``application/json``, like the
AI Control Plane. A cross-site page can therefore not make the browser call the
daemon with the user's session; ``health`` is exempt.

Authorization
-------------

**Which maps a user may open** is decided in the GUI by Checkmk's pagetype
logic, not by Maps:

* A map is published to a user if the user has ``general.see_user_map`` and the
  map is public to all, or shares a contact group with the user, and the owner
  still holds a publish permission.
* For a map published by someone else, the user must also hold
  ``map.<name>``. Own maps need no such permission.
* Lookup order for a name is: own map, map forced by an admin, built-in map,
  map published by someone else.
* On create and update, the requested visibility is clamped to what the
  editing user may publish.
* In a multi-tenant edition, publishing does not stop at customers: a map
  published to all users reaches the users of every customer, as a published
  dashboard or graph collection does. The image library is site-wide, like
  custom icons. The monitoring data a map shows stays limited to the viewer's
  contact groups.

**What the daemon knows about a user** comes from ``identify`` and
``maps_monitored_sites``; what the SPA offers comes from ``maps_session``:

.. list-table::
   :header-rows: 1
   :widths: 30 35 35

   * - Capability
     - From permission
     - Used for
   * - ``see_all``
     - ``general.see_all``
     - Querying without AuthUser
   * - ``folder_see_all``
     - ``wato.see_all_folders``
     - Folder scope of folder-tree maps
   * - ``contact_groups``
     - the user's contact groups
     - Folder scope of folder-tree maps
   * - ``monitored_sites``
     - the user's monitored sites
     - Sites every query asks
   * - ``may_edit``
     - ``general.edit_map``
     - Unsigned previews, connection list
   * - ``configure``
     - ``maps.configure``
     - Full connection details
   * - ``commands``
     - ``general.act`` + ``action.*``
     - SPA menu only (``maps_session``)
   * - ``publish_*``, ``all_contact_groups``, ``all_sites``
     - publish permissions
     - SPA dialogs only (``maps_session``)

**Which hosts and services a user sees** is decided by Livestatus. Every
daemon query carries ``AuthUser: <user of the session>``, with two exceptions:

* Users with ``general.see_all`` are queried without AuthUser, as in the rest of
  the GUI.
* A background warm-up loop queries topology and host/service data every 60 s
  without AuthUser to keep connections warm. Its results are discarded, never
  sent to a client.

Like the GUI, the daemon asks only the user's monitored sites, and names no
other site as dead. On a site's own socket without distribution, a user whose
monitored sites leave out that site gets no rows. Every cache of query results is
kept per user and set of sites.

A folder-tree map shows the hosts of a site that stopped answering greyed out,
from that site's last answer to the same request (user, sites, contact groups,
hard or current states), for at most 10 minutes.

The user's contact groups are not used for Livestatus; they only scope the
Setup folder skeleton of folder-tree maps.

The ``connections/{id}/…`` routes accept any configured connection ID; access
to the data is still governed by AuthUser on that connection. For a connection
to a *foreign* Livestatus, the local user name is sent as AuthUser, so a user of
the same name on the foreign system determines what is visible.

Map configs in the daemon
-------------------------

The daemon stores no maps. Before opening a stream, the SPA registers the map's
config with ``POST v1/maps/{name}/register``. The daemon keeps registered configs in
memory (LRU, at most 1024 entries and about 256 MiB), keyed by the map's
owner and name. The memory of a map is estimated from its config JSON and the
number of objects, slide elements and flow positions in it. Unsaved previews and
link targets are held in two more caches with the same bounds. A map with an
open stream is not evicted.

* **Signed config** (the normal case): the GUI signs a domain prefix
  (``maps-map-config:v3:``), the owner and the canonical config JSON (which
  contains the name). The daemon checks the signature against the owner the
  GUI names for the map in the path, and that the config's name is that name.
  So a viewer can neither modify a config nor file one signed for another owner
  or map under a shared key. Every save sets the config's ``version``, later
  than the stored one and no earlier than the time in milliseconds. The daemon
  keeps the highest version it registered per map (10,240 maps, until it
  restarts) and answers ``409`` to an older one, which the SPA answers by
  loading the saved map again.
* **Unsigned config** (editor preview): accepted only with ``may_edit`` and only
  if the name means the caller's own map to the GUI. It lets the editor preview
  unsaved changes. The daemon keeps it apart from the saved config: only the
  owner's requests and streams get it, every other viewer keeps the saved map.
  The owner opening or saving the map ends the preview.

**Shared poll loop.** All viewers of the same map (same owner and name) share
one broadcast loop. On each tick the loop groups its subscribers by AuthUser
(and, for folder-tree maps, by folder scope) and fetches once per group, so
viewers with different visibility never receive each other's data. A new
subscriber gets a full state once; everybody else receives changes only. A
subscriber whose queue (64 messages) overflows is disconnected and reconnects
with a fresh full state.

**Map links.** A map object that links to another map names it without an
owner. For a viewer restricted to their contact groups, the link means the map
the GUI resolves that name to for them, the one the link opens. For a viewer
who sees all monitoring data, it means the map the linking map's owner sees
under that name, so those viewers keep sharing one fetch; a link of a built-in
map means a built-in map. A name the user sees no map under stays pending. The
daemon asks the GUI for the names of a fetch together and keeps each answer per
user for 60 seconds. A linked map nobody has opened since the daemon started
comes with its signed config, which the daemon keeps apart from the opened maps
and fetches again after five minutes, so links resolve after a restart too and
follow saves of that map. The linked states are fetched under the viewer's
AuthUser.
A state fetch first follows the links through the configs to every map they
reach, then asks Livestatus for the objects of all of them in one round per
connection. A link shows the worst state of every map reachable from the one it
links to, except the map being fetched, so a cycle back to it adds nothing.

**Grids.** A grid, an object of a static map, adds every host or service a
Livestatus filter matches, or all of them without one, as a NagVis dynamic map
does. The daemon queries each grid on its own connection under the viewer's
AuthUser and sends its members as states with ``auto:grid:<grid id>:`` ids; a
host member brings its services' counts in the same query. Grids with the same
filter, connection and viewer share that query. Past its limit (see Limits) a
grid says so in its own state (``grid_truncated``) and keeps the members with a
problem first, which a second query finds, then the others by name. A member
pinned out of its grid is left out of it; a host placed elsewhere on the map
stays in the grid, and one two grids match is in both. If Livestatus fails, the
last members show stale, those of a site that stopped answering for as long as
it is gone; a filter Livestatus refuses is held back for every viewer, any
other failure only for the viewer it happened to. The SPA lays the members out
from the grid's position and never saves them; the editor draws the grid as a
frame, and dragging a member, or pinning it from its context menu, makes it an
ordinary object that names its grid. A link to a map with grids counts each
whole filter through a dynamic group; with member patterns, which a dynamic
group cannot apply, it counts the members the map shows.

Handling untrusted input
------------------------

Monitoring data and templates
  Maps can show user-authored HTML templates on hover and in context menus,
  with placeholders like ``{{output}}``. Templates are stored as written; the
  server does not sanitize them. The SPA first HTML-escapes every value it
  inserts (``& < > " '``), then runs the result through ``sanitize-html`` with
  an allow-list (basic formatting tags, tables, links, images; attributes
  ``href``, ``class``, ``style``, plus ``src``, ``alt``, ``width``,
  ``height`` on images and ``target``, ``rel`` on links; a fixed set of CSS properties whose values
  may not contain ``url(``, backslashes or comments). Links get
  ``rel="noopener noreferrer nofollow"`` and ``target="_blank"``; images may
  only use relative (same-origin) sources that name an image file (no query,
  no fragment), since the browser sends the viewer's session along. The template containers use
  ``contain: paint``, ``max-height: 40vh`` and ``overflow: auto`` so that a
  template cannot cover the map. Maps' own code renders HTML with ``v-html`` in
  exactly three places: the two template containers and static icon SVGs
  (shared UI components add their own, for server-provided help texts and
  icons).

URLs
  Object links, hover links, graph URLs, presentation images and tile URLs are
  validated on the server (``cmk.maps.shared.validators``): at most 4096
  characters, no control characters, no leading ``//`` (or ``/\``), schemes
  limited to http, https, mailto, tel, ssh, telnet, rdp, vnc and ftp. For ssh,
  telnet, rdp and vnc the URL starts with ``[user@]host[:port]`` (user and host
  not starting with ``-``, a numeric port) and has no whitespace, ``%`` or
  backslash, so no options can be passed to the local handler. Presentation
  images outside the image library must name an image file; the update drops
  an OrbVis image that does not. The link target is coerced to ``_blank`` or
  ``_self`` on the server.

  Before opening a link, the SPA checks again, but more narrowly: it normalizes
  the URL like the browser does, parses it and checks the scheme and the
  handler authority. Object icons and map backgrounds must be bare file names;
  presentation images may be URLs of an image file (http(s) or a site path)
  or ``data:``/``blob:`` URLs. Embedded graphs accept only http(s) or relative URLs and are shown as
  an image or, if the author chose so, in an iframe with
  ``sandbox="allow-scripts"`` (no ``allow-same-origin``).

Uploaded files
  Uploads are base64 in a JSON body; the size is checked before decoding.

  * Library images: PNG, JPEG, WebP or SVG, at most 2 MB, needs
    ``maps.configure`` and ``general.edit_map``. Background images:
    additionally GIF, at most 10 MB, needs edit rights on the map.
  * The file is accepted only if its magic bytes match an allowed type. The
    stored suffix, and so the content type Apache serves, comes from the
    uploaded file name (``.png`` if it has no allowed suffix); it is not tied to
    the detected type. The file name is reduced to ``[A-Za-z0-9_-]``. An upload
    never replaces an image: a different file under a taken name gets a free
    variant of the name, an identical one reuses it.
  * SVGs are parsed with ``defusedxml`` (no entities, no external references)
    and rejected, not rewritten, if they contain scripts, ``foreignObject``,
    ``iframe``/``object``/``embed``, animation elements, event-handler
    attributes, external CSS references, ``javascript:``/``vbscript:``/``file:``
    links, non-raster ``data:`` URIs, or external references in ``use``,
    ``image`` or ``feImage``.
  * Apache serves both directories with
    ``Content-Security-Policy: default-src 'none'; sandbox``, so even an SVG
    that slips through cannot run script when opened directly. For ``.png``
    and ``.jpg`` files the site-wide ``security.conf`` removes this header
    again.

NagVis import
  A ``.cfg`` file of at most 5 MB and 2000 objects is parsed into a draft. The
  draft is validated like any other map only when the user saves it.

Livestatus queries
  In the daemon, values from requests and map configs are passed through
  ``lqencode`` and, for searches, ``re.escape``. Host and service names in
  request parameters, and the members of geo map bundles, are checked at the
  API and map-schema boundaries: host names must be valid Checkmk host names,
  service names may carry no control character or line separator. A geo map
  bundle takes its state from its members, which reach the connection as a
  list, never as a filter string. The GUI builds its queries with Checkmk's
  query expression builder. Dynamic groups and grids accept only ``Filter:``,
  ``And:``, ``Or:`` and ``Negate:`` lines without control characters (tab is
  allowed), at most 64 KiB, nesting at most six levels where the operator
  changes. Saving a map through the REST API also checks each filter the map
  did not have before: each combining line must find the lines it combines,
  and each ``Filter:`` line's column and operator must exist in the table it
  queries. A filter the map already had is not checked again, so a map saved
  by another Checkmk version still loads and saves. A query every federation
  site refuses fails, and the sites stay connected. A query Livestatus
  refused, on a single site too, is sent again for the same user after 30
  seconds at the earliest; the daemon logs Livestatus' reason once per query
  and user, and the object it serves shows stale.

Stored data and secrets
-----------------------

.. list-table::
   :header-rows: 1
   :widths: 32 20 48

   * - Path
     - Written by
     - Content and notes
   * - ``var/check_mk/web/<user>/user_maps.mk``
     - GUI
     - The user's maps, including templates. Replicated with the user
       profiles on the next Activate Changes (saving a map creates no pending
       change).
   * - ``var/maps/images/``
     - GUI, update
     - Image library. Not replicated: a site has the built-in images and
       those uploaded on it.
   * - ``var/maps/backgrounds/``
     - GUI, update
     - Map backgrounds (capability URLs). Not replicated.
   * - ``var/maps/legacy_maps_migration.mk``
     - update
     - Outcome per OrbVis board, and the name each copied OrbVis icon got.
   * - ``etc/check_mk/maps.d/wato/global.mk``, ``sitespecific.mk``
     - Setup
     - Maps settings, including connections. An automation secret is kept as
       a reference to the password store. Replicated.
   * - ``etc/check_mk/maps.d/wato/folder_perms.mk``
     - GUI
     - Folder paths, titles and permitted contact groups. Replicated.
   * - ``etc/check_mk/maps.d/sitespecs.mk``
     - GUI
     - Livestatus addresses of all enabled sites, no secrets. Not replicated.
   * - ``etc/site_internal.secret``
     - site
     - The HMAC key for map configs, and how the daemon authenticates to the
       GUI (0600).
   * - ``var/check_mk/passwords_merged``
     - Checkmk
     - Read by the daemon for connection secrets taken from the password
       store.
   * - ``tmp/run/maps.sock``, ``tmp/run/maps.pid``
     - daemon
     - Socket (0660) and PID file.

The daemon reads the ``.mk`` files by executing them, the usual Checkmk way for
site-owned configuration.

Limits
------

.. list-table::
   :header-rows: 1
   :widths: 40 60

   * - What
     - Limit
   * - SSE connection attempts
     - 30 per minute and user
   * - Concurrent SSE streams
     - 2 per user; per site, an eighth of the site Apache's worker processes
       (8 of the default 64), at least 1. Each open stream holds one worker.
   * - Daemon read routes (register, states, auto-objects, bundle members,
       folder routes, topology, metric history, object details)
     - 240 per minute and user; a poll of ``states`` the daemon answers from
       the states it keeps for the interval counts against 1200 per minute and
       user instead; a refused ``register`` still registers the map; ``saved``
       is not counted
   * - Connection list, health
     - Not rate-limited
   * - Registered map configs
     - 1024 and about 256 MiB (LRU); a map with an open stream is kept
   * - Stored map
     - 4 MiB as JSON
   * - Objects per map, elements per presentation slide
     - 5000
   * - Pinned flow positions per map
     - 10,000
   * - Hosts per geo bundle
     - 1000, 10,000 in all bundles of a map; each a valid host name
   * - Members a group lists in its details
     - 1000, those in a problem state first
   * - Filter of a dynamic group or grid
     - 64 KiB
   * - Maps a state fetch follows through links
     - 256; further links stay pending, marked stale
   * - Grids
     - 10 per map, each adding 1000 objects, fetched as up to 1001 per site
       plus the objects pinned out of it
   * - Metric history window
     - 1 minute to 7 days
   * - Livestatus query timeout
     - 30 s overall per query (socket timeout per connection, default 30 s),
       at most 20 concurrent queries per connection
   * - Uploads
     - 2 MB (library images), 10 MB (backgrounds), 5 MB (NagVis ``.cfg``)

The rate and stream limits are kept in the daemon's memory, per user (the
streams also per site), and answered with HTTP 429. The site's stream limit
follows the Apache process tuning set in Setup without a restart of the daemon.
A map refused a stream polls its states at the state refresh interval and tries
the stream again every minute. The SPA names its browser tab in the stream URL,
keeping the name over a reload, and a new stream of the same user and tab takes
over the slot of the one it replaces, so neither the probe that tries the stream
again nor the page a reload replaced keeps the stream out until a proxy noticed
it closed. The stream taken over is told so; a page still showing it, the copy
of a duplicated tab, names its tab anew. The daemon fetches the states of a map
once per interval for all viewers who see the same, whether they stream or poll,
so a poll costs no further Livestatus query. It keeps those states only for
viewers who poll, for an interval from when their query began, as
gzip-compressed JSON, for up to 100,000 objects together; a larger map is
fetched anew for each poll that does not arrive while a fetch of it runs. The
REST API refuses a map past these limits with 400; the daemon refuses the same
entries with 422 on register, and the upload and import limits are checked by
the GUI (400). The map cache evicts silently, never a map with an open stream.

HTTP security headers
---------------------

* The page ``maps.py`` uses Checkmk's standard page CSP and adds the tile servers to
  ``img-src``: OpenStreetMap and the host of the configured default tile server.
  A per-map tile URL on another host is therefore blocked by the browser. The
  standard CSP still allows inline script, so the template sanitizing above is
  the XSS defense, not the CSP. ``connect-src`` allows only ``'self'`` and the
  Checkmk crash report server. There is no ``frame-src``; frames fall back to
  ``default-src`` (the site's own origin plus ``ssh:`` and ``rdp:``).
* **Daemon responses** carry ``Content-Security-Policy: default-src 'none';
  img-src 'self' data:; style-src 'unsafe-inline'; sandbox``,
  ``Referrer-Policy: no-referrer``, ``X-Content-Type-Options: nosniff``,
  ``X-Frame-Options: SAMEORIGIN``, ``X-XSS-Protection: 1; mode=block``; the
  SSE stream also ``Cache-Control: no-cache``.
* **Static images and backgrounds** carry ``default-src 'none'; sandbox``
  (except ``.png`` and ``.jpg``, see `Handling untrusted input`_).
* The site-wide headers of ``etc/apache/conf.d/security.conf`` are added to all
  of them.

The settings dialog shows a live preview in a same-origin iframe. The two sides
exchange messages with ``postMessage`` and check both the origin and the source
window.

Logs, traces and crash reports
------------------------------

* The daemon writes ``var/log/maps/access.log`` and ``var/log/maps/error.log``.
* Tracing (OpenTelemetry via ``cmk.trace``, service name ``cmk-maps``) excludes
  the SSE route. Other routes export their URL, including host and service
  names in query parameters.
* Unhandled exceptions become Checkmk crash reports in
  ``var/check_mk/crashes/maps/``. They contain the local variables of the
  innermost frame; values with sensitive-looking names are redacted.
  A query Livestatus refuses is answered with 502, one it does not answer
  within ``MAPS_CONNECTION_QUERY_TIMEOUT`` with 504; neither is a crash.

Unauthenticated surface
-----------------------

With the site's default cookie authentication (``MULTISITE_COOKIE_AUTH=on``),
Apache lets every request under ``/<site>/check_mk`` through without Basic auth
and leaves authentication to the application. For Maps this means:

* ``check_mk/maps/api/health`` answers without a session; all other daemon
  routes answer 401 without one (404/405 for unknown paths).
* ``check_mk/maps/images/<file>`` is readable without login (no directory
  listing). Library file names are guessable.
* ``check_mk/maps/backgrounds/<file>`` is readable without login by anyone who
  knows the URL. The URL stays valid until the background is replaced or
  removed, the map is deleted or shown to fewer users, or the owner's profile
  is removed 30 days after the owner was deleted. Browsers cache a
  background for about a month (``Cache-Control: private``); shared caches
  keep none.

Everything else needs a GUI session. Switching the daemon off
(``omd config set MAPS off``) stops the daemon only; the Apache configuration,
the static files and the GUI pages stay in place.

Runtime view
============

Opening a map
-------------

.. uml::

    actor User
    participant "Browser (SPA)" as spa
    participant "GUI / REST API" as gui
    participant "Maps daemon" as daemon
    participant Livestatus as ls

    User -> spa : open maps.py
    spa -> gui : GET maps.py (session)
    par
        spa -> gui : GET maps_signed_map/{name}
        gui --> spa : signed config + rights
    else
        spa -> gui : GET maps_session/collections/all
        gui --> spa : user and capabilities
    end
    spa -> daemon : POST v1/maps/{name}/register (session, signed config)
    daemon -> gui : identify session, resolve map access\n(site-internal secret, cached 60 s)
    daemon -> daemon : verify signature against the owner,\ncache config under (owner, name)
    daemon -> ls : query with the user's AuthUser
    daemon --> spa : full state
    spa -> daemon : GET v1/sse/maps/{name} (session)
    loop every refresh interval
        daemon -> ls : one query per subscriber group
        daemon --> spa : full state for new subscribers,\nchanges for everyone else
    end
    loop every 30 s
        daemon -> gui : identify session, resolve map access\n(when the cached answer expired)
    end

The diagram shows a map opened directly by URL: the SPA fetches the map while
it fetches the session at start. A map opened from the map list is fetched
first and registered once its signature is there. A subscriber group is all
viewers with the same AuthUser (for folder-tree maps also the same folder
scope); users with ``general.see_all`` are queried without AuthUser.

A hidden browser tab closes its stream after five seconds and reopens it when
it becomes visible again. If the stream cannot be opened at all, the SPA falls
back to polling ``states`` at the state refresh interval. SSE events carry no
ID, so a reconnect always starts with a fresh full state; the daemon keeps no
per-client history.

Editing and saving a map
------------------------

When the user adds, removes or rebinds objects, the SPA re-registers the edited config
unsigned with the daemon, so that new objects show their live state right away:
the daemon answers the registration with the full state.
Moving or restyling objects does not trigger this, except moving a location
bundle, whose members include the hosts at its coordinates. The daemon
accepts the unsigned config only for the user's own maps; while editing a
foreign or built-in map, the live preview of new objects fails.

Saving sends ``PUT objects/map/{name}`` with the ETag of the version the editor
shows in ``If-Match``. The GUI validates the config against the REST model,
clamps the visibility and, under a file lock, compares the ETag with the stored
map and writes the owner's ``user_maps.mk``. If someone else saved the map in
between, it answers ``412``: the editor stops saving and offers to load the
saved map or to overwrite it. Otherwise it answers with the signed config,
which the SPA registers with the daemon. For the user's own map it asks for no states, as the daemon resolved the
edits when they were made; for another user's map it does. If the user may save
that map, as the GUI decides it (their own map
with ``general.edit_map``, another user's with ``general.edit_foreign_map``),
the daemon sends ``map_saved`` with the signature of that config to every open
stream of the map. A view that shows another version and holds no unsaved
edits loads the map again, so a viewer or a wall does not keep showing states
under labels the map no longer has. A background save the GUI refuses shows
the saved version again and registers it. A map saved through the REST API
reaches open views only when it is opened again.

Running a command
-----------------

The user picks a command in an object's menu. The SPA sends it with the GUI
session: single-object acknowledgements, downtimes and comments to the REST API
of the page's own site, group commands and downtime listing/removal to the REST
API at the connection's ``checkmk_url``, and the remaining verbs to
``maps_command`` (see `Monitoring commands`_). Checkmk checks the permissions
and the target's visibility and hands the command to the monitoring core. The
SPA then re-fetches the states immediately and again 1.5 s later.

Daemon lifecycle
----------------

* ``omd config`` hook ``MAPS`` (default ``on`` in every edition). With ``off``,
  ``etc/init.d/maps`` exits without starting anything.
* ``etc/init.d/maps`` runs ``bin/cmk-maps-server``, which starts one
  **uvicorn** process on ``tmp/run/maps.sock``. Exactly one process by design: SSE
  subscribers, broadcast loops, caches and rate limiters live in process
  memory. Blocking Livestatus calls run in a thread pool of their connection
  (``MAPS_CONNECTION_POOL_SIZE``, 20), so a site that never answers holds
  only that pool and the default executor stays free. Federated queries share
  a few connections to the sites (``MAPS_MULTISITE_CONNECTIONS``, 4). A query
  that asks a slow site keeps its connection until the site answers or the
  query timeout ends; the other queries go on while a connection is free.
  The daemon starts before Apache (``rc.d/84-maps``).
* At start the daemon applies the log level, activates the configured
  connections (or the factory default, the site's own Livestatus) and refuses
  to start if no connection could be set up. It does not test connectivity at
  start, so an unreachable Livestatus shows up only in the first queries.
  **Changes to the log level, and a password changed in the password store,
  take effect only after** ``omd restart maps``; Activate Changes does not
  restart the daemon.
* Reload restarts the daemon. The log files are reopened after logrotate on
  their own. Stop sends ``SIGTERM``, which ends the open map streams; uvicorn
  waits up to 30 s for the other requests, the stop script 35 s before it kills
  the process group.

Deployment view
===============

Packaging
---------

The package ships as one wheel (``//packages/cmk-maps:wheel``, containing
``backend``, ``gui``, ``rest_api``, ``registration``, the shared layer and the
built-in icons) plus an OMD package (``omd/packages/cmk-maps``): the skel files
(init script, Apache drop-in, logrotate config), the
``rc.d/84-maps`` link, ``bin/cmk-maps-server`` and the ``omd config`` hook in
``lib/omd/hooks/MAPS``. Both are part of all five editions: community, pro,
ultimate, ultimatemt and cloud (see ``omd/BUILD``). Unlike NagVis, which is excluded from
cloud, Maps ships there too. The SPA ships inside the ``cmk-frontend-vue``
bundle; there is no separate frontend artifact.

Site integration
----------------

* **Apache drop-in** ``etc/apache/conf.d/00_maps.conf``: loads ``mod_proxy``
  and ``mod_proxy_http`` if needed, proxies ``check_mk/maps/api`` to the Unix
  socket, and adds the two ``Alias`` es with ``Options -Indexes``,
  ``Require all granted`` and the sandbox CSP. It contains no authentication
  directive of its own.
* **Site Apache** runs the prefork MPM with at most 64 worker processes. Every
  open SSE stream holds one of them, hence the stream limits above. The system
  Apache in front of the site proxies with a 120 s timeout. The daemon writes a
  keep-alive comment to an idle stream every 5 s: it keeps open streams under
  that timeout, and both Apaches notice a closed browser tab only when they
  write, so its worker is freed after 7 to 25 s.
* **Logs** in ``var/log/maps/`` are rotated by OMD's logrotate (seven
  generations).

Developer deploy
----------------

``cmk-dev-deploy`` restarts the ``maps`` service and reloads Apache when it
deploys the wheel, so a developer deploy does not leave a stale daemon behind.
Changes to the skel files (Apache drop-in, init script) are not deployed by the
wheel.

Update from OrbVis
------------------

On update, ``cmk.maps.migration.legacy_maps`` (update action
``migrate_legacy_maps``) imports the boards of an OrbVis installation into
the pagetype store. It owns the update side (owner, roles, outcome
record); reading and translating the OrbVis files is
``cmk.maps.gui.legacy_maps``:

* Source: ``var/orbvis/boards/<name>.json`` (one global namespace, no owner),
  icons from ``var/orbvis/images``, backgrounds from
  ``var/orbvis/boards/backgrounds``.
* Each board becomes a published map owned by an administrator: ``cmkadmin``
  if it holds the built-in ``admin`` role (locked or not, as visibility and
  editing follow the owner's roles), else the first (by name) non-automation
  user with that role, unlocked users preferred, with a warning that deleting
  that user removes the maps (pagetypes cannot change an owner). Without such a
  user the migration is postponed with a warning.
* Roles that could see a board in OrbVis (``orbvis.use`` and
  ``orbvis.view_all`` or ``orbvis.view_<board>``) get the same answer for the
  map's ``map.<name>`` permission.
* Icons and backgrounds are copied into ``var/maps`` after the same file-name
  and content (magic bytes) checks as uploads, but without the upload size
  limits. An icon never overwrites a different existing file; on a name clash
  it is stored as ``<name>-2`` and so on. The icon library is copied with the
  first board that migrates, each icon once: the name it got is recorded, so an
  icon deleted or replaced in Maps afterwards stays that way. A board migrated
  later refers to the recorded name and, if the file is gone, keeps the
  reference without the image, like a map whose image was force-deleted.
* Connections (``var/orbvis/connections.json``) are not migrated. A board's or
  object's connection to this site's Livestatus socket, or to an ID OrbVis did
  not know, becomes the site's own ``cmk_<site>``. Any other connection keeps
  its ID and is logged with a warning, so a connection of that ID can be added
  in the Maps settings.
* Every board is validated against the REST model before it is stored. A board
  named like a built-in map or another user's map becomes ``<name>_legacy``,
  its name shortened so the suffix fits, since a map name carries one
  ``map.<name>`` permission for all owners; one named like a map of the owner
  does too, so a board added later is not lost. If that name is taken too, a
  number follows: ``<name>_legacy2``.
  A board that does not validate is logged with a warning and can be brought
  over with *Import map…*.
* A geo bundle is bound by its hosts alone: the Livestatus filter OrbVis
  stored next to them is left out. A bundle with more hosts than Maps takes,
  or none it takes, becomes a dynamic group with that filter instead, unless
  it is a location bundle on a board that places hosts automatically: hosts
  at its coordinates join it.
* OrbVis's demo boards are not migrated. They are the only read-only boards:
  OrbVis seeded them itself and refused edits to them.
* A run lists its boards behind the owner's maps, in the order the boards had
  among themselves.
* The OrbVis files are left alone. The outcome per board and per icon is
  recorded in ``var/maps/legacy_maps_migration.mk``, so a re-run only looks at
  new boards and icons. A board that could not be migrated is not recorded:
  every update tries it again and says so, until its file is fixed or removed.
  An icon that could not be copied is tried again in the same way. Before
  storing, a run notes the name each board is stored as (``pending``); a run
  stopping after the maps were stored is settled by the next, which finds the
  map under that name.

Update from NagVis
------------------

On update, ``cmk.maps.migration.nagvis_maps`` (update action
``migrate_nagvis_maps``) imports the maps of the site's NagVis into the
pagetype store, after the OrbVis boards. Reading the NagVis files is
``cmk.maps.gui.nagvis_maps``, which translates each map with the ``.cfg``
import of the editor:

* Source: ``etc/nagvis/maps/<name>.cfg``; backgrounds and shapes from
  ``userfiles/images/maps`` and ``userfiles/images/shapes`` below
  ``local/share/nagvis/htdocs``, then ``share/nagvis/htdocs``; rotation pools
  from ``etc/nagvis/conf.d/*.ini.php`` and ``etc/nagvis/nagvis.ini.php``, read
  in that order as NagVis does.
* Owner, names, validation and retries follow the OrbVis migration, so a map
  named like a board the OrbVis migration just stored becomes
  ``<name>_legacy``. A character Maps does not take
  in a name becomes ``_``, as in the editor's import. The outcome per map is
  recorded in ``var/maps/nagvis_maps_migration.mk``, together with the owner
  and name it was last stored as (``migrated_as``).
* ``cmk-migrate-maps`` (``cmk.maps.migration.cli``) runs the same
  migration on a running site, optionally for given maps only. With ``-f`` it
  migrates recorded maps again: one whose ``migrated_as`` map still exists
  among the owner's maps replaces it under its name, also if it was changed
  in Maps since; any other is migrated like a new one, so a map that existed
  before the migration is never replaced. As the site runs, it adds a pending
  change instead of the update's forced sync, so the next activation brings the
  maps and role permissions to the sites. On a remote site it does nothing and
  points to the central site.
* Visibility: NagVis shows a map to roles with ``nagvis.*_*_*`` or
  ``nagvis.Map_view_*``, and to roles with ``nagvis.Map_view`` whose user is in
  a contact group listing the map (``nagvis_maps``). Maps requires both the
  ``map.<name>`` permission and the publishing, so a map listed by a contact
  group is published to those groups and granted to both kinds of roles, and
  one listed by none is published to all and granted to the first kind. Where
  that hides the map from roles that saw it in NagVis, the update output says
  so; it never shows a map to more users. NagVis' rights to edit and delete
  maps are not carried over, as the migrated maps belong to the owner: a role
  that sees a migrated map and had such a right without the matching
  permission for foreign maps is named. With an authorisation module other
  than ``CoreAuthorisationModMultisite`` the maps stay private to the owner.
* Shapes are copied into the image library like uploads; an identical file of
  the same name is reused. Their names are settled while the maps are
  prepared, the files added right before the maps are stored, so a run
  stopping after the store leaves no map without its shapes; a failed store
  removes the ones it added. Those of a run stopped before the store stay and
  are reused by the next; they are left over only if no later run stores the
  maps showing them. A background is stored as the map's own. A file
  that is missing or not a supported image, GIF shapes among them, keeps its
  reference without the image.
* A map takes part in each pool that lists it. A pool interval other than
  Maps' 60 seconds becomes the map's ``rotation_interval``, the shortest one
  where its pools differ. URL entries of a pool are left out and named.
* A run lists its maps behind the owner's maps: the maps of the pools first,
  in their NagVis order, as a pool rotates in the order of the map list, then
  the others. A pool whose order conflicts with a pool before it by name keeps
  no order of its own. A map that replaces an earlier result keeps its place in
  the list; a map a later run adds goes behind, within its pool too. A run
  names each pool it touches that does not rotate in its NagVis order.
* NagVis keeps the objects of a geographic map outside the ``.cfg``: those of
  worldmaps in a table they all share, the hosts of a geomap in a location
  file. The update reads these files once and migrates the objects at their
  coordinates, with the templates of the map file applied; a geomap is framed
  around its hosts as NagVis frames it. The editor's import has only the
  ``.cfg`` and yields the framed map without objects.
* A NagVis dynamic map of hosts or services becomes a static map with one
  grid. The members moved off the grid stay as objects pinned out of it.
  Group dynamic maps, and dynamic maps combined with an automap or a
  geographic map, get no grid and are named.
* What the ``.cfg`` import cannot carry over, such as custom gadgets or
  NagVis template files, is named per map with the number of objects it
  affects and what to do about it; the editor's import shows the same notes.

Touchpoints in the core
=======================

Beyond the package itself, Maps adds or uses a few extension points in the
core, each generic rather than Maps-specific:

* ``GuiFeaturePlugin`` / ``RegistrationContext``
  (``cmk.gui_plugins.internal``) and the ``_FEATURE_PLUGIN_MODULES`` list in
  ``cmk.gui.main_modules``.
* The OpenAPI spec edition modules (``cmk/gui/openapi/spec/editions/``), which
  register the Maps permissions, ``MapPage`` and endpoint families.
* ``MonitorMenuTopicRegistry`` (``cmk.gui.sidebar``): feature modules
  contribute topics to the Monitor menu instead of the core menu builders
  importing them, like ``FolderMenuEntryRegistry`` /
  ``HostActionMenuRegistry``. The views snap-in and the reporting snap-in
  consume it.
* ``DomainType`` / ``CmkEndpointName`` literals
  (``cmk.gui.openapi.restful_objects.type_defs``): the new domain types and
  link relations.
* ``cmk.gui.graphing``: ``translated_names_and_scales`` is exported for the
  metric-info endpoint.
* ``cmk.gui.livestatus_utils.commands.force_schedule``: an optional
  ``site_id``, so a reschedule reaches the right site.
* ``cmk.gui.global_settings``: the settings page reuses the global settings
  editor (``central_settings``, ``render_settings_page``).
* GUI hooks: ``sites-saved`` writes ``sitespecs.mk``, ``pre-activate-changes``
  writes ``sitespecs.mk`` and ``folder_perms.mk``.
* ``cmk.update_config``: the update actions that run the OrbVis and NagVis
  migrations of ``cmk.maps.migration``, which also write role permissions.

Risks and technical debts
=========================

* The daemon reads the log level only at start. Changing it in the Maps
  settings needs ``omd restart maps``.
* The single-worker model caps vertical scalability. Scaling out needs the
  process-local state (SSE subscribers, caches, rate limiters) to move behind a
  shared broker first. Each open stream also holds one of the 64 site Apache
  workers.
* The SSE stream carries no ``Last-Event-ID`` / ``retry:``. A reconnect is a
  cold start and the client reconverges from a full state. This is deliberate:
  the server keeps no per-client history, and a slow client is disconnected
  rather than silently left stale.
* Uploads are base64 in a JSON body (~33 % overhead). The REST framework has a
  seam for other media types, but nothing in the tree drives it yet. Worth
  revisiting once the framework grows a multipart path.
* The GUI normalizes the Livestatus site specs and writes them to
  ``sitespecs.mk`` (``cmk.maps.gui._sites``); the daemon only reads them back.
  The socket encoding reuses ``cmk.gui.sites.encode_socket_for_livestatus``
  (as the NagVis backend writer does). A small residual mirror remains:
  ``_for_livestatus`` sets the proxy-cache / TLS hint locally rather than
  widening the ``cmk.gui.sites`` API for this single caller.
* ``cmk.bi`` is still on the daemon's ``module_layers.toml`` allow-list,
  although the daemon no longer imports it.
* Map CRUD takes the Setup lock but writes no audit log entry and creates no
  pending change; a saved map reaches remote sites only when some other change
  is activated.

See also
========

* :doc:`sec-boundaries`: the site-wide security promise
* :doc:`arch-comp-nagvis`: the older map component
* :doc:`arch-comp-apache`: the site Apache
* ``packages/cmk-maps/README.md``: package overview and build commands
