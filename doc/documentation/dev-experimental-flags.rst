==================
Experimental flags
==================

An experimental flag is a site-wide, file-backed boolean that lets developers merge
unfinished work into the development and stable branches without exposing it to
users. Unlike a config option, it does not live forever: every flag names the
ticket that tracks its removal.

Design
======

The flags are persisted as JSON in ``$OMD_ROOT/etc/check_mk/feature_flags.json``.
``cmk.flags.config`` (``packages/cmk-flags/cmk/flags/config.py``) declares them and
imports no pydantic, only modules that ``sitecustomize.py`` loads anyway, so that
``sitecustomize.py`` can read them in every site Python process (see
:doc:`arch-import-filter`). Importing pydantic there would slow down every process
start.

* ``ConfigurableFlags`` declares each flag as an abstract property. It is the
  single source of truth for which flags exist.
* ``FlagConfig`` is a frozen dataclass with one ``bool`` per flag, off by
  default. ``write()`` stores it, ``read()`` loads it; ``disabled()`` names the flags
  that are not on. It may also hold derived flags, e.g. the negation of another
  flag, which are computed and never stored.
* ``FlagDescriptions`` (``packages/cmk-flags/cmk/flags/gui/descriptions.py``)
  describes each flag for the GUI: what it gates and the ticket tracking its
  removal.

Both ``FlagConfig`` and ``FlagDescriptions`` derive from ``ConfigurableFlags``, so
a flag that is missing in one of them fails type checking and instantiation.

.. uml::

    [GUI: Global Settings] as gui
    [ConfigDomainExperimentalFlags] as domain
    () "_pending_feature_flags.json" as pending
    () "feature_flags.json" as file
    [any reader] as reader

    gui ..> domain: writes via
    domain ..> pending: save()
    domain ..> file: activate()
    reader ..> file: read()

``ConfigDomainExperimentalFlags`` (``packages/cmk-flags/cmk/flags/gui/global_config.py``) is
the only writer of both files. Every other consumer only reads ``feature_flags.json``,
through ``cmk.flags.config.read``.

Visibility
----------

Who sees a flag in the "Experimental features" group of Global Settings depends on the
lifecycle stage of its feature, declared in ``FlagDescriptions``:

* ``UnfinishedFeature(ticket, description)`` -- work in progress. The toggle appears
  only on development sites, i.e. sites with the environment variable CMK_DEV=true
  (default: false). ``cmk-dev-install`` sets it (see the ``cmk-dev-site``
  repository), and so does the SaaS entrypoint on sites of Checkmk employees. The
  title is the flag name and the description is plain text; neither is localized.
* ``ExperimentalFeature(ticket, title, help)`` -- ready for users to try out. Every
  user sees the toggle, so ``title`` and ``help`` are localizable
  ``cmk.rulesets.v1.Title`` and ``Help``.

A hidden toggle is still registered, so flags already set in ``feature_flags.json``
stay in effect. On the Cloud edition the flags are exempt from the SaaS allow list
of global settings, so an experimental feature is shown to SaaS users as well.

Changing a flag still restarts the whole site, whatever its stage.

Changing a flag
---------------

Setting a flag is a two-stage write that follows the usual activate-changes flow:

1. Saving the setting in Global Settings writes the new state to
   ``$OMD_ROOT/etc/check_mk/_pending_feature_flags.json``. Nothing reads this file
   except ``ConfigDomainExperimentalFlags``, so the running site is unaffected.
2. Activating changes moves that file to ``feature_flags.json`` and then restarts
   the whole site.

Flags are read in many processes, and many of them, like the GUI registration
below, read a flag only once at startup. On activate changes the whole site
is restarted for experimental flags.

Distributed setups
------------------

Distributed setups are not supported yet. The flags are not synced to remote
sites, so remote sites always run with the default flags. Changing a flag on the
central site only affects the central site.

Usage
=====

Declaring a flag
-----------------

A flag is declared in three places. Type checking reports any of them you miss.

In ``packages/cmk-flags/cmk/flags/config.py``::

    class ConfigurableFlags[T](ABC):
        @property
        @abstractmethod
        def exp_new_monitoring_views(self) -> T: ...

    @dataclass(frozen=True)
    class FlagConfig(ConfigurableFlags[bool]):
        exp_new_monitoring_views: bool = False

In ``packages/cmk-flags/cmk/flags/gui/descriptions.py``::

    class FlagDescriptions(ConfigurableFlags[Feature]):
        exp_new_monitoring_views: Feature = UnfinishedFeature(
            ticket="CMK-12345",
            description="Enable the experimental new monitoring views.",
        )

The description makes the flag appear in the "Experimental features" group of
Global Settings on sites installed with ``cmk-dev-install``. To let users
try the feature, describe it as an ``ExperimentalFeature`` instead (see
`Visibility`_).

Reading a flag
---------------

::

    from cmk.flags import config as flags_config
    import cmk.utils.paths

    if flags_config.read(
        flags_config.site_config_file(cmk.utils.paths.omd_root)
    ).exp_new_monitoring_views:
        ...

A missing config file yields an all-off config, so it is safe to call before a site
has ever touched the setting. Call it fresh wherever the current state matters:
``FlagConfig`` is frozen per instance, but the backing file can change
between two calls.

Proven strategies for gating code
-----------------------------------

Gate registration in the GUI
~~~~~~~~~~~~~~~~~~~~~~~~~~~~

In the GUI, check the flag where the feature registers its pages, config variables
and other plugins, and skip the registration when the flag is off. Import the
feature module inside the gated branch, so that none of its code is loaded while the
flag is off::

    def register(page_registry: PageRegistry) -> None:
        ...
        if flags_config.read(
            flags_config.site_config_file(cmk.utils.paths.omd_root)
        ).exp_new_monitoring_views:
            from cmk.gui import new_monitoring_views

            new_monitoring_views.register(page_registry)

Registration runs only once, when a GUI process starts. This is safe because a
changed flag always restarts the whole site (see `Changing a flag`_).

Gate a whole wheel
~~~~~~~~~~~~~~~~~~

If the feature lives in its own wheel, tag the wheel instead of checking the flag
in code. The site import filter then makes the whole wheel unimportable while the
flag is off, so its plugins are not even discovered::

    py_wheel(
        name = "wheel",
        distribution = "cmk-new-monitoring-views",
        entry_points = {
            "cmk.flags.exp_new_monitoring_views": [
                "cmk-new-monitoring-views = cmk.new_monitoring_views",
            ],
        },
        ...
    )

Only declared flags can block a wheel; a misspelled or removed flag
leaves it importable. Nothing checks the tag for you, so add a test that the
wheel is not importable in a site while the flag is off. A missing or broken flag file switches off all configurable
flags, but a derived flag follows from them: a negated flag is then on. Code that uses the wheel must cope with its absence.
In a Git checkout nothing is filtered, so unit tests see the wheel regardless of
the flag. See :doc:`arch-import-filter` for the exact semantics.
