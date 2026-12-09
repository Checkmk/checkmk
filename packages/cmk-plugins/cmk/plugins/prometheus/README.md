# Prometheus

Monitoring for **Prometheus** servers and the exporters they scrape.

Data is collected by the `agent_prometheus` special agent, which runs
PromQL queries against the Prometheus HTTP API (including node exporter
metrics, see `cmk.plugins.lib.node_exporter`). The check plugins in this
package turn the results into services for build information, CPU load, uptime and custom PromQL queries.
