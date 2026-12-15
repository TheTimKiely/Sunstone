"""The metric core: Sunstone's metric catalog, formulas and result models.

The second of four layers (data access, metric core, services, adapters). Everything here is
plain Python, pandas and Pydantic: it never imports Streamlit, FastMCP or a web framework, so
the dashboard and the MCP server share one implementation of every calculation.
"""
