load("@aspect_rules_py//py:defs.bzl", "py_binary", "py_library")
load("//bazel/rules:py_cmk_test.bzl", "py_cmk_test")

# The developer's login for the remote executor of --config=qemu-remote
# (bazel/rc/qemu-remote.rc). Bazel starts it when it connects, by its name in
# bazel_env: buildbarn-login.
py_library(
    name = "credential_helper_lib",
    srcs = ["credential_helper.py"],
    imports = ["."],
)

py_binary(
    name = "credential_helper",
    srcs = ["login.py"],
    main = "login.py",
    visibility = ["//bazel/tools:__pkg__"],
    deps = [":credential_helper_lib"],
)

py_cmk_test(
    name = "unit",
    size = "small",
    srcs = glob(["tests/*.py"]),
    deps = [":credential_helper_lib"],
)
