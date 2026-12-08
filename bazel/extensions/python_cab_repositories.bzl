"""Module extension declaring the repositories of the Windows agent build."""

load("@bazel_tools//tools/build_defs/repo:http.bzl", "http_archive", "http_file")
load("//:bazel_variables.bzl", "UPSTREAM_MIRROR_URL")
load("//:package_versions.bzl", "PYTHON_VERSION_WINDOWS")

# The python-build-standalone release whose x86_64-pc-windows-msvc install_only
# archive of PYTHON_VERSION_WINDOWS the cabs are built from, and that archive's
# sha256 (in the release's SHA256SUMS).  The URLs derive from both below, so a
# version bump touches these two lines and PYTHON_VERSION_WINDOWS.
_PBS_RELEASE = "20261201"
_PBS_SHA256 = "15514be1c882f7a00956f34343ff18a5ba02410fb3c610deff24a504fbe94be6"

# sha256 of pythonbuild/downloads.json at the _PBS_RELEASE tag: the versions and
# licenses of the libraries python-build-standalone builds CPython with. Read by
# //agents/modules/windows:cab_contents_test, which checks the declaration in
# python_cab_libraries.bzl against it.
_PBS_DOWNLOADS_SHA256 = "6adca32f25bdab014b821141fc60dc398ea522e64b98e6daaf157dfcf59445c3"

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

    # The sources of //agents/modules/windows:pyyaml_wheel, whose version must match.
    # TODO: Drop it once PyYAML publishes win_amd64 wheels for PYTHON_VERSION_WINDOWS.
    http_archive(
        name = "pyyaml_sdist",
        build_file = "//agents/modules/windows:pyyaml.BUILD.bazel",
        sha256 = "d76623373421df22fb4cf8817020cbb7ef15c725b9d5e45f17e189bfc384190f",
        strip_prefix = "pyyaml-6.0.3",
        urls = [
            "https://files.pythonhosted.org/packages/source/p/pyyaml/pyyaml-6.0.3.tar.gz",
            UPSTREAM_MIRROR_URL + "pyyaml-6.0.3.tar.gz",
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

    pbs_downloads = "python-build-standalone-{release}-downloads.json".format(release = _PBS_RELEASE)
    http_file(
        name = "python_cab_pbs_downloads",
        downloaded_file_path = "downloads.json",
        sha256 = _PBS_DOWNLOADS_SHA256,
        urls = [
            "https://raw.githubusercontent.com/astral-sh/python-build-standalone/{release}/pythonbuild/downloads.json".format(
                release = _PBS_RELEASE,
            ),
            UPSTREAM_MIRROR_URL + pbs_downloads,
        ],
    )

repos = module_extension(
    implementation = _repos_impl,
)
