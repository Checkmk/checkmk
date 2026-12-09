"""The repo_checks aspect's reports on fixture targets, for test_repo_checks_aspect.py.

An analysis test can't see the actions an aspect registers, so the test runs
the aspect for real and reads which checks ran from each target's SARIF report.
"""

load("//bazel/tools:aspects.bzl", "repo_checks")
load("//packages/cmk-repo-checks:repo_checks.bzl", "lint_repo_checks_aspect")

# The one of //bazel/tools:aspects.bzl, but also checking the fixtures with
# deliberate findings, which `bazel lint` leaves out.
_repo_checks = lint_repo_checks_aspect(
    binary = Label("//packages/cmk-repo-checks:repo_checks_bin"),
    visit_fixtures = True,
)

def _repo_checks_reports_impl(ctx):
    manifest = {}
    reports = []
    for target in ctx.attr.targets:
        machine = target[OutputGroupInfo].rules_lint_machine.to_list() if (
            OutputGroupInfo in target and hasattr(target[OutputGroupInfo], "rules_lint_machine")
        ) else []
        report = [f for f in machine if f.basename.endswith(".AspectRulesLintRepoChecks.report")]
        manifest[target.label.name] = report[0].short_path if report else None
        reports += report

    out = ctx.actions.declare_file(ctx.label.name + ".json")
    ctx.actions.write(out, json.encode(manifest))
    return [DefaultInfo(
        files = depset([out]),
        runfiles = ctx.runfiles(files = [out] + reports),
    )]

repo_checks_reports = rule(
    implementation = _repo_checks_reports_impl,
    doc = "Writes a JSON file that maps each target's name to its report, or null without one.",
    attrs = {
        "targets": attr.label_list(aspects = [_repo_checks]),
    },
)

lint_repo_checks_reports = rule(
    implementation = _repo_checks_reports_impl,
    doc = "Like repo_checks_reports, but with the aspect that `bazel lint` runs.",
    attrs = {
        "targets": attr.label_list(aspects = [repo_checks]),
    },
)
