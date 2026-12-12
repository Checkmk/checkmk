load("@aspect_rules_py//py:defs.bzl", "py_binary", "py_library")
load("@cmk_requirements//:requirements.bzl", "requirement")
load("//bazel/rules:py_cmk_test.bzl", "py_cmk_test")

package(default_visibility = ["//visibility:public"])

py_library(
    name = "lib",
    srcs = [
        "lib/__init__.py",
        "lib/common.py",
        "lib/registry.py",
    ],
    visibility = ["//visibility:private"],
    deps = [
        requirement("pyyaml"),
        requirement("docker"),
        requirement("requests"),
        "//packages/cmk-ccc:version",
        "//tests/testlib/common",
    ],
)

py_library(
    name = "artifact_names",
    srcs = [
        "lib/__init__.py",
        "lib/artifact_names.py",
    ],
)

py_binary(
    name = "assert_build_artifacts",
    srcs = ["assert_build_artifacts.py"],
    deps = [
        ":artifact_names",
        ":lib",
        "//packages/cmk-ccc:version",
        requirement("requests"),
    ],
)

py_binary(
    name = "build_cmk_container",
    srcs = ["build_cmk_container.py"],
    deps = [
        ":docker_rebuild_lib",
        ":lib",
        "//packages/cmk-ccc:tar-archive",
        requirement("docker"),
    ],
)

py_library(
    name = "docker_rebuild_lib",
    srcs = ["docker_rebuild.py"],
    deps = [":artifact_names"],
)

py_binary(
    name = "docker_rebuild",
    srcs = [":docker_rebuild_lib"],
    deps = [":artifact_names"],
)

py_binary(
    name = "check_no_privileged_containers",
    srcs = ["check_no_privileged_containers.py"],
)

py_binary(
    name = "check_no_remote_cache_tags",
    srcs = ["check_no_remote_cache_tags.py"],
)

py_binary(
    name = "check_thirdparty_modules",
    srcs = ["check_thirdparty_modules.py"],
)

py_binary(
    name = "get_distros",
    srcs = ["get_distros.py"],
    deps = [":lib"],
)

py_binary(
    name = "publish_cloud_images",
    srcs = ["publish_cloud_images.py"],
    deps = [
        "//packages/cmk-ccc:version",
        requirement("boto3"),
        requirement("azure-core"),
        requirement("azure-identity"),
        requirement("azure-mgmt-compute"),
        requirement("azure-mgmt-resource"),
    ],
)

py_binary(
    name = "unpublish_container_image",
    srcs = ["unpublish_container_image.py"],
    deps = [
        ":lib",
        "//packages/cmk-ccc:version",
    ],
)

py_binary(
    name = "validate_changes",
    srcs = ["validate_changes.py"],
    deps = [requirement("pyyaml")],
)

py_library(
    name = "collect_type_errors_lib",
    srcs = ["collect_type_errors.py"],
)

py_binary(
    name = "collect_type_errors",
    srcs = [":collect_type_errors_lib"],
    tags = ["manual"],
)

py_library(
    name = "collect_rust_tests_lib",
    srcs = ["collect_rust_tests.py"],
)

py_binary(
    name = "collect_rust_tests",
    srcs = [":collect_rust_tests_lib"],
    tags = ["manual"],
)

filegroup(
    name = "groovy_files",
    srcs = glob(["**/*.groovy"]),
    tags = ["groovy"],
)

sh_library(
    name = "buildscripts_sh",
    srcs = [
        "bazel_execution_log_parser.sh",
        "bazel_mypy.sh",
        "bazel_test_ci.sh",
        "bazel_test_post_archive_xunit.sh",
        "build_qemu.sh",
        "build_wine.sh",
        "check_community_edition_all_free.sh",
        "check_package_docs_listed.sh",
        "create_unsign_msi_patch.sh",
        "extract_llvm.sh",
        "gcc-toolchain/build.sh",
        "gcc-toolchain/common.sh",
        "gcc-toolchain/docker/build.sh",
        "gcc-toolchain/docker/test.sh",
        "gcc-toolchain/test.sh",
        "gcc-toolchain/upload.sh",
        "nexus_upload.sh",
        "sign-packages.sh",
    ],
)

py_cmk_test(
    name = "unit",
    size = "small",
    srcs = glob(["tests/*.py"]),
    deps = [
        requirement("azure-mgmt-compute"),
        requirement("docker"),
        requirement("requests"),
        ":assert_build_artifacts",
        ":build_cmk_container",
        ":check_no_privileged_containers",
        ":check_no_remote_cache_tags",
        ":check_thirdparty_modules",
        ":collect_rust_tests_lib",
        ":collect_type_errors_lib",
        ":docker_rebuild_lib",
        ":get_distros",
        ":lib",
        ":publish_cloud_images",
        ":unpublish_container_image",
        ":validate_changes",
    ],
)
