load("@bazel_skylib//rules:build_test.bzl", "build_test")
load("@rules_python//python:packaging.bzl", "py_wheel")
load("@rules_shell//shell:sh_library.bzl", "sh_library")
load("//:relay_supported_plugins.bzl", "relay_plugin_families")
load("//bazel/rules:concat_files.bzl", "concat_files")
load("//bazel/rules:doctest.bzl", "py_doc_test")
load("//bazel/rules:package_wheel.bzl", "package_wheel")
load("//bazel/rules:pkg.bzl", "pkg_tar")
load("//bazel/rules:py_requirements_test.bzl", "py_requirements_test")

# This detects the plugin families automatically.
# Each subdirectory in cmk/plugins/ is considered a family.
# In most cases it should be sufficient to add the two targets `:<family>` and `:<family>-test`
# Sorting them alphabetically would be nice. Thank you :-)
#
# Agent plug-ins are payload: the family wheel ships them to run on the monitored
# hosts, but the site does not run them. If a family has Python agent plug-ins,
# make cmk/plugins/<family>/agents a Bazel package of its own with two targets:
#  - a filegroup ":files", which puts the plug-in files into the wheel via the
#    family's ":agents" filegroup,
#  - a py_library ":agents", which declares the third-party modules the plug-ins
#    import on the monitored host (rados, pymongo, ...), visible to tests only.
# The family's library does not pick the plug-ins up then, so neither its wheel
# nor what we ship depends on those modules.

FAMILIES = [
    pkg.removeprefix("cmk/plugins/")
    for pkg in subpackages(include = ["cmk/plugins/*"])
]

RELAY_FAMILIES = relay_plugin_families(FAMILIES)

exports_files([
    "dev-requirements.in",
] + [
    "requirements.in-%s" % family
    for family in FAMILIES
])

concat_files(
    name = "requirements.in",
    srcs = [
        ":requirements.in-%s" % family
        for family in FAMILIES
    ],
    visibility = ["//visibility:public"],
)

py_library(
    name = "all_families",
    visibility = [
        "//cmk:__subpackages__",
        "//tests:__subpackages__",
    ],
    deps = [
        "//packages/cmk-plugins/cmk/plugins/%s:%s" % (family, family)
        for family in FAMILIES
    ],
)

filegroup(
    name = "checkman_all",
    srcs = [
        "//packages/cmk-plugins/cmk/plugins/%s:checkman" % family
        for family in FAMILIES
    ],
    visibility = [
        "//cmk:__subpackages__",
        "//tests:__subpackages__",
    ],
)

filegroup(
    name = "libexec_all",
    srcs = [
        "//packages/cmk-plugins/cmk/plugins/%s:libexec" % family
        for family in FAMILIES
    ],
    visibility = [
        "//cmk:__subpackages__",
        "//tests:__subpackages__",
    ],
)

[py_wheel(
    name = "wheel-%s" % family,
    distribution = "cmk-plugins-%s" % family,
    entry_points = {
        "cmk.special_agent_supported_on_relay": [
            "%s = %s" % (family, family),
        ] if family in RELAY_FAMILIES else [],
    },
    strip_path_prefixes = ["packages/cmk-plugins"],
    tags = ["manual"],
    version = "1.0.0",
    visibility = ["//visibility:public"],
    deps = [
        "//packages/cmk-plugins/cmk/plugins/%s" % family,
        "//packages/cmk-plugins/cmk/plugins/%s:agents" % family,
        "//packages/cmk-plugins/cmk/plugins/%s:checkman" % family,
        "//packages/cmk-plugins/cmk/plugins/%s:libexec" % family,
    ],
) for family in FAMILIES]

# All family wheels, so that //:deploy-python need not list each family.
filegroup(
    name = "wheel-all",
    srcs = [":wheel-%s" % family for family in FAMILIES],
    tags = ["manual"],
    visibility = ["//:__pkg__"],
)

build_test(
    name = "build_test",
    targets = ["wheel-{}".format(family) for family in FAMILIES],
)

[package_wheel(
    name = "pkg_tar-%s" % family,
    visibility = ["//visibility:public"],
    whl = "wheel-%s" % family,
) for family in FAMILIES]

pkg_tar(
    name = "pkg_tar",
    stamp = 1,
    visibility = ["//visibility:public"],
    deps = [":pkg_tar-%s" % family for family in FAMILIES],
)

filegroup(
    name = "relay_requirements.in",
    srcs = [":requirements.in-%s" % family for family in RELAY_FAMILIES],
    visibility = ["//omd/non-free/relay:__pkg__"],
)

pkg_tar(
    name = "relay_pkg_tar",
    stamp = 1,
    visibility = ["//omd/non-free/relay:__pkg__"],
    deps = [":pkg_tar-%s" % family for family in RELAY_FAMILIES],
)

[alias(
    name = family,
    actual = "//packages/cmk-plugins/cmk/plugins/%s:%s" % (family, family),
    visibility = ["//visibility:public"],
) for family in FAMILIES]

sh_library(
    name = "helpers",
    srcs = [
        "run",
    ],
)

py_doc_test(
    name = "doctest",
    size = "small",
    srcs = ["//packages/cmk-plugins/cmk/plugins/%s:%s" % (family, family) for family in FAMILIES],
)

py_requirements_test(
    name = "requirements-test",
    dev_requirements_in = "dev-requirements.in",
    libs = FAMILIES,
    requirements_in = "requirements.in",
)
