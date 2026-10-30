"""How both CPU fingerprints read the CPU: the repository rule's of the host
running Bazel (qemu_host_cpu.bzl) and the action's of a remote executor's
workers (qemu_cpu_fingerprint.bzl). Apart from the rules, so that a change to
the action rule does not re-fetch the repository.
"""

# Per-boot or per-node values that do not change what the guest sees.
QEMU_CPU_VOLATILE = [
    "apic-id",
    "core-id",
    "die-id",
    "memory",
    "module-id",
    "node-id",
    "socket-id",
    "thread-id",
]

QEMU_CPU_PROBE = "\n".join([
    '{"execute": "qmp_capabilities"}',
    '{"execute": "query-cpu-model-expansion", "arguments": {"type": "full", "model": {"name": "host"}}}',
    '{"execute": "quit"}',
]) + "\n"
