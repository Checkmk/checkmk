# AppDynamics

Monitoring for **AppDynamics** application performance management.

Data is collected by the `agent_appdynamics` special agent, which queries
the AppDynamics controller REST API for the metrics of the configured
applications. The check plugins in this package monitor JVM memory, web
container sessions and thread pools, and request rates.
