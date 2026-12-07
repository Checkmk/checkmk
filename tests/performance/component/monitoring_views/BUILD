load("@cmk_requirements//:requirements.bzl", "requirement")
load("//bazel/rules:py_cmk_test.bzl", "py_cmk_test")

package(default_visibility = ["//tests:__subpackages__"])

py_cmk_test(
    name = "monitoring_views",
    size = "large",
    srcs = [
        "__init__.py",
        "components.py",
        "conftest.py",
        "fleet.py",
        "test_in_process.py",
    ],
    args = [
        "-p",
        "tests.performance.benchmark_json",
        # The comparison table this suite prints at the end is the result; pytest-benchmark's
        # own per-round chatter only buries it.
        "--benchmark-quiet",
    ],
    env = {"EDITION": "community"},
    tags = [
        "deballast-keep=//cmk/plugins:plugins",  # discovered at runtime by cmk.gui.main_modules.register()
        "deballast-keep=//tests/performance:benchmark_json",  # loaded by pytest via -p
        "exclusive",  # a timing measurement wants the machine to itself
        "external",  # never serve a cached result for a measurement
        "manual",  # run on request, not on every build
    ],
    use_project_pytest_config = True,
    # listed in the registry of Bazel-based performance suites
    visibility = ["//tests/performance:__pkg__"],
    deps = [
        "//cmk/gui:config",
        "//cmk/plugins",
        "//packages/cmk-ccc:user",
        "//packages/cmk-ccc:version",
        "//tests/performance:benchmark_json",
        "//tests/performance:component_pkg",
        "//tests/performance:sysmon",
        "//tests/performance/testlib:livestatus_fake",
        "//tests/testlib/unit",
        requirement("flask"),
        requirement("pytest-mock"),
        requirement("pytest_benchmark"),
    ],
)
