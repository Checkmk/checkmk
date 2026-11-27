load("//bazel/rules:py_cmk_test.bzl", "py_cmk_test")
load(":configuration_test.bzl", "stays_in_configuration_test")

# Only analysed, by the test below
py_cmk_test(
    name = "probe",
    size = "small",
    srcs = ["test_probe.py"],
    tags = ["manual"],
)

stays_in_configuration_test(
    name = "py_test_stays_in_configuration_test",
    target_under_test = ":probe",
)
