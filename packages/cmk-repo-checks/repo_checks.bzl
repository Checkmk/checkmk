"""repo_checks aspect - this repository's own lint checks, one action per target.

The aspect runs cmk/repo_checks/repo_checks.py once per target, with the
checks that apply to it:

- deballast: deps of a py_* target that its own srcs don't import, see
  cmk/repo_checks/deballast.py. The aspect describes each py_* target's
  direct srcs in a JSON file and passes it on along `deps` (DeballastInfo).
- license header: the copyright header of the .py files of py_* targets and
  of filegroups tagged "python" or "lint-with-license-header".
- python extension: Python sources without a .py extension, in the srcs of
  every rule but the pytest_paths helpers of py_test.

Most of the time these checks take is the startup of their Python tool, so
they share one action per target instead of one each. Findings are reported
through the aspect_rules_lint output contract, so they surface wherever the
other linters do.

Interactive use (prints findings to the terminal):
    bazel lint //cmk/...

CI / scripted use (materializes the report files):
    bazel build --config=repo-checks //cmk/...
    find bazel-bin -name "*.AspectRulesLintRepoChecks.out" -size +0c -exec cat {} +
"""

load("@aspect_rules_lint//lint:defs.bzl", "filter_srcs", "output_files", "should_visit")

DeballastInfo = provider(
    doc = "Dep-side interface of a py_* target for the deballast check",
    fields = {
        "dep_json": "File describing the modules the target's direct srcs provide",
    },
)

_MNEMONIC = "AspectRulesLintRepoChecks"

_PY_RULE_KINDS = ["py_library", "py_binary", "py_test"]

_LICENSE_HEADER_FILEGROUP_TAGS = ["python", "lint-with-license-header"]

# Marks the fixtures of the aspect's own test whose findings are deliberate.
_FIXTURE_TAG = "repo-checks-fixture"

def _label_str(label):
    """Plain //pkg:name form for main-repo labels (no canonical @@ prefix)."""
    return "//" + label.package + ":" + label.name

def _write_empty_outputs(ctx, outputs):
    # noop_lint_action(ctx, outputs) would conflict with the run_shell_0.sh
    # file that bazel/tools/lint_astrein.bzl generates.
    ctx.actions.write(outputs.human.out, "")
    ctx.actions.write(outputs.machine.out, "")
    if outputs.human.exit_code:
        ctx.actions.write(outputs.human.exit_code, "0\n")
    if outputs.machine.exit_code:
        ctx.actions.write(outputs.machine.exit_code, "0\n")

def _deballast(target, ctx):
    """Describe a py_* target for deballast and its dependents.

    Returns:
        (DeballastInfo or None, spec File or None, inputs of the check). The
        provider is None for targets deballast doesn't visit, the spec is None
        for visited targets it doesn't check.
    """
    if ctx.rule.kind not in _PY_RULE_KINDS or target.label.workspace_name:
        # External targets (pip libs etc.) are neither analyzed nor described:
        # deps without dep info are treated as implicitly used by the checker.
        return None, None, []

    srcs = []
    for src in getattr(ctx.rule.attr, "srcs", []):
        srcs.extend(src.files.to_list())

    imports = list(getattr(ctx.rule.attr, "imports", []))

    keep_deps = [
        tag[len("deballast-keep="):]
        for tag in ctx.rule.attr.tags
        if tag.startswith("deballast-keep=")
    ]

    dep_json = ctx.actions.declare_file(target.label.name + ".deballast_dep.json")
    ctx.actions.write(dep_json, json.encode({
        "imports": imports,
        "label": _label_str(target.label),
        "package": target.label.package,
        "srcs": [f.short_path for f in srcs],
    }))
    info = DeballastInfo(dep_json = dep_json)

    skip_tags = ("no-deballast", "no-lint")
    if not srcs or any([tag in ctx.rule.attr.tags for tag in skip_tags]):
        return info, None, []

    dep_jsons = [
        dep[DeballastInfo].dep_json
        for dep in getattr(ctx.rule.attr, "deps", [])
        if DeballastInfo in dep
    ]

    spec = ctx.actions.declare_file(target.label.name + ".deballast_spec.json")
    ctx.actions.write(spec, json.encode({
        "dep_attr_labels": [
            _label_str(dep.label)
            for dep in getattr(ctx.rule.attr, "deps", [])
        ],
        "dep_json_paths": [f.path for f in dep_jsons],
        "imports": imports,
        "keep_deps": keep_deps,
        "label": _label_str(target.label),
        "package": target.label.package,
        "srcs": [
            {
                "is_source": f.is_source,
                "path": f.path,
                "short_path": f.short_path,
            }
            for f in srcs
        ],
    }))

    # Only source files are inputs: generated srcs (e.g. the runners of
    # py_doc_test and py_requirements_test) aren't parsed, and requesting them
    # would force building their generators.
    return info, spec, [spec] + dep_jsons + [f for f in srcs if f.is_source]

def _repo_checks_aspect_impl(target, ctx):
    if _FIXTURE_TAG in ctx.rule.attr.tags and not ctx.attr._visit_fixtures:
        return []

    deballast_info, deballast_spec, deballast_inputs = _deballast(target, ctx)

    license_header_visits = should_visit(ctx.rule, _PY_RULE_KINDS, _LICENSE_HEADER_FILEGROUP_TAGS)
    license_header_files = [
        f
        for f in (filter_srcs(ctx.rule) if license_header_visits else [])
        if f.extension == "py"
    ]

    # rules_py's py_test adds a <test>.pytest_paths helper with the test's own
    # srcs and tags; checking it would only repeat the check of the test.
    python_extension_files = filter_srcs(ctx.rule) if (
        hasattr(ctx.rule.attr, "srcs") and
        ctx.rule.kind != "pytest_paths" and
        "no-python-extension-checker" not in ctx.rule.attr.tags
    ) else []

    # The extension check visits only rules with source files: the
    # node_modules/<package>/dir filegroups of npm list their package's
    # directory, so outputs of their own would lie inside it.
    python_extension_visits = len(python_extension_files) > 0

    providers = [] if deballast_info == None else [deballast_info]
    if deballast_info == None and not license_header_visits and not python_extension_visits:
        return providers

    outputs, info = output_files(_MNEMONIC, target, ctx)
    providers.append(info)
    if deballast_spec == None and not license_header_files and not python_extension_files:
        _write_empty_outputs(ctx, outputs)
        return providers

    args = ctx.actions.args()
    args.use_param_file("@%s")
    args.set_param_file_format("multiline")
    args.add("--human", outputs.human.out)
    args.add("--machine", outputs.machine.out)
    all_outputs = [outputs.human.out, outputs.machine.out]
    if outputs.human.exit_code and outputs.machine.exit_code:
        # Exit codes land in files so the build succeeds; `bazel lint` reads
        # them. Without them (--fail-on-violation) the checker's own exit
        # code fails the action.
        args.add("--human-exit-code", outputs.human.exit_code)
        args.add("--machine-exit-code", outputs.machine.exit_code)
        all_outputs += [outputs.human.exit_code, outputs.machine.exit_code]
    if deballast_spec != None:
        args.add("--deballast-spec", deballast_spec)
    args.add_all("--license-header", license_header_files)
    args.add_all("--python-extension", python_extension_files)

    ctx.actions.run(
        inputs = depset(deballast_inputs + license_header_files + python_extension_files),
        outputs = all_outputs,
        executable = ctx.attr._checker[DefaultInfo].files_to_run,
        arguments = [args],
        mnemonic = _MNEMONIC,
        progress_message = "Running the repo checks on %{label}",
    )

    return providers

def lint_repo_checks_aspect(binary, visit_fixtures = False):
    """The repo_checks aspect.

    Args:
        binary: the checker, cmk/repo_checks/repo_checks.py
        visit_fixtures: whether to check the targets tagged "repo-checks-fixture",
            which only the aspect's own test does

    Returns:
        The aspect.
    """
    return aspect(
        implementation = _repo_checks_aspect_impl,
        attr_aspects = ["deps"],
        attrs = {
            "_checker": attr.label(
                default = binary,
                executable = True,
                cfg = "exec",
            ),
            "_options": attr.label(default = "@aspect_rules_lint//lint:options"),
            "_visit_fixtures": attr.bool(default = visit_fixtures),
        },
    )
