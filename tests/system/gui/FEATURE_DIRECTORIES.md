# Feature directories for the GUI E2E tests

Status: **agreed** in review (CMK-41815, CMK-41816; epic CMK-41814). The rules
below become the "Directory structure" section of the GUI E2E guideline, and
the tests are moved per component.

## Goal

One directory per UI feature area, so tests are easy to find, have clear code
owners, can get focused CI jobs and can be run locally on their own. This is a
staging step towards `tests/system/<feature>/` (see
`tests/system/README-test-suite-organization.md`).

## Rules

- `tests/system/gui/` contains exactly **one level** of feature directories.
  No nesting below a feature directory.
- Each feature directory belongs to one component. Its `OWNERS` file references
  the `component_owners/<component>/OWNERS_DEFINITION` of that component, so the
  component owners own its tests. QA owns the framework (`testlib/` and the
  shared fixtures).
- Every test belongs to exactly one component. A module whose tests cover
  several components is split, and each part moves to the feature directory of
  its component.
- A module that imports proprietary code lives in
  `non-free/tests/system/gui/<feature>/`. The feature name is the same as on the
  free side.
- The edition is handled by the `skip_if_edition` / `skip_if_not_edition`
  markers, never by directories. `pro/`, `ultimate/` and `cloud/` go away.
- Fixtures used by one feature live in that feature's `conftest.py`. Fixtures
  shared across features come from a plugin module that both
  `tests/system/gui/conftest.py` and `non-free/tests/system/gui/conftest.py`
  register.
- Support directories that are not features: `testlib/` (page objects and
  helpers), `data/` (agent dumps) and `docs/`.
- Each feature directory can be run on its own:
  `tests/run_tests.sh test-system-gui <feature>`. This target does not exist
  yet: today `test-system-gui` always runs the whole `tests/system/gui/`
  directory. The feature argument is added as part of the move (CMK-41817).

## The mapping

The mapping is kept in [`feature_areas.json`](feature_areas.json), so that the
completion metrics of all GUI E2E epics can read it:

- `feature_areas`: each feature directory with its `component`.
- `modules`: each test module with its current `path`, its `target` after the
  move, its `feature_area`, whether it is `non_free`, the other components it
  `also_touches`, and its `status`. A status is `agreed`, or `split` when the
  module's tests are distributed to the feature directories of the components
  in `also_touches`.

| Feature dir               | Component                          | Free modules | Non-free modules |
| ------------------------- | ---------------------------------- | ------------ | ---------------- |
| `graphing/`               | graph_display                      | 7            | 5                |
| `dashboards/`             | dashboards                         | 1            | 1                |
| `notifications/`          | notifications                      | 2            | 1                |
| `plugins_aws/`            | plugins_aws                        | 2            | 0                |
| `plugins_azure/`          | plugins_azure                      | 1            | 0                |
| `plugins_gcp/`            | plugins_gcp                        | 1            | 0                |
| `opentelemetry/`          | opentelemetry_collector            | 0            | 3                |
| `telemetry/`              | telemetry                          | 0            | 3                |
| `user_management/`        | user_management_and_authentication | 6            | 1                |
| `monitoring/`             | ui_monitoring                      | 8            | 1                |
| `navigation/`             | navigation_and_sidebar             | 3            | 0                |
| `search/`                 | global_search                      | 1            | 0                |
| `setup/`                  | ui_setup                           | 4            | 0                |
| `distributed_monitoring/` | distributed_monitoring_liveproxyd  | 1            | 1                |
| `bi/`                     | business_intelligence              | 1            | 0                |
| `licensing/`              | licensing                          | 0            | 3                |
| `relay/`                  | relay                              | 0            | 3                |
| `ai/`                     | explain_with_ai                    | 0            | 1                |
| `mkp_manager/`            | mkp_tool                           | 0            | 1                |
| `synthetic_monitoring/`   | synthetic_monitoring               | 0            | 1                |
| `agent_bakery/`           | agent_bakery_updater               | 1            | 1                |
| `security/`               | security                           | 2            | 0                |
| `backup/`                 | site_management_omd                | 1            | 0                |
| `diagnostics/`            | diagnostics                        | 1            | 0                |
| `werks/`                  | cmk_werks                          | 1            | 0                |
| `getting_started/`        | getting_started                    | 1            | 0                |
| `product_usage/`          | product_usage_analytics            | 1            | 0                |
| `piggyback/`              | piggyback                          | 1            | 0                |

## Alignment with the QA mapping (CMK-32394)

CMK-32394 asks QA to map every E2E test to one primary component, and to flag
the tests that span many components. This mapping serves both tickets:

- **Primary component.** Each module has exactly one primary component: the
  component of its feature area.
- **Existing owners respected.** Today's `per-file` OWNERS rules are kept, for
  example `test_welcome.py` → getting_started and `test_mobile.py` →
  ui_monitoring.
- **Tests spanning several components.** The tests of `test_hosts` (setup and
  monitoring), `test_rules` (setup and graphing) and `test_services`
  (monitoring and graphing) are distributed to those components.
  `test_activate_changes_slideout` stays with navigation only, as it validates
  the slideout.
- **Plugin quick setups.** The AWS, Azure and GCP quick setup tests belong to
  their plugin components (`plugins_aws/`, `plugins_azure/`, `plugins_gcp/`),
  not to quick_setup. The quick setup tests of other features stay with that
  feature, for example the OpenTelemetry quick setup in `opentelemetry/`.
- **Relay.** The relay host tests validate relay features first, so they
  belong to `relay/`.
- **Granularity.** QA maps per test function. Modules are broken down along
  the component hierarchy first, so each test function ends up in the
  directory of its component.

## Decisions

1. **Ownership.** The component owners own the E2E tests of their feature
   areas, through the `OWNERS` file of each feature directory. QA owns the
   framework.
2. **Uncertain placements.** The placements that were open are agreed as
   proposed: signature keys → agent_bakery, backup → site_management_omd,
   piggyback hub settings → piggyback, telemetry alerts, custom services and
   the metrics permission → telemetry, data-backend graph source → graphing,
   activate-changes slideout → navigation, user menu → user_management.
3. **Small directories.** Every component keeps its own directory, also with a
   single module. A small directory shows the component owners where test
   coverage may be missing.
4. **Name clash.** The cloud and ultimate `test_hosts_relay.py` are merged into
   one module in `non-free/tests/system/gui/relay/`. Edition-specific tests use
   the markers.
5. **Edition CI jobs.** Today the pro job (`test-system-gui`) runs all of
   `tests/system/gui/`, so it also runs `gui/nonfree/pro/`. Once those modules
   move to `non-free/tests/system/gui/`, the pro job has to run both trees, or
   it stops running them. The ultimate and cloud jobs, which today only run
   `gui/nonfree/`, also run both trees, and the markers decide which tests
   apply.
