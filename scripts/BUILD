load("@aspect_rules_py//py:defs.bzl", "py_binary")
load("@cmk_requirements//:requirements.bzl", "requirement")
load("//bazel/rules:py_cmk_test.bzl", "py_cmk_test")
load("//bazel/rules:py_requirements_test.bzl", "py_requirements_test")

exports_files([
    "cmk-dev-deploy.py",
    "cmk-dev-install.py",
    "cmk-dev-install-site.py",
    "cmk-dev-site.py",
    "cmk-dev-site-mock-auth.py",
    "requirements.in",
])

sh_binary(
    name = "in_bazel",
    srcs = ["in_bazel.sh"],
)

sh_binary(
    # target only for linters, call the script directly
    name = "lint",
    srcs = ["lint.sh"],
)

py_binary(
    name = "sarif_preparse",
    srcs = ["sarif_preparse.py"],
    main = "sarif_preparse.py",
    deps = [requirement("sarif-tools")],
)

sh_library(
    name = "scripts_sh",
    srcs = [
        "bootstrap_container.sh",
        "check-current-commit",
        "check_no_py_test.sh",
        "check_requirements_test_coverage.sh",
        "cmk-generate-api-spec",
        "create_cognito_config_cloud.sh",
        "decent-output",
        "deploy-python",
        "fake-artifacts",
        "find-python-files",
        "find-shell-files",
        "install-iwyu.sh",
        "remove-orphaned-bazel-bases.sh",
        "remove-unused-filelevel-mypy-suppressions.sh",
        "run-in-docker.sh",
        "run-in-docker2.sh",
        "run-iwyu",
        "run-mypy",
        "run-unittests",
        "run-uvenv",
    ],
    visibility = ["//tests/unit-shell/scripts:__pkg__"],
)

py_binary(
    name = "decent_output",
    srcs = ["decent_output.py"],
    main = "decent_output.py",
    visibility = ["//visibility:public"],
)

py_library(
    name = "scripts_py",
    srcs = [
        "cmk-dev-deploy.py",
        # Also started under the names of its symlinks next to it, see exports_files above.
        "cmk-dev-site.py",
        "prune_compilation_db.py",
        "update_python_libs.py",
    ],
    deps = [
        "//packages/cmk-dev-deploy",
        requirement("sarif-tools"),
    ],
)

py_requirements_test(
    name = "requirements-test",
    libs = [
        ":sarif_preparse",
        ":scripts_py",
        ":decent_output",
    ],
    requirements_in = "requirements.in",
)

py_cmk_test(
    name = "unit",
    size = "small",
    srcs = glob(["tests/*.py"]),
    deps = [":sarif_preparse"],
)
