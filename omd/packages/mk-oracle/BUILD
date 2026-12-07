load("@bazel_skylib//rules:write_file.bzl", "write_file")
load("@rules_pkg//pkg:mappings.bzl", "pkg_attributes", "pkg_files")
load("//bazel/rules:pkg.bzl", "pkg_tar")

ARTIFACTS = [
    "mk-oracle.aix",
    "mk-oracle.exe",
    "mk-oracle.solaris",
]

[write_file(
    name = artifact + "_write",
    out = artifact + ".faked",
    content = ["This artifact was faked during the build process by bazel."],
    visibility = ["//omd:__subpackages__"],
) for artifact in ARTIFACTS]

pkg_files(
    name = "mk-oracle_pkg",
    srcs = select({
        "@//:use_fake_artifacts_enabled": [artifact + ".faked" for artifact in ARTIFACTS],
        "//conditions:default": ARTIFACTS,
    }),
    attributes = pkg_attributes(mode = "0755"),
    renames = select({
        "@//:use_fake_artifacts_enabled": {
            ":mk-oracle.aix.faked": "lib/python3.15/site-packages/cmk/plugins/oracle/agents/mk-oracle-v2.aix.faked",
            ":mk-oracle.exe.faked": "lib/python3.15/site-packages/cmk/plugins/oracle/agents/mk-oracle-v2.exe.faked",
            ":mk-oracle.solaris.faked": "lib/python3.15/site-packages/cmk/plugins/oracle/agents/mk-oracle-v2.solaris.faked",
        },
        "//conditions:default": {
            ":mk-oracle.aix": "lib/python3.15/site-packages/cmk/plugins/oracle/agents/mk-oracle-v2.aix",
            ":mk-oracle.exe": "lib/python3.15/site-packages/cmk/plugins/oracle/agents/mk-oracle-v2.exe",
            ":mk-oracle.solaris": "lib/python3.15/site-packages/cmk/plugins/oracle/agents/mk-oracle-v2.solaris",
        },
    }),
    tags = [
        "manual",
        "no-python-extension-checker",
    ],
)

# Built hermetically against the glibc of the gcc_toolchain sysroot, so
# unlike the other platforms it is never fetched or faked.
pkg_files(
    name = "mk-oracle_linux_pkg",
    srcs = ["//packages/mk-oracle"],
    attributes = pkg_attributes(mode = "0755"),
    prefix = "lib/python3.15/site-packages/cmk/plugins/oracle/agents",
    renames = {"//packages/mk-oracle": "mk-oracle-v2"},
    tags = ["manual"],
)

pkg_tar(
    name = "mk-oracle",
    srcs = [
        ":mk-oracle_linux_pkg",
        ":mk-oracle_pkg",
    ],
    stamp = 1,
    tags = [
        "manual",
        "no-python-extension-checker",
    ],
    visibility = ["//omd:__subpackages__"],
)
