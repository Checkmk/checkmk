# Not public, but the rule that rules_py's py_test uses, tested on its own below
# buildifier: disable=bzl-visibility
load("@aspect_rules_py//py/private:py_pytest_main.bzl", "pytest_paths")
load("//bazel/rules:py_cmk_test.bzl", "py_cmk_test")
load(":configuration_test.bzl", "stays_in_configuration_test")
load(":pytest_paths_test.bzl", "writes_test_paths_test")

# Only analysed, by the test below
py_cmk_test(
    name = "probe",
    size = "small",
    srcs = ["test_probe.py"],
    imports = [".."],
    tags = ["manual"],
)

stays_in_configuration_test(
    name = "py_test_stays_in_configuration_test",
    target_under_test = ":probe",
)

# Only analysed, by the test below. No py_test has srcs in the root package, so this takes the
# rule of rules_py that py_test uses, with a file from there.
pytest_paths(
    name = "root_package.pytest_paths",
    testonly = True,
    srcs = [
        "test_probe.py",
        "//:pyproject.toml",
    ],
    tags = ["manual"],
)

writes_test_paths_test(
    name = "root_package_is_a_test_path_test",
    expected = ".\nbazel/rules/rules_py_tests",
    target_under_test = ":root_package.pytest_paths",
)
