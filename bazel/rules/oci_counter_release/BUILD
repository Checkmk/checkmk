load("@rules_shell//shell:sh_library.bzl", "sh_library")
load("//bazel/rules:py_cmk_test.bzl", "py_cmk_test")

exports_files(["release.sh"])

# Lets shellcheck see the script. Nothing depends on this target.
sh_library(
    name = "shell_scripts",
    srcs = ["release.sh"],
)

py_cmk_test(
    name = "test",
    size = "small",
    srcs = ["test_release.py"],
    data = ["release.sh"],
    env = {"RELEASE": "$(rootpath release.sh)"},
    imports = [".."],
)
