# Feature directories for the GUI E2E tests

Status: **agreed** in review (CMK-41815, CMK-41816; epic CMK-41814). The rules
below become the "Directory structure" section of the GUI E2E guideline.

The bulk move happened with "tests: group gui system tests by feature"
(083eee9a9b2): every module now lives in a feature directory with its own
`OWNERS` file. What is left are the modules whose feature area differs from
their current directory, and the modules that are split across components.

## Goal

One directory per UI feature area, so tests are easy to find, have clear code
owners, can get focused CI jobs and can be run locally on their own. This is a
staging step towards `tests/system/<feature>/` (see
`tests/system/README-test-suite-organization.md`).

## Rules

- `tests/system/gui/` contains exactly **one level** of feature directories.
  Feature directories are not nested. Below a feature directory there are only
  `nonfree/<edition>/` and helper packages of that feature.
- Feature directories use the same names as in the other buckets
  (`singlesite/`, `multisite/`), for example `monitoring_ui/`, `navigation/` and
  `otel/`.
- Each feature directory belongs to one component. Its `OWNERS` file references
  the `component_owners/<component>/OWNERS_DEFINITION` of that component, so the
  component owners own its tests. QA owns the framework (`testlib/` and the
  shared fixtures).
- Every test belongs to exactly one component. A module whose tests cover
  several components is split, and each part moves to the feature directory of
  its component.
- Non-free tests of a feature live in `<feature>/nonfree/<edition>/`.
  `test-system-gui` skips them, `test-system-gui-non-free` (ultimate,
  ultimatemt, cloud) collects every `<feature>/nonfree/`. Moving them to a
  separate `non-free/nonfree_tests/system/gui/` tree is not part of this step.
- Fixtures used by one feature live in that feature's `conftest.py`. Fixtures
  shared across features live in `tests/system/gui/conftest.py`.
- Support directories that are not features: `testlib/` (page objects and
  helpers), `data/` (agent dumps) and `docs/`.
- Each feature directory can be run on its own:
  `tests/run_tests.sh test-system-gui <feature>`. This target does not exist
  yet: today `test-system-gui` always runs the whole `tests/system/gui/`
  directory. The feature argument is added in CMK-41817.

## The mapping

The mapping is kept in [`feature_areas.json`](feature_areas.json), so that the
completion metrics of all GUI E2E epics can read it:

- `feature_areas`: each feature directory with its `component`, taken from the
  directory's `OWNERS` file where it exists, and the developer `team`
  responsible for its tests.
- The `team` is the developer team with the most developers in the component:
  the component's lead and members from Compass, each counted for the team
  they work in most (the "Developer Team" of their Jira issues). On a tie the
  team of the component lead decides.
- `modules`: each test module with its current `path`, its `target`, its
  `feature_area`, whether it is `non_free`, the other components it
  `also_touches`, and its `status`. A module is in place when `path` equals
  `target`. A status is `agreed`, or `split` when the module's tests are
  distributed to the feature directories of the components in `also_touches`.
- `split`: for a split module, each test that leaves it, with the module it
  moves to. The other tests go to the module's `target`.

| Feature dir                    | Component                          | Free modules | Non-free modules | Responsible team |
| ------------------------------ | ---------------------------------- | ------------ | ---------------- | ---------------- |
| `agent_bakery/`                | agent_bakery_updater               | 1            | 1                | Main             |
| `ai_features/`                 | explain_with_ai                    | 0            | 1                | Loire            |
| `bi/`                          | business_intelligence              | 1            | 0                | Rogue            |
| `dashboards/`                  | dashboards                         | 6            | 3                | Rubicon          |
| `diagnostics/`                 | diagnostics                        | 1            | 0                | Yukon            |
| `distributed_monitoring/`      | distributed_monitoring_liveproxyd  | 1            | 1                | Nile             |
| `getting_started/`             | getting_started                    | 1            | 0                | Rogue            |
| `global_search/`               | global_search                      | 1            | 0                | Rogue            |
| `graphing/`                    | graphing_and_metrics               | 7            | 5                | Yukon            |
| `licensing/`                   | licensing                          | 0            | 3                | Ghost            |
| `mkp/`                         | mkp_tool                           | 0            | 1                | -                |
| `monitoring_ui/`               | ui_monitoring                      | 8            | 1                | Rogue            |
| `navigation/`                  | navigation_and_sidebar             | 3            | 0                | Rogue            |
| `notifications/`               | notifications                      | 2            | 1                | Rogue            |
| `otel/`                        | opentelemetry_collector            | 0            | 3                | Nile             |
| `piggyback/`                   | piggyback                          | 1            | 0                | Nile             |
| `plugins_aws/`                 | plugins_aws                        | 2            | 0                | Ada              |
| `plugins_azure/`               | plugins_azure                      | 1            | 0                | Ada              |
| `plugins_gcp/`                 | plugins_gcp                        | 1            | 0                | Ada              |
| `product_usage/`               | product_usage_analytics            | 1            | 0                | Ghost            |
| `quick_setup/`                 | quick_setup                        | 0            | 0                | Rubicon          |
| `relay/`                       | relay                              | 0            | 4                | Donau            |
| `robotmk/`                     | synthetic_monitoring               | 0            | 1                | Yukon            |
| `security/`                    | security                           | 2            | 0                | Security         |
| `setup_activation/`            | ui_setup                           | 1            | 0                | Bug              |
| `setup_analyze_configuration/` | ui_setup                           | 1            | 0                | Bug              |
| `setup_global_settings/`       | ui_setup                           | 1            | 0                | Bug              |
| `setup_hosts/`                 | ui_setup                           | 1            | 0                | Bug              |
| `setup_roles/`                 | ui_setup                           | 0            | 0                | Bug              |
| `setup_rulesets/`              | ui_setup                           | 1            | 0                | Bug              |
| `site_management/`             | site_management_omd                | 1            | 0                | Yukon            |
| `telemetry/`                   | telemetry                          | 0            | 4                | Nile             |
| `user_management/`             | user_management_and_authentication | 5            | 1                | Security         |
| `werks/`                       | cmk_werks                          | 1            | 0                | Bug              |

UI Setup is not one feature but the platform that other features build on.
Its tests are split into the platform features that Compass names for
`ui_setup`: host and folder management (`setup_hosts/`), ruleset handling
(`setup_rulesets/`), the global settings framework
(`setup_global_settings/`), change activation (`setup_activation/`), and
roles and permission management (`setup_roles/`). Each smaller concern of
`ui_setup` gets its own directory named after it, so far
`setup_analyze_configuration/`. All of them belong to `ui_setup`. A test of a
feature that only uses one of these platforms goes to the directory of that
feature, not to one of these directories. For example, the piggyback hub
settings go to `piggyback/`, and the telemetry metrics permission goes to
`telemetry/`.

`quick_setup/` stays for the tests of the quick setup framework itself; its
AWS, Azure and GCP tests move to their plugin directories.
`distributed_monitoring/`, `piggyback/`, the three `plugins_*/` directories
and the `setup_*/` directories do not exist yet; each is created with its
`OWNERS` file when its first module moves in. `setup_ui/` goes away once its
modules have moved.

## Alignment with the QA mapping (CMK-32394)

CMK-32394 asks QA to map every E2E test to one primary component, and to flag
the tests that span many components. This mapping serves both tickets:

- **Primary component.** Each module has exactly one primary component: the
  component of its feature area.
- **Existing owners respected.** The `OWNERS` files from 083eee9a9b2 are kept,
  for example `getting_started/` → getting_started and `monitoring_ui/` →
  ui_monitoring.
- **Tests spanning several components.** Each test goes to the component whose
  page it drives and checks:
  - `test_hosts`: the reschedule and host label filter tests check monitoring
    views and go to `monitoring_ui/`; the other seven go to `setup_hosts/`.
  - `test_services`: the eight graph tests go to `graphing/`; only the
    reschedule test stays in `monitoring_ui/`.
  - `test_data_backend_graph_source`: the graph designer test goes to
    `graphing/`; the custom service test stays in `telemetry/`.
  - `test_rules` is not split. Its predictive levels tests fill in the levels
    form of the rule editor and check the rule table, they show no graph. All
    of it goes to `setup_rulesets/`.

  `test_activate_changes_slideout` goes to `setup_activation/`: its tests
  activate single, bulk and distributed changes, so they check change
  activation rather than the navigation.

- **Plugin quick setups.** The AWS, Azure and GCP quick setup tests belong to
  their plugin components (`plugins_aws/`, `plugins_azure/`, `plugins_gcp/`),
  not to quick_setup. The quick setup tests of other features stay with that
  feature, for example the OpenTelemetry quick setup in `otel/`.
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
   proposed: signature keys → agent_bakery, backup → site_management,
   piggyback hub settings → piggyback, telemetry alerts, custom services and
   the metrics permission → telemetry, data-backend graph source → graphing.
   The activate-changes slideout first went to navigation; with the split of
   UI Setup it goes to change activation (`setup_activation/`). The user menu
   stays in navigation, as the menu is part of the navigation.
3. **Small directories.** Every component keeps its own directory, also with a
   single module. A small directory shows the component owners where test
   coverage may be missing.
4. **Relay host tests.** The cloud and ultimate `test_hosts_relay.py` move to
   `relay/nonfree/cloud/` and `relay/nonfree/ultimate/`. The edition
   directories keep them apart, so they no longer have to be merged first.
5. **Edition CI jobs.** `test-system-gui-non-free` collects every
   `<feature>/nonfree/`, so a module that moves between feature directories
   stays in its edition job without a CI change.

## Open points for the remaining moves

- Distributed monitoring is settled: the distributed setup tests drive the
  sites page, and `cmk/gui/wato/pages/sites.py` is owned by
  distributed_monitoring_liveproxyd through a `per-file` rule.
- Quick setups are settled: `quick_setup/` belongs to Rubicon, and the AWS,
  Azure and GCP quick setup tests go to Ada with their plugin directories,
  although `cmk/gui/quick_setup/config_setups/` is owned by quick_setup.
- Piggyback is settled: `test_piggyback_hub_conf` goes to `piggyback/` and
  team Nile, although the hub setting (`cmk/gui/wato/piggyback_hub.py`) and its
  validation (`cmk/gui/watolib/piggyback_hub.py`) are owned by ui_setup.
- `graphing/` is owned by graphing_and_metrics. The first draft of this
  mapping named graph_display.
- `test_data_backend_graph_source` imports the telemetry helpers
  (`_custom_services`, `telemetry_metrics_ingestion`). Moving its graph
  designer test to `graphing/` means sharing them through `testlib/` first.
- Splitting `test_hosts` and `test_services` means moving their shared
  fixtures (for example `created_host`, `service_graphs`,
  `combined_graphs_page`) with the tests that use them.
- `test_piggyback_hub_conf` uses the `backed_up_settings` fixture and the
  `settings_files` helpers of the global settings tests, which move to
  `setup_global_settings/`. Moving it to `piggyback/`
  means sharing them first.
