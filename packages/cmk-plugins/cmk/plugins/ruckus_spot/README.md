# Ruckus SPoT

Monitoring for the **Ruckus SPoT** wireless location service.

Data is collected by the `agent_ruckus_spot` special agent, which queries
the Ruckus SPoT web interface. The check plugin in this package reports
the access points per frequency band (2.4 GHz and 5 GHz) and alerts on
time drift and non-responding access points.
