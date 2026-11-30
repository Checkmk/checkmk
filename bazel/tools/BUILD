load("@aspect_rules_js//js:defs.bzl", "js_library")
load("@aspect_rules_py//py:defs.bzl", "py_library", "py_pytest_main", "py_test")
load("@bazel_env.bzl", "bazel_env")
load("@bazel_skylib//rules:copy_file.bzl", "copy_file")
load("@cmk_requirements//:requirements.bzl", "requirement")
load("@npm//:defs.bzl", "npm_link_all_packages")
load("@npm//bazel/tools:npm-groovy-lint/package_json.bzl", groovy_bin = "bin")
load("@rules_mypy//mypy:mypy.bzl", "mypy_cli")
load("@rules_python//python:defs.bzl", "py_binary")

exports_files(
    ["dump_fastapi_openapi_spec.py"],
    visibility = ["//visibility:public"],
)

npm_link_all_packages(name = "node_modules")

js_library(
    name = "prettierrc",
    srcs = ["prettier.config.cjs"],
    visibility = ["//:__subpackages__"],
    deps = [
        ":node_modules/@trivago/prettier-plugin-sort-imports",
    ],
)

# The hermetic JDK 17 keeps npm-groovy-lint from downloading its own JRE at
# runtime. See //bazel/tools/format:groovy-format for the full rationale.
groovy_bin.npm_groovy_lint_binary(
    name = "groovy-lint",
    data = [
        "//bazel/tools:.groovylintrc.json",
        "@remotejdk17_linux//:bin/java",
        "@remotejdk17_linux//:jdk",
    ],
    env = {"BAZEL_BINDIR": "."},
    fixed_args = [
        "--config=\"$$JS_BINARY__RUNFILES\"/$(rlocationpath //bazel/tools:.groovylintrc.json)",
        "--javaexecutable=\"$$JS_BINARY__RUNFILES\"/$(rlocationpath @remotejdk17_linux//:bin/java)",
    ],
    no_copy_to_bin = [
        "@remotejdk17_linux//:bin/java",
        "@remotejdk17_linux//:jdk",
    ],
)

mypy_cli(
    name = "mypy_cli_original",
    mypy_requirement = requirement("mypy"),
    python_version = "3.13",
    deps = [
        # for `plugins = ["pydantic.mypy"]`
        requirement("pydantic"),
    ],
)

# Custom mypy wrapper that filters problematic MYPYPATH entries
py_binary(
    name = "mypy_cli",
    srcs = ["mypy_wrapper.py"],
    data = [":mypy_cli_original"],
    main = "mypy_wrapper.py",
    deps = [
        requirement("mypy"),
        requirement("pydantic"),
    ],
)

filegroup(
    name = "clang_tidy_config",
    srcs = ["//:.clang-tidy"],
    visibility = ["//visibility:public"],
)

sh_binary(
    name = "iwyu_bin",
    srcs = ["run-iwyu"],
)

filegroup(
    name = "iwyu_mappings",
    srcs = glob(["mappings/*.imp"]),
)

copy_file(
    name = "shellcheck_binary",
    src = "@shellcheck",
    out = "shellcheck",
)

# Shell wrapper to execute shellcheck in the callers working directory
sh_binary(
    name = "shellcheck_bin",
    srcs = ["run-shellcheck"],
    data = [":shellcheck_binary"],
)

alias(
    name = "uv",
    actual = "@multitool//tools/uv",
)

bazel_env(
    name = "bazel_env",
    toolchains = {},
    tools = {
        "buildbarn-login": "//bazel/tools/buildbarn:credential_helper",
        "clang-format": "@multitool_hub//tools/clang-format",
        "clang-tidy": "@multitool_hub//tools/clang-tidy",
        "msibuild": "@msitools//:msibuild",
        "msiinfo": "@msitools//:msiinfo",
        "osslsigncode": "@osslsigncode",
        "pnpm": "@pnpm",
        "psign": "@psign",
        "uv": "@multitool//tools/uv",
        "genhtml": "@lcov//:genhtml",
        "winvm": "//agents/wnx/test-vm:winvm",
    },
)

py_library(
    name = "dump_fastapi_openapi_spec",
    srcs = ["dump_fastapi_openapi_spec.py"],
    visibility = ["//visibility:public"],
)

py_binary(
    name = "extract_os_packages",
    srcs = ["extract_os_packages.py"],
    main = "extract_os_packages.py",
    visibility = ["//visibility:public"],
)

py_pytest_main(
    name = "__test__",
    deps = [requirement("pytest")],
)

py_test(
    name = "unit",
    size = "small",
    srcs = glob(["tests/*.py"]) + [":__test__.py"],
    imports = ["."],
    main = "__test__.py",
    deps = [
        ":__test__",
        ":dump_fastapi_openapi_spec",
        requirement("pytest"),
    ],
)
