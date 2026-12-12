load("@aspect_rules_py//py:defs.bzl", "py_binary", "py_library", "py_pytest_main", "py_test")
load("@cmk_requirements//:requirements.bzl", "requirement")

py_binary(
    name = "check_no_remote_cache_tags",
    srcs = ["check_no_remote_cache_tags.py"],
)

py_binary(
    name = "check_thirdparty_modules",
    srcs = ["check_thirdparty_modules.py"],
)

py_library(
    name = "artifact_names",
    srcs = [
        "lib/__init__.py",
        "lib/artifact_names.py",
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
    main = "docker_rebuild.py",
    deps = [":artifact_names"],
)

py_binary(
    name = "collect_rust_tests",
    srcs = ["collect_rust_tests.py"],
    main = "collect_rust_tests.py",
    tags = ["manual"],
)

py_pytest_main(
    name = "__unit_test__",
    deps = [requirement("pytest")],
)

py_test(
    name = "unit",
    size = "small",
    srcs = glob(["tests/*.py"]) + [":__unit_test__.py"],
    imports = ["."],
    main = "__unit_test__.py",
    deps = [
        ":__unit_test__",
        ":check_no_remote_cache_tags",
        ":check_thirdparty_modules",
        ":docker_rebuild_lib",
        requirement("pytest"),
    ],
)
