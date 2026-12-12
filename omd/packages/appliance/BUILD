load("@bazel_skylib//rules:write_file.bzl", "write_file")
load("@rules_pkg//:pkg.bzl", "pkg_tar")
load("@rules_pkg//pkg:mappings.bzl", "pkg_attributes", "pkg_files")
load("//bazel/rules:py_cmk_test.bzl", "py_cmk_test")

pkg_files(
    name = "cma_conf",
    srcs = [
        "cma.conf",
    ],
    attributes = pkg_attributes(
        mode = "0644",
    ),
    prefix = "skel/etc/apache/conf.d/",
    tags = ["manual"],
)

pkg_files(
    name = "post_install",
    srcs = [
        "post-install",
    ],
    attributes = pkg_attributes(
        mode = "0755",
    ),
    prefix = "lib/cma",
    tags = ["manual"],
)

pkg_files(
    name = "webconf_snapin",
    srcs = [
        ":omd_appliance_py",
    ],
    attributes = pkg_attributes(
        mode = "0644",
    ),
    prefix = "lib/python3.15/site-packages/cmk/gui/plugins/sidebar",
    tags = ["manual"],
)

write_file(
    name = "cma_info_file",
    out = "cma.info",
    content = select(
        {
            "@cmk//distro:debian-12": [
                "MIN_VERSION=1.7.29",
                "",
            ],
            "//conditions:default": [""],
        },
    ),
    target_compatible_with = select(
        {
            "@cmk//distro:debian-12": [],
            "//conditions:default": ["@platforms//:incompatible"],
        },
    ),
)

pkg_files(
    name = "cma_info_file_in_pkg",
    srcs = [
        ":cma_info_file",
    ],
    tags = ["manual"],
)

pkg_tar(
    name = "appliance_install",
    srcs = [
        ":cma_conf",
        ":cma_info_file_in_pkg",
        ":post_install",
        ":webconf_snapin",
    ],
    extension = "tar.gz",
    mtime = 1767744000,
    portable_mtime = False,
    visibility = ["//visibility:public"],
)

py_library(
    name = "omd_appliance_py",
    srcs = [
        "webconf_snapin.py",
    ],
    imports = ["."],
    visibility = ["//tests/unit/cmk/gui:__pkg__"],
    deps = [
        "//cmk/gui:config",
        "//cmk/gui:core_toolkit",
        "//cmk/gui:html_toolkit",
        "//cmk/gui/sidebar",
        "//packages/cmk-ccc:version",
    ],
)

py_cmk_test(
    name = "unit",
    size = "small",
    srcs = glob(["appliance_tests/*.py"]),
    data = ["post-install"],
    imports = ["."],
)

# Lets shellcheck see these scripts. Nothing depends on this target.
sh_library(
    name = "shell_scripts",
    srcs = [
        "post-install",
    ],
)
