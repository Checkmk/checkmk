"""Test tier for payloads that run inside the real-Windows QEMU guest."""

load("@aspect_rules_py//py:defs.bzl", "py_library", "py_test")
load(
    "//agents/wnx/test-vm:image.bzl",
    "TEST_VM_DATA",
    "TEST_VM_EXEC_PROPERTIES",
    "WINDOWS_TEST_VM",
    "test_vm_env",
)

# Copies a payload's stage into the guest and runs it there.
_TIER = "//bazel/tools/windows_vm:tier"

def _qemu_test_impl(name, visibility, src, args, data, deps, env_inherit, external, imports, stage, timeout):
    # The runner on its own, compatible and not manual, so that `bazel lint`
    # and the repository's py-file checks see it.
    #
    # testonly, because the file is test code. Without it the library is a
    # production target, which puts the runner into the measured source set of
    # tests/qa_metrics/test_coverage, where no test ever executes it.
    py_library(
        name = name + "_runner",
        testonly = True,
        srcs = [src],
        imports = imports,
        visibility = ["//visibility:private"],
        deps = deps or [Label(_TIER)],
    )

    py_test(
        name = name,
        size = "large",
        timeout = timeout,
        srcs = [src],
        main = src.name,
        args = args,
        data = data + ([stage] if stage else []) + [Label(label) for label in TEST_VM_DATA],
        # What qemu_windows/tier.py needs to resume the test VM, and the
        # archive it copies into the guest.
        env = test_vm_env() | ({"QEMU_STAGE": "$(rlocationpath %s)" % stage} if stage else {}),
        env_inherit = env_inherit,
        exec_properties = TEST_VM_EXEC_PROPERTIES,
        imports = imports,
        tags = [
            # Needs /dev/kvm and a VM state created for the CPU it runs on
            # (here, or on the remote executor: bazel/rc/qemu-remote.rc).
            "manual",
            # One VM per test: its vCPUs and RAM, which set how many VMs run
            # at once, and a qemu_vm to cap them by hand
            # (--local_resources=qemu_vm=N, bazel/rc/qemu.rc).
            "resources:qemu_vm:1",
            "resources:cpu:%d" % WINDOWS_TEST_VM.cpus,
            "resources:memory:%d" % WINDOWS_TEST_VM.claim_mb,
        ] + (["external"] if external else []),
        # Incompatible without --config=test-vm (or qemu): whole-repo
        # sweeps skip the test instead of fetching its image.
        target_compatible_with = select({
            Label("//agents/wnx/test-vm:disabled"): [Label("@platforms//:incompatible")],
            "//conditions:default": [],
        }),
        visibility = visibility,
        deps = [":" + name + "_runner"],
    )

qemu_test = macro(
    doc = """Runs a Python runner that runs a payload with qemu_windows.tier, from
the stage Bazel built of it, in its own real-Windows QEMU VM, resumed from the
Server Core test image's saved state; see qemu_windows/tier.py for the guest
contract.""",
    implementation = _qemu_test_impl,
    attrs = {
        "args": attr.string_list(
            doc = """Runner arguments; use $(rootpath ...) and list the referenced
targets in data.""",
            configurable = False,
        ),
        "data": attr.label_list(
            doc = "Runfiles of the runner on the host; what the guest needs goes in stage.",
            configurable = False,
        ),
        "deps": attr.label_list(
            doc = "Python libraries the runner imports; without them, qemu_windows's tier.",
            configurable = False,
        ),
        "env_inherit": attr.string_list(
            doc = "Host variables the runner reads.",
            configurable = False,
        ),
        "external": attr.bool(
            doc = """Depends on what Bazel does not track, such as a database or a
file read by its path (qemu_windows.tier.read_file_named_in): tagged external, so
that its result is never cached.""",
            configurable = False,
        ),
        "imports": attr.string_list(
            doc = "Import roots of the runner, relative to its package, as in py_library.",
            configurable = False,
        ),
        "src": attr.label(
            doc = "The runner, a Python script.",
            mandatory = True,
            allow_single_file = [".py"],
            configurable = False,
        ),
        "stage": attr.label(
            doc = """The archive of what the payload needs in the guest (a pkg_tar()),
extracted into its directory there.""",
            allow_single_file = True,
            configurable = False,
        ),
        "timeout": attr.string(
            doc = """The test's Bazel timeout (--test_timeout overrides it). The payload
gets what the VM's start and the runner's own work leave of it, less
qemu_windows.tier.TEARDOWN.""",
            default = "long",
            values = ["moderate", "long", "eternal"],
            configurable = False,
        ),
    },
)
