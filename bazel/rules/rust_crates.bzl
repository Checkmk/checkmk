"""The Rust crates linked into binaries, for their bills of materials.

The SBOM aspect of supply_chain_tools only sees targets carrying package_metadata,
and crate_universe does not generate that for crates. This aspect collects them
instead: it follows the deps of the Rust targets, which are what gets linked. The
version is the one crate_universe sets on the crate's rust_library, the name is
read from the name of its repository, e.g. "rules_rust++crate+host_crates__clap-4.5.45".

Not followed are proc_macro_deps and the dependencies of build scripts: they run at
build time and do not end up in the binary.
"""

RustCratesInfo = provider(
    doc = "The crates.io crates a target links.",
    fields = {"crates": "depset of (name, version) tuples"},
)

def crate_of(repo_name, version):
    """(name, version) of the crate in a crate_universe repository, or None.

    Args:
        repo_name: canonical name of the repository the crate's rust_library is in.
        version: the version attribute of that rust_library.

    Returns:
        (name, version) for a crate_universe repository, None for any other.
    """
    if "crates__" not in repo_name:
        return None
    name_version = repo_name.rsplit("crates__", 1)[1]

    # Repository names cannot contain "+", crate_universe replaces it in the
    # version's SemVer build metadata, e.g. openssl-src-300.5.2-3.5.2.
    suffix = "-" + version.replace("+", "-")
    if not version or not name_version.endswith(suffix) or len(name_version) == len(suffix):
        fail("Cannot read the name of crate %s %s from its repository %s" % (
            name_version,
            version,
            repo_name,
        ))
    return (name_version[:-len(suffix)], version)

def _rust_crates_aspect_impl(target, ctx):
    if ctx.rule.kind == "cargo_build_script":
        # Its deps are build dependencies.
        return [RustCratesInfo(crates = depset())]
    direct = []
    if ctx.rule.kind.startswith("rust_library"):
        crate = crate_of(target.label.repo_name, ctx.rule.attr.version)
        if crate != None:
            direct.append(crate)
    return [RustCratesInfo(crates = depset(
        direct,
        transitive = [
            dep[RustCratesInfo].crates
            for dep in getattr(ctx.rule.attr, "deps", [])
            if RustCratesInfo in dep
        ],
    ))]

rust_crates_aspect = aspect(
    implementation = _rust_crates_aspect_impl,
    attr_aspects = ["deps"],
    doc = "Collects the crates.io crates a Rust target links, see RustCratesInfo.",
)

def _rust_crate_list_impl(ctx):
    crates = depset(transitive = [b[RustCratesInfo].crates for b in ctx.attr.binaries]).to_list()
    out = ctx.actions.declare_file(ctx.label.name + ".rust_crates.json")
    ctx.actions.write(out, json.encode_indent(
        {
            "binaries": [str(b.label) for b in ctx.attr.binaries],
            "crates": [{"name": name, "version": version} for name, version in sorted(crates)],
        },
        indent = "  ",
    ))
    return [DefaultInfo(files = depset([out]))]

rust_crate_list = rule(
    implementation = _rust_crate_list_impl,
    doc = "Writes the crates.io crates the binaries link to <name>.rust_crates.json.",
    attrs = {
        "binaries": attr.label_list(
            mandatory = True,
            aspects = [rust_crates_aspect],
            doc = "The Rust binaries (or libraries) to list the crates of.",
        ),
    },
)
