load("@aspect_rules_py//py:defs.bzl", "py_library")
load("//bazel/rules:py_cmk_test.bzl", "py_cmk_test")
load(":repo_checks_reports.bzl", "lint_repo_checks_reports", "repo_checks_reports")

# Fixtures for the repo_checks aspect, which :reports below runs on them. Lint and
# mypy see them, too, as manual targets; repo-checks-fixture keeps a deliberate
# finding out of `bazel lint`.

py_library(
    name = "py_lib",
    srcs = ["fixture.py"],
    imports = [".."],
    tags = ["manual"],
)

filegroup(
    name = "tagged_filegroup",
    srcs = [
        "fixture.py",
        "fixture.txt",
    ],
    tags = [
        "manual",
        "python",
    ],
)

py_library(
    name = "no_lint",
    srcs = ["fixture.py"],
    imports = [".."],
    tags = [
        "manual",
        "no-lint",
    ],
)

py_library(
    name = "no_extension_check",
    srcs = ["fixture.py"],
    imports = [".."],
    tags = [
        "manual",
        "no-python-extension-checker",
    ],
)

filegroup(
    name = "plain_filegroup",
    srcs = ["fixture.py"],
    tags = ["manual"],
)

genrule(
    name = "generate",
    outs = ["generated.py"],
    cmd = "echo 'ANSWER = 42' >$@",
    tags = ["manual"],
)

py_library(
    name = "generated_srcs",
    srcs = [":generate"],
    imports = [".."],
    tags = ["manual"],
)

filegroup(
    name = "generated_filegroup",
    srcs = [":generate"],
    tags = ["manual"],
)

# unused_dep.py imports nothing, so the dep is unused. The tag keeps this
# deliberate finding out of `bazel lint`.
py_library(
    name = "unused_dep",
    srcs = ["unused_dep.py"],
    imports = [".."],
    tags = [
        "manual",
        "repo-checks-fixture",
    ],
    deps = [":py_lib"],
)

# Never run; py_test adds the helper fixture_test.pytest_paths with its srcs.
py_cmk_test(
    name = "fixture_test",
    size = "small",
    srcs = ["fixture.py"],
    imports = [".."],
    tags = ["manual"],
)

repo_checks_reports(
    name = "reports",
    testonly = True,
    targets = [
        ":py_lib",
        ":tagged_filegroup",
        ":plain_filegroup",
        ":no_lint",
        ":no_extension_check",
        ":generated_srcs",
        ":generated_filegroup",
        ":unused_dep",
        ":fixture_test.pytest_paths",
    ],
)

# The same with the aspect instance of `bazel lint`, which skips unused_dep.
lint_repo_checks_reports(
    name = "lint_reports",
    testonly = True,
    targets = [
        ":py_lib",
        ":unused_dep",
    ],
)

py_cmk_test(
    name = "test",
    size = "small",
    srcs = glob(["test_*.py"]),
    data = [
        ":lint_reports",
        ":reports",
    ],
    env = {
        "LINT_REPO_CHECKS_REPORTS": "$(rootpath :lint_reports)",
        "REPO_CHECKS_REPORTS": "$(rootpath :reports)",
    },
    imports = [".."],
    deps = [
        "//packages/cmk-repo-checks:library",
        "//packages/cmk-repo-checks:mypy_module_names_library",
    ],
)
