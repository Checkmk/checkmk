load("@aspect_rules_py//py:defs.bzl", "py_binary")
load("@bazel_skylib//rules:copy_file.bzl", "copy_file")
load("@bazel_skylib//rules:run_binary.bzl", "run_binary")
load("@cmk_requirements//:requirements.bzl", "requirement")
load("//bazel/rules:pkg.bzl", "pkg_tar")
load("//bazel/rules:py_cmk_test.bzl", "py_cmk_test")
load(":dependency_management.bzl", "bill_of_materials", "dependency_list")

# The BOMs of the agents' binaries, built next to them, use the same
# vulnerability analyses as the site's.
exports_files(["vulnerability_info.yml"])

py_binary(
    name = "list_dependencies_bin",
    srcs = [
        "cyclonedx.py",
        "list_dependencies.py",
        "pnpm_parser.py",
    ],
    imports = ["."],
    main = "list_dependencies.py",
    visibility = [
        # The agents' binaries build their own BOMs next to them.
        "//agents/modules/windows:__pkg__",
        "//non-free/packages/cmk-update-agent:__pkg__",
        "//omd:__subpackages__",
        "//packages/cmk-agent-ctl:__pkg__",
        "//packages/mk-oracle:__pkg__",
        "//packages/mk-sql:__pkg__",
    ],
    deps = [
        requirement("pydantic"),
        requirement("pyyaml"),
        requirement("toml"),
    ],
)

py_binary(
    name = "bill_of_materials_bin",
    srcs = [
        "create_bom.py",
        "cyclonedx.py",
    ],
    data = [
        "automatically_researched_licenses.json",
        "manually_researched_licenses.json",
    ],
    imports = ["."],
    main = "create_bom.py",
    visibility = [
        # The agents' binaries build their own BOMs next to them.
        "//agents/modules/windows:__pkg__",
        "//non-free/packages/cmk-update-agent:__pkg__",
        "//omd:__subpackages__",
        "//packages/cmk-agent-ctl:__pkg__",
        "//packages/mk-oracle:__pkg__",
        "//packages/mk-sql:__pkg__",
    ],
    deps = [
        requirement("pydantic"),
        requirement("pyyaml"),
    ],
)

bill_of_materials(
    name = "bill_of_materials",
    dependencies = ":list_of_dependencies",
    vulnerability_info = "vulnerability_info.yml",
)

py_cmk_test(
    name = "test_licenses",
    srcs = [
        "cyclonedx.py",
        "test_licenses.py",
    ],
    data = [
        "automatically_researched_licenses.json",
        "manually_researched_licenses.json",
        ":list_of_dependencies",
    ],
    imports = ["."],
    deps = [
        requirement("pydantic"),
        requirement("pyspdx"),
    ],
)

py_cmk_test(
    name = "test_cyclonedx",
    srcs = [
        "cyclonedx.py",
        "test_cyclonedx.py",
    ],
    imports = ["."],
    deps = [
        requirement("pydantic"),
    ],
)

py_cmk_test(
    name = "test_list_dependencies",
    srcs = [
        "cyclonedx.py",
        "list_dependencies.py",
        "pnpm_parser.py",
        "test_list_dependencies.py",
    ],
    imports = ["."],
    deps = [
        requirement("pydantic"),
        requirement("pyyaml"),
        requirement("toml"),
    ],
)

py_cmk_test(
    name = "test_manual_dep_manifest",
    srcs = [
        "cyclonedx.py",
        "list_dependencies.py",
        "pnpm_parser.py",
        "test_manual_dependency_manifest.py",
    ],
    data = [
        "manual_dependency_manifest.yml",
        "//non-free/packages/cmk-update-agent:vendored_wheels",
        "//third_party:third_party_archives",
    ],
    imports = ["."],
    # The manifest covers non-free paths, which a GPL checkout does not ship.
    target_compatible_with = select({
        "@//:gpl+nonfree_repo": [],
        "@//:gpl_repo": ["@platforms//:incompatible"],
    }),
    deps = [
        requirement("pydantic"),
        requirement("pyyaml"),
        requirement("toml"),
    ],
)

py_binary(
    name = "research_licenses",
    srcs = [
        "cyclonedx.py",
        "research_licenses.py",
    ],
    args = [
        "--dependencies",
        "$(location list_of_dependencies)",
        "--out",
        "$(location automatically_researched_licenses.json)",
    ],
    data = [
        "automatically_researched_licenses.json",
        "manually_researched_licenses.json",
        ":list_of_dependencies",
    ],
    imports = ["."],
    main = "research_licenses.py",
    deps = [
        requirement("pydantic"),
        requirement("pyspdx"),
        requirement("requests"),
    ],
)

py_binary(
    name = "lint_vulnerability_info",
    srcs = ["lint_vulnerability_info.py"],
    imports = ["."],
    main = "lint_vulnerability_info.py",
    deps = [
        requirement("pyyaml"),
        requirement("requests"),
    ],
)

dependency_list(
    name = "list_of_dependencies",
    manifest_srcs = [
        "//:Cargo.lock",
        "//:pnpm-lock.yaml",
        "//:runtime-requirements.txt",
        "//agents/modules/windows:python_cab_embedded",
        "//agents/modules/windows:windows-requirements.txt",
        "manual_dependency_manifest.yml",
    ],
    sbom_target = "//omd:deps_packages_base",
)

py_binary(
    name = "generate_bom_csv_py",
    srcs = ["generate_bom_csv.py"],
    imports = ["."],
    visibility = ["//omd:__subpackages__"],
)

run_binary(
    name = "generate_bom_csv",
    srcs = [":bill_of_materials"],
    outs = ["bill-of-materials.csv"],
    args = [
        "--bom",
        "$(location :bill_of_materials)",
        "--out",
        "$(location bill-of-materials.csv)",
    ],
    tool = ":generate_bom_csv_py",
)

run_binary(
    name = "build_bom_texts_pdf",
    srcs = [":generate_bom_csv"],
    outs = ["License_texts.pdf"],
    args = [
        "--pdf",
        "$(location License_texts.pdf)",
        "--csv",
        "$(location :generate_bom_csv)",
    ],
    tool = ":build_bom_texts_pdf_py",
)

py_binary(
    name = "build_bom_texts_pdf_py",
    srcs = ["build_bom_texts_pdf.py"],
    data = [
        "Calibri.ttf",
        "checkmk_logo.svg",
        ":license_texts",
    ],
    imports = ["."],
    deps = [
        requirement("reportlab"),
        requirement("svglib"),
    ],
)

filegroup(
    name = "license_texts",
    srcs = glob([
        "license_texts/*.txt",
    ]),
)

# We used to ship it with the dashes, let's keep that
copy_file(
    name = "bill_of_materials_renamed",
    src = ":bill_of_materials",
    out = "bill-of-materials.json",
)

pkg_tar(
    name = "license_info",
    srcs = [
        ":bill_of_materials_renamed",
        ":build_bom_texts_pdf",
        ":generate_bom_csv",
    ],
    package_dir = "share/doc/",
    package_file_name = "license_info_archive.tar",
    stamp = 1,
    visibility = ["//omd:__subpackages__"],
)
