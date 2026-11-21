"""Unit tests for reading crates from crate_universe's repository names."""

load("@bazel_skylib//lib:unittest.bzl", "asserts", "unittest")
load("//bazel/rules:rust_crates.bzl", "crate_of")

def _name_with_dashes_test_impl(ctx):
    env = unittest.begin(ctx)
    asserts.equals(
        env,
        ("windows-sys", "0.59.0"),
        crate_of("rules_rust++crate+host_crates__windows-sys-0.59.0", "0.59.0"),
    )
    return unittest.end(env)

name_with_dashes_test = unittest.make(_name_with_dashes_test_impl)

def _name_with_underscores_test_impl(ctx):
    env = unittest.begin(ctx)
    asserts.equals(
        env,
        ("clap_builder", "4.5.45"),
        crate_of("rules_rust++crate+host_crates__clap_builder-4.5.45", "4.5.45"),
    )
    return unittest.end(env)

name_with_underscores_test = unittest.make(_name_with_underscores_test_impl)

def _version_with_build_metadata_test_impl(ctx):
    env = unittest.begin(ctx)
    asserts.equals(
        env,
        ("openssl-src", "300.5.2+3.5.2"),
        crate_of("rules_rust++crate+host_crates__openssl-src-300.5.2-3.5.2", "300.5.2+3.5.2"),
    )
    asserts.equals(
        env,
        ("wasi", "0.11.1+wasi-snapshot-preview1"),
        crate_of(
            "rules_rust++crate+host_crates__wasi-0.11.1-wasi-snapshot-preview1",
            "0.11.1+wasi-snapshot-preview1",
        ),
    )
    return unittest.end(env)

version_with_build_metadata_test = unittest.make(_version_with_build_metadata_test_impl)

def _other_repository_test_impl(ctx):
    env = unittest.begin(ctx)
    asserts.equals(env, None, crate_of("", "1.0.0"))
    asserts.equals(env, None, crate_of("rules_rust+", "0.68.1"))
    return unittest.end(env)

other_repository_test = unittest.make(_other_repository_test_impl)

def rust_crates_test_suite(name):
    unittest.suite(
        name,
        name_with_dashes_test,
        name_with_underscores_test,
        version_with_build_metadata_test,
        other_repository_test,
    )
