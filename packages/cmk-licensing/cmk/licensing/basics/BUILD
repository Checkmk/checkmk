load("@aspect_rules_py//py:defs.bzl", "py_library")

# The part of cmk.licensing that sitecustomize.py needs to decide the license
# options on startup of every site Python process. Everything else lives in
# //packages/cmk-licensing.
py_library(
    name = "basics",
    srcs = glob(["**/*.py"]),
    imports = ["../../.."],
    visibility = [
        "//cmk:__pkg__",
        "//cmk/gui_plugins/internal:__pkg__",
        "//cmk/plugins/checkmk/cli:__subpackages__",
        "//non-free/nonfree_tests/testlib/common/licensing:__pkg__",
        "//non-free/nonfree_tests/testlib/system:__pkg__",
        "//non-free/nonfree_tests/testlib/system/licensing:__pkg__",
        "//non-free/nonfree_tests/testlib/unit:__pkg__",
        "//non-free/packages/cmk-ai-control-plane:__pkg__",
        "//non-free/packages/cmk-data-backend:__pkg__",
        "//non-free/packages/cmk-robotmk:__pkg__",
        "//omd/packages/Python:__pkg__",
        "//packages/cmk-agent-receiver:__subpackages__",
        "//packages/cmk-licensing:__subpackages__",
    ],
    deps = [
        # Keep this to the standard library and these: sitecustomize.py imports
        # this package in every site Python process.
        # Enforced by //omd/packages/Python:sitecustomize_deps_test.
        "//packages/cmk-ccc:fileio",
        "//packages/cmk-ccc:version",
    ],
)
