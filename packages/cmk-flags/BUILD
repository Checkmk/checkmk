load("@aspect_rules_py//py:defs.bzl", "py_library")
load("@bazel_skylib//rules:build_test.bzl", "build_test")
load("@rules_python//python:packaging.bzl", "py_wheel")
load("//bazel/rules:package_wheel.bzl", "package_wheel")
load("//bazel/rules:py_requirements_test.bzl", "py_requirements_test")
load("//doc/documentation:defs.bzl", "package_docs")

package_docs(
    name = "docs",
    index = "docs/arch-comp-feature-flags.rst",
    visibility = ["//doc/documentation:__pkg__"],
)

exports_files([
    "dev-requirements.in",
    "requirements.in",
])

# sitecustomize.py reads the flags in every site Python process: no pydantic,
# only what sitecustomize.py loads anyway.
py_library(
    name = "cmk-flags",
    srcs = [
        "cmk/flags/__init__.py",
        "cmk/flags/config.py",
    ],
    data = [":py_typed"],
    imports = ["."],
    visibility = ["//visibility:public"],
    deps = ["//packages/cmk-ccc:fileio"],
)

# Not part of :cmk-flags, so that sitecustomize.py does not depend on it.
py_library(
    name = "cli",
    srcs = ["cmk/flags/cli.py"],
    imports = ["."],
    visibility = ["//packages/cmk-flags:__subpackages__"],
    deps = [":cmk-flags"],
)

# What each flag is for and the ticket tracking its removal. Not part of :gui,
# so that tools reading this metadata do not depend on the GUI.
py_library(
    name = "descriptions",
    srcs = ["cmk/flags/descriptions.py"],
    imports = ["."],
    visibility = [
        "//cmk:__subpackages__",
        "//tests:__subpackages__",
    ],
    deps = [
        ":cmk-flags",
        "//packages/cmk-plugin-apis:rulesets",
    ],
)

py_library(
    name = "gui",
    srcs = glob(["cmk/flags/gui/**/*.py"]),
    imports = ["."],
    visibility = [
        "//cmk:__subpackages__",
        "//tests:__subpackages__",
    ],
    deps = [
        ":cmk-flags",
        ":descriptions",
        "//cmk/gui:core_toolkit",
        "//cmk/gui/watolib",
        "//cmk/gui/watolib:config_infra",
        "//cmk/gui_plugins/internal",
        "//cmk/utils:paths",
        "//packages/cmk-plugin-apis:rulesets",
        "//packages/cmk-web/cmk/web/utils",
    ],
)

py_library(
    name = "plugins",
    srcs = glob(["cmk/plugins/**/*.py"]),
    imports = ["."],
    visibility = [
        "//cmk:__subpackages__",
        "//packages/cmk-flags:__subpackages__",
    ],
    deps = [
        ":cmk-flags",
        "//packages/cmk-plugin-apis:diagnostics",
    ],
)

_ALL = [
    "cli",
    "cmk-flags",
    "descriptions",
    "plugins",
]

py_wheel(
    name = "wheel",
    distribution = "cmk-flags",
    entry_points = {"console_scripts": ["cmk-flags = cmk.flags.cli:main"]},
    strip_path_prefixes = ["packages/cmk-flags"],
    version = "1.0.0",
    visibility = ["//visibility:public"],
    deps = _ALL + [
        ":gui",
        ":py_typed",
    ],
)

build_test(
    name = "build_test",
    targets = ["wheel"],
)

filegroup(
    name = "py_typed",
    srcs = ["cmk/flags/py.typed"],
)

package_wheel(
    name = "pkg_tar",
    visibility = ["//visibility:public"],
    whl = "wheel",
)

py_requirements_test(
    name = "requirements-test",
    libs = _ALL + [":gui"],
    requirements_in = "requirements.in",
)
