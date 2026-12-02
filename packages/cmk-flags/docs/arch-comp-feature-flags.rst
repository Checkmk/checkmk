=============
Feature flags
=============

A feature flag is a site-wide, file-backed boolean that hides a feature, or the old behavior it replaces, during one stage of its life cycle: while it is unfinished, while users try it out, while they can still go back to the previous behavior, or while it is deprecated (see `Lifecycle stages`_).
Unlike a config option, it does not live forever: every flag names the ticket that tracks its removal.
License options are not feature flags: they decide whether a customer may use a feature, not whether it is ready.

Design
======

The flags are persisted as JSON in ``$OMD_ROOT/etc/check_mk/feature_flags.json``.
The file always holds every declared flag:
a new site gets it from the sample config, and on every update the ``feature_flags`` update action (``cmk/update_config/plugins/actions/feature_flags.py``) adds newly declared flags with their defaults and drops undeclared ones.
Readers don't rely on that, as ``read()`` takes a missing key or a missing file as off.
The update action does: the one exception is that an existing site keeps its deprecated features, so the update action stores the newly declared flag of a ``DeprecatedFeature`` as on.
It tells the two cases apart by whether the site stores the flag already.
A site created after the deprecation stores it as off from the sample config, even if its flags were never saved, and keeps that value; without the sample config, it would get the deprecated feature on its first update.
A dedicated update action may switch it off again on sites that demonstrably don't use the feature (see `Moving a feature on`_).
``cmk.flags.config`` (``packages/cmk-flags/cmk/flags/config.py``) declares them and reads and writes their state.
It imports no pydantic, only modules that ``sitecustomize.py`` loads anyway, so that ``sitecustomize.py`` can read the flags in every site Python process (see :doc:`arch-import-filter`).

* ``ConfigurableFlags`` declares each flag as an abstract property.
  It is the single source of truth for which flags exist.
* ``FlagConfig`` is a frozen dataclass with one ``bool`` per flag, off by default.
  A flag that is not set and one that is switched off are the same.
  ``read()`` loads it, ``write()`` stores all declared flags, and ``disabled()`` names the flags that are not on.
  Only a literal ``true`` switches a flag on, and names of flags that are not declared (any more) are dropped.
  As a fallback, a missing key, or a missing or broken file, switches the configurable flags off; derived flags follow their configurable flag.
  ``FlagConfig`` may also hold the negation of a flag, which is computed and never stored (see `Flags are independent`_).
* ``FlagDescriptions`` (``packages/cmk-flags/cmk/flags/descriptions.py``) describes each flag: what it gates and the ticket tracking its removal.
  Responsibility for the removal follows that ticket (assignee and component).
  ``tests/qa_metrics/feature_flags`` exports the tickets nightly for Compass, which shows the overdue ones.

Both ``FlagConfig`` and ``FlagDescriptions`` derive from ``ConfigurableFlags``, so a flag that is missing in one of them fails type checking and instantiation.

The GUI integration lives in ``cmk.flags.gui``, a separate Bazel target that ``cmk.gui`` discovers as a ``GuiFeaturePlugin``.
It registers the config domain, generates one global setting per described flag, and registers a backup domain for the staged file.

.. uml::

    [GUI: Global Settings] as gui
    [ConfigDomainFeatureFlags] as domain
    () "_pending_feature_flags.json" as pending
    () "feature_flags.json" as file
    [any reader] as reader

    gui ..> domain: writes via
    domain ..> pending: save()
    domain ..> file: create_artifacts()
    reader ..> file: read()

``ConfigDomainFeatureFlags`` (``packages/cmk-flags/cmk/flags/gui/global_config.py``) is the only writer of both files.
Every other consumer only reads ``feature_flags.json``, through ``cmk.flags.config.read``.

Flags are independent
---------------------

Each flag gates one feature and does not depend on any other flag.
Every combination of flags is valid: code never combines flags (``a and b``), and no flag implies another.
Combinations are not tested, and a flag must be removable in one commit without touching the other flags.

The only exception is a negation pair, for alternative wheels and for fallbacks:
``FlagConfig`` may hold derived flags, each the negation of exactly one configurable flag.
It is computed and never stored, and it is neither in ``ConfigurableFlags`` nor in ``FlagDescriptions``, so the GUI shows only the configurable flag.
For example, the new implementation is a wheel gated by the flag, and the old one a wheel gated by its negation (see `Gate a whole wheel`_), so exactly one of the two wheels is importable.
Or the flag of a feature that became the default is the negation of its fallback flag (see `Moving a feature on`_).
There are no other derived flags: no ``and`` or ``or``, and no derived flag built on another derived flag.
Removing the configurable flag removes its negation in the same commit.

Lifecycle stages
----------------

``FlagDescriptions`` declares the lifecycle stage of each feature.
Every flag is off by default, whatever its stage.
The toggles of all stages are in the "Feature switches" group of Global Settings.
The stage decides who sees a toggle there:

* ``UnfinishedFeature(ticket, description)`` -- work in progress.
  The toggle appears only on development sites, i.e. sites with the environment variable ``CMK_DEV=true``.
  ``cmk-dev-site`` (``packages/cmk-dev``) writes it to the site's ``etc/environment``, and so does the SaaS entrypoint on sites of Checkmk employees.
  The title is the flag name and the description is plain text; neither is localized.
* ``ExperimentalFeature(ticket, title, help)`` -- ready for users to try out.
  Every user sees the toggle, so ``title`` and ``help`` are localizable ``cmk.rulesets.v1.Title`` and ``Help``.
* ``FallbackToPrevious(ticket, title, help)`` -- the new behavior is the default, and users can go back to the previous one, in case the new implementation misses something.
  Every user sees the toggle.
  It is a new flag; the feature's own flag becomes its negation (see `Moving a feature on`_).
* ``DeprecatedFeature(ticket, title, help)`` -- kept for existing sites until it is removed.
  Every user sees the toggle.
  It is a new flag, off by default like every flag, so new sites don't get the feature; the update action switches it on for existing sites, unless they demonstrably don't use the feature.

Unfinished features are internal; the other stages are customer-facing.
Code reads only the value of a flag, never the stage of its feature: the stage decides who can switch the flag, not how the feature behaves.

A hidden toggle is still registered, so flags already set in ``feature_flags.json`` stay in effect.
On the Cloud edition the flags are exempt from the SaaS allow list of global settings, so the toggles of all customer-facing stages are shown to SaaS users as well.

Changing a flag
---------------

Setting a flag is a two-stage write that follows the usual activate-changes flow:

1. Saving the setting in Global Settings writes the new state to ``$OMD_ROOT/etc/check_mk/_pending_feature_flags.json``.
   Nothing reads this file except ``ConfigDomainFeatureFlags``, so the running site is unaffected.
   Discarding the pending changes reverts this file.
2. Activating changes moves that file to ``feature_flags.json`` (in ``create_artifacts()``) and then, if the active flags changed, restarts the whole site.

Flags are read in many processes, and many of them, like the GUI registration below, read a flag only once at startup.
That is why a changed flag restarts the whole site, whatever the stage of its feature.

Distributed setups
------------------

Distributed setups are not supported yet.
The flags are not synced: each site keeps its own flag files, and changing a flag on the central site only affects the central site.

Compatibility
-------------

* The flag names are the keys in ``feature_flags.json``, so a flag keeps its state over an update.
  Renaming a flag is a removal plus a new flag: the old key is dropped and the new flag starts off.
  A flag that exists on several branches must have the same name on all of them.
* The ident of the config domain, ``feature_flags``, is the only name that crosses site boundaries:
  the central site sends it to the remote sites during activation, and a remote site that does not know it fails the activation.
  Renaming it needs ``ABCConfigDomain.previous_idents()``.

Usage
=====

Declaring a flag
----------------

Name the flag ``exp_<feature>``.
A fallback flag is named ``<flag>_fallback``, and the flag of a deprecated feature ``deprecated_<feature>`` (see `Moving a feature on`_).
A flag is declared in four places, and type checking reports any of them you miss.

In ``packages/cmk-flags/cmk/flags/config.py``::

    class ConfigurableFlags[T](ABC):
        @property
        @abstractmethod
        def exp_new_monitoring_views(self) -> T: ...

    @dataclass(frozen=True)
    class FlagConfig(ConfigurableFlags[bool]):
        exp_new_monitoring_views: bool = False

In ``packages/cmk-flags/cmk/flags/descriptions.py``::

    class FlagDescriptions(ConfigurableFlags[Feature]):
        exp_new_monitoring_views: Feature = UnfinishedFeature(
            ticket="CMK-12345",
            description="Enable the experimental new monitoring views.",
        )

The description makes the flag appear in the "Feature switches" group of Global Settings on development sites.
To let users try the feature, describe it as an ``ExperimentalFeature`` instead (see `Lifecycle stages`_).

In ``tests/testlib/system/feature_flags.py``, so that system tests can switch it (see `Testing a gated feature`_)::

    class _FlagNames(ConfigurableFlags[FlagName]):
        @property
        @override
        def exp_new_monitoring_views(self) -> FlagName:
            return FlagName("exp_new_monitoring_views")

Reading a flag
--------------

::

    from cmk.flags import config as flags_config
    import cmk.utils.paths

    if flags_config.read(
        flags_config.site_config_file(cmk.utils.paths.omd_root)
    ).exp_new_monitoring_views:
        ...

``read()`` does not fail: should the file be missing, e.g. in a process that starts before the sample config is created, all configurable flags are off.
Call it fresh wherever the current state matters: ``FlagConfig`` is frozen, but the file can change between two calls.

Reading a flag in a shell script
--------------------------------

Shell scripts, e.g. the init scripts in ``skel/etc/init.d``, use ``cmk-flags`` (``packages/cmk-flags/cmk/flags/cli.py``) instead of parsing the file themselves::

    if "$OMD_ROOT/bin/cmk-flags" enabled exp_new_monitoring_views; then
        ...
    fi

It exits with 0 if the flag is on and 1 if it is off.
Derived flags can be queried as well (see `Flags are independent`_).
It exits with 2 on any error (a flag that is not declared, ``OMD_ROOT`` unset or empty, wrong usage) and names the problem on stderr.
Test for 0 (``if cmk-flags enabled ...``), not for "not 1", so that an error, e.g. a misspelled or removed flag, counts as off.
The command is the wheel's console script, so it runs ``read()`` in the site Python, and the parsing rules and the file name stay in ``cmk.flags.config``.
``jq`` is not used: it is no dependency of the Checkmk package, so it may be missing on a customer system.

Gating code
-----------

Gate registration in the GUI
~~~~~~~~~~~~~~~~~~~~~~~~~~~~

In the GUI, check the flag where the feature registers its pages, config variables and other plugins, and skip the registration when the flag is off.
Import the feature module inside the gated branch, so that none of its code is loaded while the flag is off::

    def register(page_registry: PageRegistry) -> None:
        ...
        if flags_config.read(
            flags_config.site_config_file(cmk.utils.paths.omd_root)
        ).exp_new_monitoring_views:
            from cmk.gui import new_monitoring_views

            new_monitoring_views.register(page_registry)

Registration runs only once, when a GUI process starts.
This is safe because a changed flag always restarts the whole site (see `Changing a flag`_).

Gate a whole wheel
~~~~~~~~~~~~~~~~~~

If the feature lives in its own wheel, tag the wheel instead of checking the flag in code.
The site import filter then makes the whole wheel unimportable while the flag is off, so its plugins are not even discovered::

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

Nothing checks the tag: a misspelled flag leaves the wheel importable, so test that the wheel is not importable in a site while the flag is off.
Code that uses the wheel must cope with its absence.
To replace an old wheel with a new one, gate the old wheel by the negation of the flag (see `Flags are independent`_).
See :doc:`arch-import-filter` for the exact semantics.

Moving a feature on
-------------------

* **Unfinished to experimental:** describe the flag as an ``ExperimentalFeature`` instead of an ``UnfinishedFeature``.
  Its value doesn't change.
* **Experimental to the default, with a fallback:** the stored value of a flag never changes when its description does, so switching the feature on for existing sites needs a new flag.
  Declare ``<flag>_fallback``, described as ``FallbackToPrevious`` and off like every flag.
  The feature's own flag leaves ``ConfigurableFlags`` and ``FlagDescriptions`` and becomes its negation in ``FlagConfig``::

      @dataclass(frozen=True)
      class FlagConfig(ConfigurableFlags[bool]):
          exp_new_monitoring_views_fallback: bool = False
          exp_new_monitoring_views: bool = field(init=False)

          def __post_init__(self) -> None:
              object.__setattr__(
                  self, "exp_new_monitoring_views", not self.exp_new_monitoring_views_fallback
              )

  ``FlagConfig`` is frozen, so a plain assignment in ``__post_init__`` would raise ``FrozenInstanceError``; ``object.__setattr__`` is how the dataclasses documentation sets a field of a frozen class.
  Being frozen keeps the derived flag in step with its fallback flag: nothing can change one without the other.
  A field, unlike a property, is in ``fields()``, so ``disabled()`` and ``cmk-flags`` see it.
  The code that reads ``exp_new_monitoring_views``, shell scripts that query it, and the tag of a gated wheel stay as they are.
  If the old implementation is a wheel gated by the negation of the flag, drop that derived flag and tag the old wheel ``cmk.flags.<flag>_fallback`` instead: ``<flag>`` is derived itself now, and there is no derived flag built on another derived flag.
  On update, the stored value of the old flag is dropped and the fallback flag is added as off: every site gets the new behavior, and can go back to the previous one.
* **To the standard:** remove the flags in one commit (see `Removing a flag`_).
* **Deprecation:** a feature that is part of the standard gets a new flag ``deprecated_<feature>``, described as ``DeprecatedFeature``.
  Gate the feature by it like any other.
  The update action switches the flag on for existing sites, while new sites store it as off from the sample config.
  If the configuration of a site can show whether it uses the feature, add a dedicated update action that switches the flag off on sites that demonstrably don't use it.
  When in doubt, it leaves the flag on: switching off a feature that is in use breaks the site.
  It must sort after the ``feature_flags`` action (``sort_index`` 15), as only that one stores the new flag.
  Like every writer of the flag files, it goes through ``ConfigDomainFeatureFlags``: it rewrites the active file, and the staged file only if that exists.
  It runs on every update and doesn't ask who switched the flag on: a deprecated feature that isn't used has no reason to be on.
  An admin who switches it on again without using the feature gets it switched off by the next update.
  "Not used" includes pending changes: an admin who switches the flag on to configure the feature may not have activated that configuration yet.
  The action is removed together with the flag.

Testing a gated feature
-----------------------

System tests switch a flag with ``feature_flag`` from ``tests/testlib/system/feature_flags.py``::

    from tests.testlib.system.feature_flags import feature_flag, FLAGS

    @pytest.fixture(name="new_views_site", scope="module")
    def _new_views_site(site: Site) -> Iterator[Site]:
        with feature_flag(site, FLAGS.exp_new_monitoring_views, enabled=True):
            yield site

It writes the flag file and restarts the site, as activating the change does, and restores both on exit.
It does not go through the REST API, which refuses to change a flag whose toggle is hidden.
Every test that does not switch a flag runs on a site with all flags at their defaults.

Test both states of the flag explicitly, the feature while it is on and its absence while it is off.
Do not rely on the default: it changes over the lifecycle of the feature, e.g. when a safety net is switched on by default.
A changed flag restarts the site, so prefer module-scoped fixtures.

Removing a flag
---------------

When the feature is finished (or dropped), remove the flag from ``ConfigurableFlags``, ``FlagConfig``, ``FlagDescriptions`` and the ``_FlagNames`` of the system tests, together with the code paths that check it and any ``cmk.flags.<flag>`` tag of a wheel.
Type checking then reports every test that still switches the flag: drop the switch from the tests of the feature while it is on, and delete the tests of its absence.
Close the ticket of the flag.
On update, the ``feature_flags`` update action drops the key from the flag files of existing sites.
