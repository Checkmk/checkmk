"""Macros for creating dependency lists and bills of materials."""

load("@bazel_skylib//rules:run_binary.bzl", "run_binary")
load("@supply_chain_tools//gather_metadata:gather_metadata.bzl", "gather_metadata_info")
load("@supply_chain_tools//gather_metadata:providers.bzl", "TransitiveMetadataInfo")
load("//bazel/rules:rust_crates.bzl", "rust_crate_list")

def _sbom_config_impl(ctx):
    # supply_chain_tools' sbom() does the same, but fails for a target with no
    # package_metadata in its closure, e.g. a Rust binary linking only crates.
    # Then the aspect returns a TransitiveMetadataInfo without trans.
    info = ctx.attr.target[TransitiveMetadataInfo]
    deps = []
    inputs = []
    seen = {}
    for target_metadata in (info.trans.to_list() if hasattr(info, "trans") else []):
        for metadata in target_metadata.metadata.to_list():
            if hasattr(metadata, "metadata") and metadata.metadata.path not in seen:
                seen[metadata.metadata.path] = True
                deps.append({"metadata": metadata.metadata.path})
                inputs.append(metadata.files)
    config = ctx.actions.declare_file(ctx.label.name + ".sbom.config.json")
    ctx.actions.write(config, json.encode({"deps": deps}))
    return [
        DefaultInfo(files = depset([config])),
        OutputGroupInfo(metadata = depset(transitive = inputs)),
    ]

_sbom_config = rule(
    doc = "Writes the config of list_dependencies' --bazel_info: the package_metadata of a target's closure.",
    implementation = _sbom_config_impl,
    attrs = {
        "target": attr.label(aspects = [gather_metadata_info]),
    },
)

def dependency_list(name, sbom_target, manifest_srcs):
    """Generates a JSON list of all dependencies for a given Bazel target and given manifest files

    Args:
        name: base name for the generated targets
        sbom_target: the Bazel target whose closure's package_metadata to list
        manifest_srcs: additional manifest files (e.g. lock files) to pass to list_dependencies_bin
    """
    _sbom_config(
        name = name + "_sbom_config",
        target = sbom_target,
        tags = ["manual"],
    )
    native.filegroup(
        name = name + "_sbom",
        srcs = [":" + name + "_sbom_config"],
        output_group = "metadata",
        tags = ["manual"],
    )

    manifest_args = [
        arg
        for src in manifest_srcs
        for arg in ("--manifest", "$(location " + src + ")")
    ]

    run_binary(
        name = name,
        srcs = [
            ":" + name + "_sbom",
            ":" + name + "_sbom_config",
        ] + manifest_srcs,
        outs = [name + ".json"],
        args = [
            "--bazel_info",
            "$(location :" + name + "_sbom_config)",
            "--out",
            "$(location " + name + ".json)",
        ] + manifest_args,
        tags = ["manual"],
        tool = "//omd/dependency_management:list_dependencies_bin",
    )

def bill_of_materials(name, dependencies, vulnerability_info, root_name = "Checkmk"):
    """Generates a CycloneDX bill of materials from a dependency list.

    Args:
        name: name of the generated target; output is {name}.json
        dependencies: label of the dependency list produced by dependency_list()
        vulnerability_info: yaml with info about vulnerabilities
        root_name: name of the BOM's root component, the product it describes
    """
    args = [
        "--dependencies",
        "$(location " + dependencies + ")",
        "--out",
        "$(location " + name + ".json)",
        "--name",
        root_name,
    ]
    srcs = [dependencies]

    if vulnerability_info:
        args += [
            "--vulnerability_info",
            "$(location " + vulnerability_info + ")",
        ]
        srcs.append(vulnerability_info)

    run_binary(
        name = name,
        srcs = srcs,
        outs = [name + ".json"],
        args = args,
        tags = ["manual"],
        tool = "//omd/dependency_management:bill_of_materials_bin",
    )

def rust_binaries_bill_of_materials(name, root_name, binaries):
    """A BOM of Rust binaries: the crates linked into them and their package_metadata.

    The crates are the ones linked into the binaries (see rust_crates.bzl), other
    dependencies such as OpenSSL come from their package_metadata.

    Args:
        name: prefix of the generated targets; the BOM is {name}_bill_of_materials
        root_name: name of the BOM's root component, the product it describes
        binaries: the Rust binaries the BOM describes
    """
    native.filegroup(
        name = name + "_binaries",
        srcs = binaries,
        tags = ["manual"],
    )
    rust_crate_list(
        name = name + "_crates",
        binaries = binaries,
        tags = ["manual"],
    )
    dependency_list(
        name = name + "_dependencies",
        manifest_srcs = [":" + name + "_crates"],
        sbom_target = ":" + name + "_binaries",
    )
    bill_of_materials(
        name = name + "_bill_of_materials",
        dependencies = ":" + name + "_dependencies",
        root_name = root_name,
        # vulnerability_info.yml describes the site's components, and create_bom
        # rejects analyses of components the BOM does not contain.
        vulnerability_info = None,
    )
