load("@cmk_requirements//:requirements.bzl", "requirement")
load("//bazel/rules:py_cmk_test.bzl", "py_cmk_test")

py_cmk_test(
    name = "unit",
    srcs = glob(["**/*.py"]),
    deps = [
        "//cmk/utils:paths",
        "//packages/cmk-crypto",
        "//packages/cmk-fastapi",
        "//packages/cmk-maps:backend",
        requirement("fastapi"),
        requirement("httpx2"),
        requirement("python-multipart"),
        requirement("starlette"),
        requirement("uvicorn"),
    ],
)
