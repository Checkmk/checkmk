load("@cmk_requirements//:requirements.bzl", "requirement")
load("//bazel/rules:py_cmk_test.bzl", "py_cmk_test")

py_cmk_test(
    name = "testlib",
    srcs = glob(["**/*.py"]),
    args = ["--random-order-bucket=global"],
    use_project_pytest_config = True,
    visibility = ["//visibility:private"],
    deps = [
        "//packages/cmk-flags",
        "//tests/testlib/pytest_helpers",
        "//tests/testlib/system",
        "//tests/testlib/system:shard_planning",
        requirement("docker"),
        requirement("pytest-metadata"),
        requirement("pytest-random-order"),
        requirement("psutil"),
    ],
)
