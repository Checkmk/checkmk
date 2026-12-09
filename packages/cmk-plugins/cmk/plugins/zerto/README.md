# Zerto

Monitoring for **Zerto** disaster recovery.

Data is collected by the `agent_zerto` special agent, which queries the
Zerto Virtual Manager REST API. The check plugins in this package monitor
the agent status and the recovery point objective of virtual protection
groups.
