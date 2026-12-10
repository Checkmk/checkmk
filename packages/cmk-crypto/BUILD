load("@aspect_rules_py//py:defs.bzl", "py_library")
load("@bazel_skylib//rules:build_test.bzl", "build_test")
load("@cmk_requirements//:requirements.bzl", "requirement")
load("@rules_python//python:packaging.bzl", "py_wheel")
load("//bazel/rules:doctest.bzl", "py_doc_test")
load("//bazel/rules:package_wheel.bzl", "package_wheel")
load("//bazel/rules:py_cmk_test.bzl", "py_cmk_test")
load("//bazel/rules:py_requirements_test.bzl", "py_requirements_test")

exports_files([
    "dev-requirements.in",
    "requirements.in",
])

py_library(
    name = "cmk-crypto",
    srcs = [
        "cmk/crypto/__init__.py",
        "cmk/crypto/certificate.py",
        "cmk/crypto/deprecated.py",
        "cmk/crypto/der.py",
        "cmk/crypto/hash.py",
        "cmk/crypto/issued_certificates.py",
        "cmk/crypto/keys.py",
        "cmk/crypto/password.py",
        "cmk/crypto/password_hashing.py",
        "cmk/crypto/pem.py",
        "cmk/crypto/secrets.py",
        "cmk/crypto/symmetric.py",
        "cmk/crypto/totp.py",
        "cmk/crypto/x509.py",
    ],
    data = [":py_typed"],
    imports = ["."],
    visibility = ["//:__subpackages__"],
    deps = [
        # This is meant to be a leaf package. Don't depend on cmk.ccc.
        requirement("bcrypt"),
        requirement("cryptography"),
        requirement("python-dateutil"),
    ],
)

py_doc_test(
    name = "doctest",
    size = "small",
    srcs = ["cmk-crypto"],
)

py_cmk_test(
    name = "unit",
    size = "small",
    srcs = glob(["cmk_crypto_tests/**/*.py"]),
    deps = [
        ":cmk-crypto",
        requirement("cryptography"),
        requirement("time-machine"),
        requirement("python-dateutil"),
    ],
)

py_wheel(
    name = "wheel",
    distribution = "cmk-crypto",
    strip_path_prefixes = ["packages/cmk-crypto"],
    version = "1.1.0",
    visibility = ["//visibility:public"],
    deps = [
        ":cmk-crypto",
        ":py_typed",
    ],
)

build_test(
    name = "build_test",
    targets = ["wheel"],
)

filegroup(
    name = "py_typed",
    srcs = ["cmk/crypto/py.typed"],
)

package_wheel(
    name = "pkg_tar",
    visibility = ["//visibility:public"],
    whl = "wheel",
)

sh_library(
    name = "helpers",
    srcs = [
        "run",
    ],
)

py_requirements_test(
    name = "requirements-test",
    libs = [":cmk-crypto"],
    requirements_in = "requirements.in",
)
