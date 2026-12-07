==========================================================
Site import filter: license options and feature flags
==========================================================

TL;DR
=====

Modules of a wheel whose *gates* are closed are not importable in the site.
A wheel declares its gates once, as entry-point groups in its ``py_wheel``:
the license options it belongs to (``cmk.license_options.<option>``) and the feature flags it is hidden behind (``cmk.flags.<flag>``).
At the start of every site Python process, ``sitecustomize.py`` decides which options and flags are disabled and installs the filter.

Introduction and goals
======================

Today, "what a site can do" is decided at build time:
Checkmk is packaged once per edition, and a Pro package simply does not contain Ultimate code.

The goal is to get away from that.
Eventually we want to ship **a single enterprise build** and let the applied license alone decide which features a site is entitled to:
the same installed package would behave as Ultimate, Pro or Community, and features such as the bakery, telemetry, the OTel collector, the relay, the extended cloud plugin families or agent registration could be switched on and off individually.
We are not there yet.
Editions are still separate packages, and the license options are currently derived from the edition alone.
The import filter is a preparatory step: it puts the enforcement mechanism in place now, so that code is already gated per option by the time the license becomes the source of truth.

The same mechanism serves a second, unrelated purpose:
unfinished work that lives in its own wheel can be merged and shipped while staying invisible, until its :doc:`feature flag <arch-comp-feature-flags>` is switched on, and the old implementation can stay in reach after the new one became the default.

The filter works at the lowest possible layer, the Python import system.
Code that belongs exclusively to a closed gate is **not importable** in that site, so it cannot register GUI pages, plugins, check functions, REST endpoints or cron jobs.
Ideally, this is the *only* gate a feature needs: when a feature's code is discovered rather than imported explicitly, a missing module is simply not there, and no runtime check is required anywhere.
Runtime checks remain for code shared between features (see `Interfaces`_), but a feature that needs them for its own code is a sign that it is not yet fully discoverable.

Requirements overview
---------------------

* One build, several entitlements: an Ultimate package must be able to run as Pro (and a Pro package as Community) without re-packaging, once the license is consulted.
* Fail closed by default: a wheel whose gate is closed must not reach any registry (plugin discovery, GUI registration, entry points) just because the files are on disk.
  This includes a missing or broken ``feature_flags.json``, which switches off all configurable flags.
  A derived flag follows from them, so a negated flag is on in that case.
* No per-feature boilerplate: package owners declare *which gates their wheel has* once, in the wheel, not in every module.
* A typo in a gate, or a gate that outlives its flag, must never block a wheel: unknown names fail open (see `Risks and technical debts`_).
* Do not break Python's own machinery (``importlib.metadata``, namespace packages, ``pip``-installed third party code in ``local/``).
* Stay cheap: the filter runs in every site Python process, so it uses only the standard library, and reading its inputs imports no pydantic.

Architecture
============

White-box overall system
------------------------

.. uml::

    package "Build time (Bazel)" {
        [Wheels, tagged with their gates\n(license options, flags)] as wheels
    }

    package "Python process start" {
        [Disabled license options\nand flags of the site] as disabled
        [Blocked files\n(all files of wheels\nwith a closed gate)] as blocked
        [Import filter\n(in front of every finder)] as filter
        wheels -[hidden]-> disabled
        wheels --> blocked : installed wheel metadata
        disabled --> blocked
        blocked --> filter
    }

    package "Business logic" {
        [Imports and\nplug-in discovery] as imports
        [Code that discovers files on disk\n(e.g. man pages, check catalog)] as ondisk
    }

    filter <.. imports : import
    blocked <.. ondisk : same set, by path

The mechanism has three parts:

1. **Tagging (build time).**
   A wheel carries one entry-point *group* per gate.
   Only the group is read; the entry point's name and value are irrelevant (by convention ``<distribution> = <top-level package>``).

   License option, example from ``non-free/packages/cmk-bakery/BUILD``::

       py_wheel(
           name = "wheel",
           distribution = "cmk-bakery",
           entry_points = {
               "cmk.license_options.bakery": ["cmk-bakery = cmk.bakery"],
           },
           ...
       )

   Feature flag, the same way::

       py_wheel(
           name = "wheel",
           distribution = "cmk-new-thing",
           entry_points = {
               "cmk.flags.exp_new_thing": ["cmk-new-thing = cmk.new_thing"],
           },
           ...
       )

   ``package_wheel`` (``bazel/rules/package_wheel.bzl``) unpacks the wheel into the site's ``site-packages``, so the ``*.dist-info`` directory (with ``RECORD`` and ``entry_points.txt``) is available at runtime.
   The filter only looks at distributions whose name starts with ``cmk-``, i.e. the ``cmk_*.dist-info`` directories (installers normalize the name).

   This is the *fine-grained* layer.
   The *coarse* layer is still build time: ``edition_deps`` in ``omd/BUILD`` selects per ``--cmk_edition`` which non-free ``pkg_tar`` targets are shipped at all (Community gets none).
   The import filter covers the remaining case: the wheel **is** installed, but its gate is closed.

2. **Deciding (site start-up).**
   ``sitecustomize.py`` composes the two inputs:

   * ``get_license_options(...).disabled()`` -- the disabled license options.
     Today the result is derived from the edition alone.
     The licensed edition is wired in but deliberately not yet consulted.
     It is read from ``var/check_mk/licensing/licensed_edition``, a summary written along with the license verification response, because parsing the full response needs pydantic and cryptography.
     Once this concept goes live a real license will downgrade an Ultimate install to Pro behavior.
   * ``cmk.flags.config.read(site_config_file(omd_root)).disabled()`` -- the declared flags not set to literal ``true`` in ``etc/check_mk/feature_flags.json``, and the derived flags that are off.
     A missing or broken file disables all configurable flags; a derived flag follows from them (e.g. a negation is on).

   ``cmk.ccc.import_filter.files_to_block`` scans ``sys.path`` for these directories and collects all files (from the wheel ``RECORD``) of every ``cmk-*`` distribution whose gates are closed (see `Gate rule`_).
   It reads ``entry_points.txt`` and ``RECORD`` directly rather than through ``importlib.metadata``:
   that would parse the metadata of every installed distribution, cmk or not, just to learn its name, which used to dominate the start-up time of every site Python process.

3. **Blocking (import time).**
   ``cmk.ccc.import_filter.install`` replaces each finder in ``sys.meta_path`` with a wrapper that delegates ``find_spec`` to the original and returns ``None`` (i.e. "not found") whenever the resulting spec's ``origin`` is one of the blocked files.
   The importing code sees a plain ``ModuleNotFoundError``.

Gate rule
---------

A ``cmk-*`` distribution is blocked if and only if

* it has license options and **all** of them are disabled, **or**
* **any** of its feature flags is disabled.

Only gates known to be off block a wheel: the filter is handed the disabled names, so a name that is not among them counts as open.

============================ ====================== =============== ==========
License options of the wheel Flags of the wheel     Site            Importable
============================ ====================== =============== ==========
(none)                       (none)                 any             yes
``bakery``                   (none)                 bakery disabled no
``bakery``, ``relay``        (none)                 relay enabled   yes
``bakery``, ``checkmk``      (none)                 bakery disabled yes
(none)                       ``exp_x``              ``exp_x`` off   no
(none)                       ``exp_x``, ``exp_y``   only ``exp_x``  no
(none)                       ``exp_gone``           any             yes
``bakery``                   ``exp_x``              ``exp_x`` on,   no
                                                    bakery disabled
============================ ====================== =============== ==========

Rationale:

* License options are *alternatives*: a wheel tagged with several options is needed by each of them, so any one keeps it.
* Flags are *restrictions*: unfinished work stays hidden until every flag it depends on is on.
  A flag can only take away; it never grants what the license forbids.
* Unknown names fail open: when a flag is removed after its feature is finished, its wheels become importable everywhere, and the leftover tag is harmless.
  The price is that a misspelled tag leaves the wheel ungated (see `Risks and technical debts`_).

Naming conventions
------------------

* License option groups mirror the field names of the model that decides them: ``cmk.license_options.<field of LicenseOptions>``.
* Flag groups are named after the package ``cmk.flags``: ``cmk.flags.<flag of ConfigurableFlags>``, e.g. ``cmk.flags.exp_new_thing``.
  The flags themselves are named as described in :doc:`arch-comp-feature-flags`.
  Renaming a group is safe: the dist-info is shipped with, and only read by, the same version.
* Wheel names (``distribution``) are not used for gating.
  They are unique (two wheels of the same name cannot be installed side by side), but coupling gates to them would tie wheel names to flag names, would not allow one flag to gate several wheels, and would silently gate any wheel whose name happens to match.
  Tags are explicit instead.

Where it lives
--------------

=========================================== =====================================================================
``cmk.ccc.import_filter``                   The generic mechanism: gate rule, file selection, finder wrapper,
                                            ``blocked_files()``. Knows the group names, nothing about licensing
                                            or flags.
``cmk.licensing.basics.options``            Which license options are disabled. ``cmk.licensing.basics`` holds
                                            only what this needs; no pydantic, no cryptography.
``cmk.flags.config``                        Which flags exist and which are off. No pydantic.
``omd/packages/Python/sitecustomize.py``    The composition, executed once per process.
=========================================== =====================================================================

The dependency closure of ``sitecustomize.py`` is pinned by ``//omd/packages/Python:sitecustomize_deps_test``.
Anything added there is imported by every Python process in the site, and cannot itself be gated.

Where it is installed
---------------------

``omd/packages/Python/sitecustomize.py`` is installed into ``lib/python3.X/`` of the OMD Python (see ``omd/packages/Python/BUILD.Python.bazel``) and is therefore executed by **every** interpreter start in a site: the GUI's WSGI workers, ``cmk``, cron jobs, the agent receiver, ``omd`` in site context, ad-hoc ``python3`` in a site shell.
The filter is only installed when ``OMD_ROOT`` is set; as root (``omd`` outside a site) nothing is filtered.

Do not confuse this file with the ``sitecustomize.py`` that the root ``BUILD`` generates for the *development venv*: that one only prepends the repository's ``packages/*`` to ``sys.path`` and installs no filter.
In a Git checkout nothing is blocked, regardless of license or flags.

Interfaces
----------

* ``cmk.ccc.import_filter.install(meta_path, blocked)`` and ``files_to_block(...)`` -- used once, by ``sitecustomize.py``.
* ``cmk.ccc.import_filter.blocked_files()`` -- the realpath-normalized files hidden by the filter installed in this process (empty if there is none), for code that walks the file system instead of importing: the man-page catalog in ``cmk --man`` / ``cmk -M`` (``cmk/plugins/checkmk/cli``) and the Setup check catalog (``cmk/gui/wato/pages/check_catalog.py``) pass it as ``blocked_paths`` to ``cmk.utils.man_pages``.
  Any new file-system based discovery of gated content must do the same, otherwise the GUI advertises checks the site cannot run.
* ``cmk.licensing.registry.is_option_enabled(omd_root, option)`` and ``get_license_options(...)`` -- the *runtime* counterpart for code that is shared between features and must branch on a license option (REST API schema restrictions, GUI fields, ``cmk.gui.main_modules.register``, the agent receiver's relay switch).
* ``cmk.flags.config.read(path)`` -- the runtime counterpart for feature flags (see :doc:`arch-comp-feature-flags`).

Rule of thumb: **whole wheels** are gated by tagging the wheel; **code paths inside shared wheels** are gated at runtime.

Runtime view
============

Gating a wheel by a license option
----------------------------------

1. Add the option to ``OptionName`` and ``LicenseOptions`` in ``options.py`` (including ``get_flag`` and each edition's defaults) or reuse an existing one.
2. Tag the wheel: add ``"cmk.license_options.<option>": ["<dist> = <top pkg>"]`` to the ``entry_points`` of its ``py_wheel``.
3. If several wheels are delivered under one option, tag them all with that option (see ``_FEATURE_BY_FAMILY`` in ``non-free/packages/cmk-plugins-nonfree/BUILD``: both Azure extended families carry ``cmk.license_options.azure_extended``).
   An untagged wheel is never blocked and silently leaks into lower editions.
4. Make sure the code that *uses* the wheel tolerates its absence: either it lives behind ``is_option_enabled``, or it is discovered dynamically (plugin families, GUI registration) and copes with a missing module.

Gating a wheel by a feature flag
--------------------------------

1. Declare the flag (see "Declaring a flag" in :doc:`arch-comp-feature-flags`).
2. Put the unfinished code into **its own wheel**.
   Code in a shared wheel (e.g. the main ``checkmk`` wheel) cannot be gated by the filter; use a runtime check there.
3. Tag the wheel: add ``"cmk.flags.<flag>": ["<dist> = <top pkg>"]`` to the ``entry_points`` of its ``py_wheel``.
4. As for license options, the code that uses the wheel must tolerate its absence.
5. Test the gate.
   Nothing checks the names in the tags, so a misspelled flag leaves the wheel importable for everybody.
   Whoever gates a wheel is responsible for a test that its modules are not importable in a site while the flag is off.
6. When the feature moves on to the next stage, follow "Moving a feature on" in :doc:`arch-comp-feature-flags`; when it is finished, remove the flag and the tag (see "Removing a flag" there).
   Until the tag is removed, it is harmless: the wheel becomes importable everywhere once the flag is gone.

Changing a flag restarts the whole site on activation, so every process picks up the new set of blocked files.

Semantics worth knowing
-----------------------

* **Namespace packages are never blocked.**
  A spec without ``origin`` (``cmk``, ``cmk.plugins``, ``cmk.gui.nonfree`` ...) is passed through, because several wheels contribute to it and it carries no functionality.
  Blocking happens at the first real file.
* **Blocking means "not found", not an exception.**
  Raising inside ``find_spec`` would abort plugin discovery for everybody; returning ``None`` lets ``importlib`` continue with the next finder and finally raise a normal ``ModuleNotFoundError`` in the importer.
* **``find_distributions`` is forwarded.**
  The wrapper copies the wrapped finder's ``find_distributions`` so that ``importlib.metadata`` (``version()``, ``entry_points()``) keeps working.
  Consequently the entry points of a blocked wheel are still listed; code that loads entry points must cope with the import failing.
* **Only finders present at start-up are wrapped.**
  A finder appended to ``sys.meta_path`` later (e.g. by a third-party import hook) is not filtered.
* **Only ``cmk-*`` distributions are considered.**
  Third-party wheels are never blocked, even though the path finder that serves them is wrapped.
  A ``cmk-*`` distribution installed under ``$OMD_ROOT/local/lib/python3`` is subject to the filter like any other.
* **Decided once per process.**
  The blocked files are computed at start-up. A flag change is picked up because activation restarts the site; a process that is not restarted keeps its view.
* **Not a security boundary.**
  ``python3 -S``, a manually constructed ``PathFinder``, or reading the files from disk bypass the filter.
  It exists to make the *default* behavior of a site correct and consistent, not to protect the code.
* **Edition detection falls back to Community.**
  ``cmk.ccc.version.edition`` returns ``COMMUNITY`` when no ``omd version`` can be read.
  This only matters in a site whose version cannot be determined; in a Git checkout the filter is not installed at all.

Debugging
---------

A ``ModuleNotFoundError`` for a module whose file exists on disk is the signature of this filter.
To check what is blocked:

.. code-block:: python

    # run as the site user, e.g. via ``python3 -`` in a site shell
    from cmk.ccc.import_filter import blocked_files

    for path in sorted(blocked_files()):
        print(path)

``python3 -S`` starts an interpreter without ``sitecustomize`` (and hence without the filter or the ``local/lib/python3`` path) for comparison.

Deployment view
===============

Nothing edition-specific is deployed for the filter itself: ``sitecustomize.py``, ``cmk-ccc``, ``cmk-flags`` and ``cmk-licensing`` are part of every edition.
The site-specific inputs are (a) which tagged wheels the package contains, (b) the site's edition and, in the future, license, and (c) ``etc/check_mk/feature_flags.json``.

Feature flags are not synchronized to remote sites (``needs_sync = False`` in ``packages/cmk-flags/cmk/flags/gui/global_config.py``), so a flagged wheel stays hidden on remote sites unless their own file enables it.

Risks and technical debts
=========================

* ``get_license_options`` ignores the licensed edition; the "Ultimate installed, Pro licensed" case is not yet live.
  The dependency is kept on purpose so the refactoring path stays open (see ``options.py``).
  Before it goes live, an update action has to create ``licensed_edition`` for sites that saved their verification response before the file existed.
* Nothing verifies that a wheel under ``non-free/`` carries a ``cmk.license_options.*`` tag at all; an untagged wheel is never blocked.
  Some options have no tagged wheel (they are runtime-only).
* Nothing checks the names in the tags: a misspelled option or flag leaves the wheel ungated.
  There is no central test for this; every consumer of the mechanism has to test that its own wheel is gated (see `Gating a wheel by a feature flag`_).
  Families in ``non-free/packages/cmk-plugins-nonfree`` whose name is no license option (e.g. ``checkmk``) carry a tag that never matches.
* Only code in its own wheel can be gated.
  Much of the GUI still lives in the monolithic ``checkmk`` wheel; e.g. the AI assistant (``exp_ai_assistant``) is gated at runtime only.
* The finder wrapper is unit tested against fake finders; system tests exercise it only implicitly.
  The composition in ``sitecustomize.py`` (``files_to_block_in_site``) is unit tested with a fake site and fake wheels.
* See also :doc:`arch-migrations` ("Packaging: non-free code out of the free module hierarchy") for the move of non-free code under ``non-free/`` that makes per-wheel tagging possible in the first place.
