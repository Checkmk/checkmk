"""Pushes an image and gives it the next version tag: one above the highest version in the registry.

See README.md.
"""

load("@bazel_skylib//lib:shell.bzl", "shell")

_CRANE = "@rules_oci//oci:crane_toolchain_type"

def _oci_counter_release_impl(ctx):
    crane = ctx.toolchains[_CRANE].crane_info.binary

    # `bazel run` starts the launcher in the runfiles tree, so these paths resolve.
    # The "./" keeps bash from a search in PATH for a program path without a slash.
    command = [
        "./" + ctx.file._release.short_path,
        "./" + crane.short_path,
        ctx.file.digest.short_path,
        "./" + ctx.executable.push.short_path,
        "--repository",
        ctx.attr.repository,
    ]
    launcher = ctx.actions.declare_file(ctx.label.name + ".bash")
    ctx.actions.write(
        output = launcher,
        is_executable = True,
        content = "#!/usr/bin/env bash\nexec {} \"$@\"\n".format(
            " ".join([shell.quote(part) for part in command]),
        ),
    )

    runfiles = ctx.runfiles(
        files = [crane, ctx.file.digest, ctx.file._release, ctx.executable.push],
    ).merge(ctx.attr.push[DefaultInfo].default_runfiles)

    return [DefaultInfo(executable = launcher, runfiles = runfiles)]

oci_counter_release = rule(
    implementation = _oci_counter_release_impl,
    executable = True,
    doc = "Pushes an image with `push` and gives it the next version tag: the highest version in `repository` with its last number plus 1.",
    attrs = {
        "digest": attr.label(
            allow_single_file = True,
            mandatory = True,
            doc = "The file with the digest of the image: the target `<image>.digest` of `oci_image`.",
        ),
        "push": attr.label(
            cfg = "target",
            executable = True,
            mandatory = True,
            doc = "The `oci_push` target of the image.",
        ),
        "repository": attr.string(
            mandatory = True,
            doc = "The registry path of the image. The run gives it to `push`, so it replaces the repository of `push`.",
        ),
        "_release": attr.label(
            allow_single_file = True,
            default = "//bazel/rules/oci_counter_release:release.sh",
        ),
    },
    toolchains = [_CRANE],
)
