load("@aspect_rules_py//py:defs.bzl", "py_library")
load("@bazel_skylib//rules:build_test.bzl", "build_test")
load("@cmk_requirements//:requirements.bzl", "requirement")
load("@rules_pkg//pkg:mappings.bzl", "pkg_attributes", "pkg_files")
load("@rules_python//python:packaging.bzl", "py_wheel")
load("//bazel/rules:package_wheel.bzl", "package_wheel")
load("//bazel/rules:py_cmk_test.bzl", "py_cmk_test")
load("//bazel/rules:py_requirements_test.bzl", "py_requirements_test")
load("//doc/documentation:defs.bzl", "package_docs")

package_docs(
    name = "docs",
    srcs = ["docs/arch-comp-backup.puml"],
    index = "docs/arch-comp-backup.rst",
    visibility = ["//doc/documentation:__pkg__"],
)

exports_files([
    "dev-requirements.in",
    "requirements.in",
])

py_library(
    name = "utils",
    srcs = glob(["cmk/backup/utils/**/*.py"]),
    data = ["cmk/backup/py.typed"],
    imports = ["."],
    visibility = [
        "//cmk:__subpackages__",
        "//non-free:__subpackages__",
        "//packages/cmk-backup:__subpackages__",
        "//tests:__subpackages__",
    ],
    deps = [
        "//cmk/utils",
        "//packages/cmk-ccc:exceptions",
        "//packages/cmk-ccc:i18n",
        "//packages/cmk-ccc:store",
        "//packages/cmk-ccc:version",
        "//packages/cmk-crypto",
        requirement("azure-identity"),
        requirement("azure-storage-blob"),
        requirement("boto3"),
        requirement("pydantic"),
    ],
)

py_library(
    name = "gui",
    srcs = glob(["cmk/backup/gui/**/*.py"]),
    data = ["cmk/backup/py.typed"],
    imports = ["."],
    visibility = [
        "//cmk:__subpackages__",
        "//non-free:__subpackages__",
        "//tests:__subpackages__",
    ],
    deps = [
        ":utils",
        "//cmk/gui:auth_core",
        "//cmk/gui:config",
        "//cmk/gui:core_toolkit",
        "//cmk/gui:html_toolkit",
        "//cmk/gui:key_mgmt",
        "//cmk/gui:page_toolkit",
        "//cmk/gui/form_specs",
        "//cmk/gui/utils:middle",
        "//cmk/gui/valuespec",
        "//cmk/gui/wato:base",
        "//cmk/gui/watolib:config_infra",
        "//cmk/gui/watolib:registries",
        "//cmk/utils",
        "//packages/cmk-ccc:exceptions",
        "//packages/cmk-ccc:fileio",
        "//packages/cmk-ccc:plugin-registry",
        "//packages/cmk-ccc:site",
        "//packages/cmk-ccc:version",
        "//packages/cmk-crypto",
        "//packages/cmk-web/cmk/web/utils",
    ],
)

py_library(
    name = "mkbackup",
    srcs = glob(["cmk/backup/mkbackup/**/*.py"]),
    data = ["cmk/backup/py.typed"],
    imports = ["."],
    visibility = [
        "//cmk:__subpackages__",
    ],
    deps = [
        ":utils",
        "//cmk/utils",
        "//packages/cmk-ccc:daemon",
        "//packages/cmk-ccc:exceptions",
        "//packages/cmk-ccc:version",
    ],
)

py_wheel(
    name = "wheel",
    distribution = "cmk-backup",
    strip_path_prefixes = ["packages/cmk-backup"],
    version = "1.0.0",
    visibility = ["//visibility:public"],
    deps = [
        ":gui",
        ":mkbackup",
        ":utils",
    ],
)

build_test(
    name = "build_test",
    targets = ["wheel"],
)

pkg_files(
    name = "mkbackup_bin",
    srcs = ["cmk/backup/mkbackup/__init__.py"],
    attributes = pkg_attributes(
        mode = "0755",
    ),
    renames = {"cmk/backup/mkbackup/__init__.py": "bin/mkbackup"},
)

pkg_files(
    name = "monitor_mkbackup_bin",
    srcs = ["cmk-monitor-mkbackup"],
    attributes = pkg_attributes(
        mode = "0755",
    ),
    prefix = "bin",
)

package_wheel(
    name = "pkg_tar",
    additional_files = [
        ":mkbackup_bin",
        ":monitor_mkbackup_bin",
    ],
    visibility = ["//visibility:public"],
    whl = "wheel",
)

py_cmk_test(
    name = "unit",
    size = "small",
    srcs = glob(["cmk_backup_tests/**/*.py"]),
    deps = [
        ":utils",
        "//packages/cmk-ccc:exceptions",
        "//packages/cmk-crypto",
        requirement("botocore"),
    ],
)

py_requirements_test(
    name = "requirements-test",
    libs = [
        ":gui",
        ":mkbackup",
        ":utils",
    ],
    requirements_in = "requirements.in",
)

sh_library(
    name = "helpers",
    srcs = [
        "cmk-monitor-mkbackup",
    ],
)
