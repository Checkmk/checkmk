"""Module extension declaring the repositories of the Windows agent build."""

load("@bazel_tools//tools/build_defs/repo:http.bzl", "http_archive")
load("//:bazel_variables.bzl", "UPSTREAM_MIRROR_URL")
load("//:package_versions.bzl", "PYTHON_VERSION_WINDOWS")

# The python-build-standalone release whose x86_64-pc-windows-msvc install_only
# archive of PYTHON_VERSION_WINDOWS the cabs are built from, and that archive's
# sha256 (in the release's SHA256SUMS).  The URLs derive from both below, so a
# version bump touches these two lines and PYTHON_VERSION_WINDOWS.
_PBS_RELEASE = "20261201"
_PBS_SHA256 = "f8d22ea1ca7274e0f48910911c0082b5b0562b1dd254d1aafa56887a2b4eee10"

def _repos_impl(_mctx):
    http_archive(
        name = "cabarchive",
        build_file = "//agents/modules/windows:cabarchive.BUILD.bazel",
        integrity = "sha256-tQixytiQhX5V8/eiAnynvtudwF3l7/B/gon5VGIAp6o=",
        strip_prefix = "cabarchive-0.2.5",
        urls = [
            "https://files.pythonhosted.org/packages/source/c/cabarchive/cabarchive-0.2.5.tar.gz",
            UPSTREAM_MIRROR_URL + "cabarchive-0.2.5.tar.gz",
        ],
    )

    # Unpacked by Bazel; its BUILD file leaves out what the cabs never ship.
    archive = "cpython-{version}+{release}-x86_64-pc-windows-msvc-install_only.tar.gz".format(
        release = _PBS_RELEASE,
        version = PYTHON_VERSION_WINDOWS,
    )
    http_archive(
        name = "python_windows_standalone",
        build_file = "//agents/modules/windows:python_windows_standalone.BUILD.bazel",
        sha256 = _PBS_SHA256,
        strip_prefix = "python",
        urls = [
            "https://github.com/astral-sh/python-build-standalone/releases/download/{release}/{archive}".format(
                archive = archive,
                release = _PBS_RELEASE,
            ),
            UPSTREAM_MIRROR_URL + archive,
        ],
    )

repos = module_extension(
    implementation = _repos_impl,
)
