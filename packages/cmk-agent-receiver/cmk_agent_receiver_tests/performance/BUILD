load("@cmk_requirements//:requirements.bzl", "requirement")
load("//bazel/rules:py_cmk_test.bzl", "py_cmk_test")

py_cmk_test(
    name = "performance",
    size = "large",
    srcs = glob(["*.py"]),
    args = [
        "-p",
        "tests.performance.benchmark_json",
        # The table this suite prints at the end is the result; pytest-benchmark's own
        # per-round chatter only buries it.
        "--benchmark-quiet",
    ],
    tags = [
        "deballast-keep=//tests/performance:benchmark_json",  # loaded by pytest via -p
        "exclusive",  # a timing measurement wants the machine to itself
        "external",  # never serve a cached result for a measurement
        "manual",  # run on request, not on every build
    ],
    # listed in the registry of Bazel-based performance suites
    visibility = ["//tests/performance:__pkg__"],
    deps = [
        "//packages/cmk-agent-receiver:testlib",
        "//tests/performance:benchmark_json",
        "//tests/performance:sysmon",
        requirement("pytest_benchmark"),
    ],
)
