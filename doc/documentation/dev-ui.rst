==============
UI development
==============

How UI code in this repository is structured and where it is heading. Much of
the existing GUI predates this and renders HTML from Python. Don't take that
code as a model for new work: follow this page, and where the two disagree,
this page wins.

This page describes how new pages and features are built. Changes to existing
code can stay in the mechanism that code already uses: a Python-rendered page
can be changed in Python, a feature under ``cmk-frontend-vue/src`` can be
extended there. Wherever possible, though, a change should move the code
towards the model described here.

The model
=========

Python handles requests and provides data. Vue renders everything the user
sees.

* A page's Python code renders one custom element and passes it typed data.
  It builds no markup and calls no JavaScript.
* After the page has loaded, Vue talks to the backend through the REST API.
* A feature keeps its Python, its Vue code, the types both share and its tests
  in one package. It depends on libraries, never on other features or on the
  application.

Packages
========

::

    cmk-ui-library      building blocks and framework utilities
          ^
    <feature packages>  one per feature: Python, Vue, shared typing, tests
          ^
    cmk-frontend-vue    the ui bundle: registers all features

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Package
     - Holds
   * - ``packages/cmk-ui-library``
     - ``components/``: the UX-approved building blocks (``CmkButton``, …).
       ``lib/``: i18n, REST clients, element registration.
   * - ``packages/<feature>``, ``non-free/packages/<feature>``
     - A feature. ``packages/cmk-profiling`` is the reference for the layout,
       not for its pages: ``cmk/`` (Python), ``frontend/`` (Vue),
       ``shared_typing/`` (schemas), ``tests/``.
   * - ``packages/cmk-frontend-vue``
     - The application: entry points, the translation catalog, and in
       ``src/<feature>`` the features that have not moved into a package of
       their own yet.
   * - ``packages/cmk-shared-typing``
     - Types shared across packages (form spec components, legacy hooks), the
       schemas of features still in ``cmk-frontend-vue``, and the types of the
       internal REST API.
   * - ``packages/cmk-web``
     - The Python page contract and HTML/URL helpers a feature can use without
       importing ``cmk.gui``.
   * - ``packages/cmk-frontend``
     - Legacy TypeScript and the theme SCSS. No new code.

New features get their own package; the steps are in
``packages/cmk-ui-library/README.md``. A feature package must not import
``cmk-frontend-vue`` (``@/…``). What it needs from there has to move into
``cmk-ui-library`` or a library package first, which is a migration of its
own. Until then, the feature can still go under
``cmk-frontend-vue/src/<feature>``.

Today ``cmk-frontend-vue`` builds every feature's Vue code into its bundles.
The target is one bundle per feature, loaded only on that feature's pages.

Build pages from the building blocks in ``cmk-ui-library/components`` before
writing markup and CSS of your own.

From Python to Vue
==================

#. Python renders the element:
   ``html.vue_component("cmk-<feature>-<name>", data=asdict(props))``.
#. The feature's ``frontend/elements.ts`` maps the tag to its root component
   (``CmkElements``). The top-level keys of ``data`` are that component's
   props.
#. The props type is generated for both sides from one JSON schema, see
   `Typing`_.

What crosses this boundary is data, in one direction, once per page load, if
at all. Prefer a component that takes no state from the page and fetches what
it shows through the REST API.

* **Data goes through the REST API.** Add a versioned endpoint
  (``cmk/gui/openapi/api_endpoints/README.md``); use the ``internal`` version
  for what only the UI needs. Call it with the typed client
  ``cmk-ui-library/lib/rest-api-client/client.ts``. Don't add ``AjaxPage``\ s
  or page endpoints that return JSON, and don't use ``lib/api-client.ts`` or
  ``lib/ajax.ts`` for new calls.
* **Vue owns the DOM it works with.** A component doesn't read or change
  elements that Python rendered (``document.querySelector``, element ids as a
  contract). Legacy pages do this, and it breaks whenever Python renders the
  page differently, for example read-only. Move the control into Vue or pass
  what the component needs as a prop.
* **Text is translated where it is rendered.** Vue uses ``usei18n()`` from
  ``cmk-ui-library/lib/i18n``; don't pass translated strings as props.

Python pages are moving off the request-global proxies (``html``,
``request``, ``user``, ``active_config``). A page built on
``cmk.web.pages.Page`` receives a ``PageContext`` and returns a
``PageContainer`` describing the page, its element rendered with
``HtmlBuilder.render_vue_component``; ``packages/cmk-werks/cmk/werks/web/``
shows the contract. Prefer it for pages in feature packages.

Typing
======

Types that cross the boundary are generated, never written twice.

.. list-table::
   :header-rows: 1
   :widths: 20 30 50

   * - Crossing
     - Source of truth
     - Generated
   * - Props of a custom element
     - JSON schema in the feature's ``shared_typing/``
     - Frozen dataclasses for Python and TypeScript types, by the
       ``shared_typing`` macro (``bazel/rules/shared_typing.bzl``)
   * - REST requests and responses
     - The endpoint's ``@api_model`` classes
     - ``cmk-shared-typing/typescript/openapi_internal``, which types the
       client and the msw handlers in tests

* A TypeScript interface that mirrors something Python produces is a bug
  waiting to happen. Generate it.
* New schemas go into the feature's package, not into ``cmk-shared-typing``.
* vite and vitest do not type-check. Types are checked by
  ``bazel build //<pkg>:<lib>_type_check``, and a type error fails the build.
  Green unit tests say nothing about types.
* A package is type-checked against the declarations of the packages it
  imports, so the types a package exports must be nameable.

Editions
========

* Non-free Vue code lives in ``non-free/packages/<feature>`` or, inside
  ``cmk-frontend-vue``, in a ``nonfree/`` directory. There, only code in a
  ``nonfree/`` directory may import non-free code; ESLint enforces it. The
  public repository contains neither.
* The build selects the community or the non-free set of elements
  (``mainElements.community.ts`` or ``nonfree/mainElements.ts``, chosen by
  ``select`` in the ``BUILD`` file). Don't add runtime stubs or "is it there"
  checks.
* Code outside ``nonfree/`` must not call REST endpoints that only exist in
  non-free editions: their types are missing in a checkout without the
  non-free sources, so the type check fails there.
* The same holds in Python. Community code doesn't name a non-free permission
  or mode and doesn't assume what an edition hook yields. Ask the registry the
  edition registers into, or pass the hook what it needs so the edition
  decides.
