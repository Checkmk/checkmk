"""The CPU fingerprint of the host an action runs on: a remote executor's workers.

@qemu_host_cpu (qemu_host_cpu.bzl) fingerprints the host running Bazel. Under
remote execution the saved VM state and the tests run on the executor's
workers instead, which Bazel cannot probe: this rule's action probes the CPU
it runs on, and --config=qemu-remote sends it to the workers. Its output is an
input of the state action and the tests, so their cache keys take the
workers' CPU from its digest, without the client ever reading it. Taken once
per output base: `bazel clean` takes it anew. Both rules read the CPU with the
same QMP probe and leave out the same properties (qemu_cpu_probe.bzl).
"""

load(":xcomp/qemu_cpu_probe.bzl", "QEMU_CPU_PROBE", "QEMU_CPU_VOLATILE")

def _qemu_cpu_fingerprint_impl(ctx):
    out = ctx.actions.declare_file(ctx.label.name + ".json")
    args = ctx.actions.args()
    args.add("--qemu", ctx.file._qemu)
    args.add("--probe", QEMU_CPU_PROBE)
    args.add_all(QEMU_CPU_VOLATILE, before_each = "--volatile")
    args.add("--refresh", ctx.attr.refresh)
    args.add("--out", out)
    ctx.actions.run(
        executable = ctx.attr._tool[DefaultInfo].files_to_run,
        arguments = [args],
        inputs = [ctx.file._qemu],
        outputs = [out],
        mnemonic = "QemuCpuFingerprint",
        progress_message = "Taking the CPU fingerprint %{label}",
        # Probes the CPU it runs on, which no input describes: never from the
        # remote cache, where another client's may be out of date. Bazel's
        # local action cache still keeps it, until `bazel clean`.
        execution_requirements = {"no-cache": "1"},
    )
    return [DefaultInfo(files = depset([out]))]

qemu_cpu_fingerprint = rule(
    doc = """The CPU fingerprint, in the format qemu_windows/host_cpu.py checks, of
the host its action runs on. Give the target the exec_properties of the
workers to fingerprint.""",
    implementation = _qemu_cpu_fingerprint_impl,
    attrs = {
        "refresh": attr.string(
            mandatory = True,
            doc = """The command that takes it anew, named when it is out of date. Part of
the fingerprint, so of the saved state's cache key: rewording it rebuilds the state.""",
        ),
        "_qemu": attr.label(
            default = Label("@qemu_linux_x86_64//:bin/qemu-system-x86_64"),
            allow_single_file = True,
        ),
        "_tool": attr.label(
            default = Label("//bazel/tools/windows_vm:take-cpu-fingerprint"),
            executable = True,
            cfg = "exec",
        ),
    },
)
