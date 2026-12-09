# Alertmanager

Monitoring for the **Prometheus Alertmanager**.

Data is collected by the `agent_alertmanager` special agent, which
queries the Alertmanager API for the alerting rules and their state.
The check plugin in this package turns each rule group into a service,
so that firing alerts show up in Checkmk.
