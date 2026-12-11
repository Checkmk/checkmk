# Innovaphone

Monitoring for **innovaphone** PBX and VoIP gateways (e.g. IP6010, IP3010,
IP1060).

Most data is collected by the `agent_innovaphone` special agent, which queries
the device's web interface over HTTP(S) for CPU usage, memory usage,
temperature, the PRI channels in use and the port licenses. The PRI ports'
layer 1 and layer 2 states are monitored via SNMP.
