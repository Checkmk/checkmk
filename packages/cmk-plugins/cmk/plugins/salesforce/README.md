# Salesforce

Monitoring for **Salesforce** cloud instances.

Data is collected by the `agent_salesforce` special agent, which queries the
Salesforce status API. The check plugin in this package turns the data into
one service per instance, reporting its status, environment and release.
