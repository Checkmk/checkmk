# ActiveMQ

Monitoring for **Apache ActiveMQ** message brokers.

Data is collected by the `agent_activemq` special agent, which queries the
broker's web console for the queues and their statistics. The check plugin
in this package monitors the number of messages and consumers per queue.
