"""The services layer: one plain Python function per business question.

The third of four layers (data access, metric core, services, adapters). Each service takes
plain inputs and a SunstoneData to read from, calls the metric core, and returns the response
envelope (sunstone.metric_core.results.SunstoneResult). A service never knows which adapter
called it: the MCP server, the dashboard and later a digest or data feed all call the same
functions.
"""
