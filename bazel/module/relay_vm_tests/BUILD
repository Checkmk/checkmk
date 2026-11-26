load("@rules_uv//uv:pip.bzl", "pip_compile")
load("//:bazel_variables.bzl", "UV_PIP_COMPILE_ARGS")
load("//bazel/rules:requirements.bzl", "compile_requirements_in")

exports_files([
    "requirements.in",
    "requirements.txt",
])

# The Python closure of the relay VM test runner (requirements.in), the lock
# of the @relay_vm_tests_requirements hub (bazel/module/relay_vm_tests.MODULE.bazel).
# Constrained to the repo lock: shared packages stay at the repo's versions.
compile_requirements_in(
    name = "requirements-in",
    constraints = ["//:requirements.txt"],
    requirements = [":requirements.in"],
)

pip_compile(
    name = "requirements",
    args = UV_PIP_COMPILE_ARGS,
    requirements_in = ":requirements-in",
    requirements_txt = ":requirements.txt",
    tags = ["manual"],
)
