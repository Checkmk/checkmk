load("@aspect_rules_py//py:defs.bzl", "py_library")
load("@cmk_requirements//:requirements.bzl", "requirement")
load("@mypy_requirements//:requirements.bzl", mypy_requirement = "requirement")
load("@rules_python//python:defs.bzl", "py_binary")
load("//bazel/rules:py_cmk_test.bzl", "py_cmk_test")

py_library(
    name = "library",
    srcs = [
        "cmk/repo_checks/__init__.py",
        "cmk/repo_checks/bazel_lint_coverage.py",
        "cmk/repo_checks/deballast.py",
        "cmk/repo_checks/license_header_checker.py",
        "cmk/repo_checks/python_extension_checker.py",
        "cmk/repo_checks/repo_checks.py",
    ],
    data = ["cmk/repo_checks/py.typed"],
    imports = ["."],
    visibility = ["//tests:__subpackages__"],
)

# Per-target checker behind the repo_checks aspect in repo_checks.bzl; not
# meant to be run directly.
py_binary(
    name = "repo_checks_bin",
    srcs = ["cmk/repo_checks/repo_checks.py"],
    data = ["//bazel/tools:python_stdlib_bytecode"],
    imports = ["."],
    main = "cmk/repo_checks/repo_checks.py",
    visibility = ["//visibility:public"],
    deps = [":library"],
)

# Runs `bazel query` itself, so it must be started with `bazel run` from the
# repository root. Used by the "Bazel sanity check" stage in
# buildscripts/scripts/stages.yml.
py_binary(
    name = "bazel_lint_coverage",
    srcs = ["cmk/repo_checks/bazel_lint_coverage.py"],
    imports = ["."],
    main = "cmk/repo_checks/bazel_lint_coverage.py",
    deps = [":library"],
)

# Runs `bazel query` itself, like bazel_lint_coverage, in the same stage. It has a library of its
# own, so that only it carries the mypy of the type checks.
py_library(
    name = "mypy_module_names_library",
    srcs = ["cmk/repo_checks/mypy_module_names.py"],
    imports = ["."],
    deps = [
        ":library",
        mypy_requirement("mypy"),
        # mypy needs it, but its lock leaves it to the product's version, see //bazel/tools.
        requirement("typing-extensions"),
    ],
)

py_binary(
    name = "mypy_module_names",
    srcs = ["cmk/repo_checks/mypy_module_names.py"],
    imports = ["."],
    main = "cmk/repo_checks/mypy_module_names.py",
    deps = [":mypy_module_names_library"],
)

py_cmk_test(
    name = "test",
    size = "small",
    srcs = glob(["tests/test_*.py"]),
    deps = [
        ":library",
        ":mypy_module_names_library",
    ],
)
