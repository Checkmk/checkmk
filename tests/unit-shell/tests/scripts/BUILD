load("//bazel/rules:shunit2.bzl", "shunit2_test")

# For the shell linter, which doesn't visit the tests
sh_library(
    name = "tests_sh",
    srcs = glob(["test_*.sh"]),
)

[
    shunit2_test(
        name = src.replace(".sh", ""),
        src = src,
        deps = ["//tests/scripts:tests_sh"],
    )
    for src in glob(["test_*.sh"])
]
