load("@aspect_rules_py//py:defs.bzl", "py_library")
load("@cmk_requirements//:requirements.bzl", "requirement")
load("@rules_python//python:packaging.bzl", "py_wheel")
load("@rules_shell//shell:sh_library.bzl", "sh_library")
load("//bazel/rules:py_cmk_test.bzl", "py_cmk_test")
load("//bazel/rules:py_requirements_test.bzl", "py_requirements_test")

exports_files([
    "dev-requirements.in",
    "requirements.in",
])

py_library(
    name = "cmk-dev-site",
    srcs = [
        "cmk_dev_site/__init__.py",
        "cmk_dev_site/cmk/__init__.py",
        "cmk_dev_site/cmk/rest_api.py",
        "cmk_dev_site/cmk_dev_install.py",
        "cmk_dev_site/cmk_dev_install_site.py",
        "cmk_dev_site/cmk_dev_site.py",
        "cmk_dev_site/omd/__init__.py",
        "cmk_dev_site/saas/__init__.py",
        "cmk_dev_site/saas/config.py",
        "cmk_dev_site/saas/constants.py",
        "cmk_dev_site/saas/oidc_service.py",
        "cmk_dev_site/utils/__init__.py",
        "cmk_dev_site/utils/cli.py",
        "cmk_dev_site/utils/log.py",
        "cmk_dev_site/utils/update_check.py",
        "cmk_dev_site/version.py",
    ],
    imports = ["."],
    visibility = ["//visibility:public"],
    deps = [
        requirement("checkmk-dev-tools"),
        requirement("cryptography"),
        requirement("fastapi"),
        requirement("pydantic"),
        requirement("pyjwt"),
        requirement("python-multipart"),
        requirement("requests"),
        requirement("uvicorn"),
    ],
)

py_cmk_test(
    name = "unit",
    size = "small",
    srcs = glob([
        "cmk_dev_tests/*.py",
        "cmk_dev_tests/omd/**/*.py",
        "cmk_dev_tests/utils/**/*.py",
    ]),
    data = [
        "//scripts:cmk-dev-install.py",
        "//scripts:cmk-dev-install-site.py",
        "//scripts:cmk-dev-site.py",
        "//scripts:cmk-dev-site-mock-auth.py",
    ],
    deps = [
        ":cmk-dev-site",
        requirement("fastapi"),
        requirement("pyjwt"),
    ],
)

# The cmk-werk-zeug tools (ADR-0006): flat modules next to cmk_dev_site. Their versions
# and wheels are in <module>/pyproject.toml, not here (ADR-0008).

# Code the tools share (ADR-0006), no tool of its own
py_library(
    name = "cmk-dev-lib",
    srcs = glob(["cmk_dev_lib/**/*.py"]),
    data = ["cmk_dev_lib/py.typed"],
    imports = ["."],
    deps = [
        requirement("aiohttp"),
        requirement("jeepney"),
        requirement("pydantic"),
        requirement("python-jenkins"),
        requirement("rich"),
        requirement("secretstorage"),
        requirement("textual"),
        requirement("trickkiste"),
    ],
)

# What cmk-dev-ai and tests/qa_metrics use: code ownership without the cmk-components TUI
py_library(
    name = "code-ownership",
    srcs = [
        "cmk_components/__init__.py",
        "cmk_components/code_ownership.py",
    ],
    data = ["cmk_components/py.typed"],
    imports = ["."],
    visibility = ["//visibility:public"],
    deps = [
        requirement("pydantic"),
    ],
)

filegroup(
    name = "code-ownership-typed",
    srcs = ["cmk_components/py.typed"],
)

py_wheel(
    name = "code-ownership-wheel",
    distribution = "cmk-code-ownership",
    python_requires = ">=3.14",  # the repo formatter emits PEP 758 syntax
    requires = ["pydantic>=2"],
    strip_path_prefixes = ["packages/cmk-dev"],
    summary = "Components and code owners as declared by a repository's OWNERS files",
    version = "1.0.0",
    visibility = ["//visibility:public"],
    deps = [
        ":code-ownership",
        ":code-ownership-typed",
    ],
)

py_library(
    name = "cmk-components",
    srcs = ["cmk_components/cli.py"],
    imports = ["."],
    deps = [
        ":cmk-dev-lib",
        ":code-ownership",
        requirement("aiohttp"),
        requirement("argcomplete"),
        requirement("pyyaml"),
        requirement("rich"),
        requirement("textual"),
        requirement("trickkiste"),
        requirement("vcrpy"),
    ],
)

filegroup(
    name = "example-playbooks",
    srcs = glob(["cmk_up/example-playbooks/*.yaml"]),
)

# Imported by the example playbooks via their `imports:` key, not from Python
py_library(
    name = "example-hostgen",
    srcs = ["cmk_up/example-playbooks/hostgen.py"],
    data = [":example-playbooks"],
)

py_library(
    name = "cmk-up",
    srcs = glob(["cmk_up/*.py"]),
    data = [
        "cmk_up/py.typed",
        ":example-hostgen",
        ":example-playbooks",
    ],
    imports = ["."],
    deps = [
        ":cmk-dev-site",
        requirement("pyyaml"),
        requirement("requests"),
        requirement("rich"),
        requirement("textual"),
        requirement("trickkiste"),
    ],
)

py_library(
    name = "gmine",
    srcs = glob(["gmine/*.py"]),
    data = ["gmine/py.typed"] + glob(["gmine/resources/*"]),
    imports = ["."],
    deps = [
        ":cmk-dev-lib",
        requirement("aiohttp"),
        requirement("rich"),
        requirement("textual"),
        requirement("tomlkit"),
        requirement("trickkiste"),
    ],
)

# Experiments. Nothing may depend on this.
py_library(
    name = "incubator",
    srcs = glob(["incubator/*.py"]),
    data = ["incubator/py.typed"],
    imports = ["."],
    deps = [
        ":cmk-dev-lib",
        ":cmk-up",
        ":code-ownership",
        requirement("aiohttp"),
        requirement("argcomplete"),
        requirement("pydantic"),
        requirement("python-jenkins"),
        requirement("pyyaml"),
        requirement("rich"),
        requirement("sqlalchemy"),
        requirement("textual"),
        requirement("trickkiste"),
    ],
)

# Only provides the commands in .venv/bin. No dependencies on purpose: the venv runs the
# sources sitecustomize.py puts on sys.path.
py_wheel(
    name = "wheel_entrypoint_only",
    distribution = "cmk-dev-entrypoint",
    entry_points = {"console_scripts": [
        "ci-build-metrics = incubator.ci_build_metrics:main",
        "cmk-check-plugins = incubator.cmk_check_plugins:main",
        "cmk-cockpit = incubator.cmk_cockpit:main",
        "cmk-components = cmk_components.cli:main",
        "cmk-infect = incubator.cmk_infect:main",
        "cmk-setup = cmk_up.cli:main",
        "cmk-up = cmk_up.cli:main",
        "cockpit = incubator.cmk_cockpit:main",
        "gmine = gmine:main",
        "update-gerrit-changes = incubator.update_gerrit_changes:main",
    ]},
    version = "1.0.0",
    visibility = ["//visibility:public"],
)

# Lets shellcheck see the script. Nothing depends on this target.
sh_library(
    name = "shell_scripts",
    srcs = ["publish-single-tool-manually.sh"],
)

py_cmk_test(
    name = "cmk_dev_lib_unit",
    size = "small",
    srcs = glob(["cmk_dev_tests/cmk_dev_lib/**/*.py"]),
    deps = [
        ":cmk-dev-lib",
        requirement("aiohttp"),
        requirement("secretstorage"),
        requirement("textual"),
    ],
)

py_cmk_test(
    name = "cmk_components_unit",
    size = "small",
    srcs = glob(["cmk_dev_tests/cmk_components/*.py"]),
    deps = [":cmk-components"],
)

py_cmk_test(
    name = "code_ownership_system",
    size = "medium",
    srcs = ["cmk_dev_tests/cmk_components/system/test_code_ownership_system.py"],
    deps = [":code-ownership"],
)

py_cmk_test(
    name = "cmk_components_system",
    size = "medium",
    srcs = ["cmk_dev_tests/cmk_components/system/test_cmk_components_system.py"],
    tags = ["manual"],
    deps = [":cmk-components"],
)

py_cmk_test(
    name = "cmk_up_unit",
    size = "large",
    srcs = glob(["cmk_dev_tests/cmk_up/*.py"]),
    data = ["docs/cmk-up.md"],
    deps = [
        ":cmk-up",
        requirement("playwright"),
        requirement("requests"),
        requirement("rich"),
        requirement("textual"),
        requirement("trickkiste"),
    ],
)

py_cmk_test(
    name = "cmk_up_system",
    size = "enormous",
    srcs = glob(["cmk_dev_tests/cmk_up/system/*.py"]),
    tags = ["manual"],
    deps = [":cmk-up"],
)

py_cmk_test(
    name = "gmine_unit",
    size = "large",
    srcs = glob(["cmk_dev_tests/gmine/*.py"]),
    deps = [
        ":gmine",
        requirement("aiohttp"),
        requirement("rich"),
        requirement("textual"),
    ],
)

py_cmk_test(
    name = "incubator_unit",
    size = "medium",
    srcs = glob(["cmk_dev_tests/incubator/*.py"]),
    deps = [
        ":incubator",
        requirement("aiohttp"),
        requirement("rich"),
        requirement("textual"),
        requirement("trickkiste"),
    ],
)

py_requirements_test(
    name = "requirements-test",
    dev_requirements_in = "dev-requirements.in",
    known_undeclared = [
        # this package's own modules
        "cmk-components",
        "cmk-dev-lib",
        "cmk-dev-site",
        "cmk-up",
        "gmine",
        # optional
        "odf",  # ci-build-metrics, when asked for a spreadsheet
        "playwright",  # cmk-up --demo
    ],
    known_unused = [
        "python-multipart",  # imported by fastapi for form data, not by cmk_dev_site
    ],
    libs = [
        ":cmk-components",
        ":cmk-dev-lib",
        ":cmk-dev-site",
        ":cmk-up",
        ":code-ownership",
        ":gmine",
        ":incubator",
    ],
    requirements_in = "requirements.in",
)
