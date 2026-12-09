"""The native libraries of the Windows agent's python-3.cab, for the BOM.

The cab is built from a python-build-standalone release, which ships no
inventory of the libraries it builds CPython with, and CPython's own SPDX
document describes the upstream source release rather than our cab: it names
packages we strip (sqlite, Tcl/Tk), says NOASSERTION for every license, and
lags behind the versions actually compiled in. So the components are declared
here, where a change to what we ship is a reviewed diff, and
:cab_contents_test checks every entry against the built cab, against
python-build-standalone's downloads.json and against the versions compiled
into the binaries.

The wheels of the cab need no entry: they are declared by
windows-requirements.txt and carry their own package metadata, except the
PyYAML of :pyyaml_wheel, which is declared in the BUILD file next to it.

Fields:
    version: what the cab contains. For a library with pbs_entry, the version
        of the pinned python-build-standalone release.
    license: an SPDX identifier under @package_metadata//licenses/spdx.
    cpe: the CPE of the library, with %s for the version.
    evidence: cab members that show the library is in it, as fnmatch patterns
        against lowercase paths from the cab root. A library compiled into the
        interpreter is evidenced by the interpreter.
    pbs_entry: the key in python-build-standalone's downloads.json, or None
        for a library vendored in CPython's own source tree.
    checked_for_python: only for a library without pbs_entry: the CPython
        version whose source tree has this version of it (see Misc/sbom.spdx.json
        of the release). Nothing pins these versions for a test to compare
        with, so :cab_contents_test fails when PYTHON_VERSION_WINDOWS differs:
        check them again on every Python bump.
"""

load("//bazel/rules:dependency_info.bzl", "dependency_info")

PYTHON_CAB_LIBRARIES = {
    "bzip2": {
        "cpe": "cpe:2.3:a:bzip:bzip2:%s:*:*:*:*:*:*:*",
        "evidence": ["dlls/_bz2.pyd"],
        "license": "bzip2-1.0.6",
        "pbs_entry": "bzip2",
        "version": "1.0.8",
    },
    "expat": {
        "checked_for_python": "3.13.18",
        "cpe": "cpe:2.3:a:libexpat_project:libexpat:%s:*:*:*:*:*:*:*",
        "evidence": ["dlls/pyexpat.pyd"],
        "license": "MIT",
        "pbs_entry": None,
        "version": "2.9.0",
    },
    # CPython's hashlib primitives, compiled into the interpreter. Dual
    # licensed Apache-2.0 OR MIT; we declare the Apache-2.0 of the two.
    "hacl-star": {
        "checked_for_python": "3.13.18",
        "cpe": "cpe:2.3:a:hacl-star:hacl-star:%s:*:*:*:*:*:*:*",
        "evidence": ["python3[0-9]*.dll"],
        "license": "Apache-2.0",
        "pbs_entry": None,
        "version": "bb3d0dc8d9d15a5cd51094d5b69e70aa09005ff0",
    },
    # BLAKE2, vendored in CPython's source tree up to 3.13.
    "libb2": {
        "checked_for_python": "3.13.18",
        "cpe": "cpe:2.3:a:blake2:libb2:%s:*:*:*:*:*:*:*",
        "evidence": ["python3[0-9]*.dll"],
        "license": "CC0-1.0",
        "pbs_entry": None,
        "version": "0.98.1",
    },
    "libffi": {
        "cpe": "cpe:2.3:a:libffi_project:libffi:%s:*:*:*:*:*:*:*",
        "evidence": ["dlls/libffi-*.dll"],
        "license": "MIT",
        "pbs_entry": "libffi",
        "version": "3.8.2",
    },
    "mpdecimal": {
        "cpe": "cpe:2.3:a:bytereef:mpdecimal:%s:*:*:*:*:*:*:*",
        "evidence": ["dlls/_decimal.pyd"],
        "license": "BSD-2-Clause",
        "pbs_entry": "mpdecimal",
        "version": "4.0.0",
    },
    # The downloads.json entry is named after the OpenSSL series.
    "openssl": {
        "cpe": "cpe:2.3:a:openssl:openssl:%s:*:*:*:*:*:*:*",
        "evidence": ["dlls/libcrypto-*.dll", "dlls/libssl-*.dll"],
        "license": "Apache-2.0",
        "pbs_entry": "openssl-3.5",
        "version": "3.5.10",
    },
    "xz": {
        "cpe": "cpe:2.3:a:tukaani:xz:%s:*:*:*:*:*:*:*",
        "evidence": ["dlls/_lzma.pyd"],
        "license": "0BSD",
        "pbs_entry": "xz",
        "version": "5.8.4",
    },
    "zlib-ng": {
        "cpe": "cpe:2.3:a:zlib-ng:zlib-ng:%s:*:*:*:*:*:*:*",
        "evidence": ["python3[0-9]*.dll"],
        "license": "Zlib",
        "pbs_entry": "zlib-ng",
        "version": "2.2.4",
    },
}

def python_cab_library_metadata(name):
    """Declares a dependency_info per entry of PYTHON_CAB_LIBRARIES.

    Args:
        name: prefix of the generated targets.

    Returns:
        The labels, for the package_metadata of the cab.
    """
    for library, declared in PYTHON_CAB_LIBRARIES.items():
        dependency_info(
            name = "{}_{}".format(name, library),
            cpe_format_str = declared["cpe"],
            license_kind = "@package_metadata//licenses/spdx:" + declared["license"],
            package_name = library,
            version = declared["version"],
        )
    return [":{}_{}".format(name, library) for library in PYTHON_CAB_LIBRARIES]
