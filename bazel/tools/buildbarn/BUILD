load("@aspect_rules_py//py:defs.bzl", "py_binary", "py_library", "py_pytest_main", "py_test")
load("@cmk_requirements//:requirements.bzl", "requirement")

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

py_pytest_main(
    name = "__test__",
    deps = [requirement("pytest")],
)

py_test(
    name = "unit",
    size = "small",
    srcs = glob(["tests/*.py"]) + [":__test__.py"],
    main = "__test__.py",
    deps = [
        ":__test__",
        ":credential_helper_lib",
        requirement("pytest"),
    ],
)
