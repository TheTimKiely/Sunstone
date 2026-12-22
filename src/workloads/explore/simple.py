import logging

import pandas as pd
import plotly.express as px
import streamlit as st

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

COST_DATA_PATH = "cost_by_service.csv"
cost_by_service = pd.read_csv(COST_DATA_PATH)
logger.info("Loaded %d rows from %s into cost_by_service", len(cost_by_service), COST_DATA_PATH)

chart_area = st.container(border=True)  # reserve the panel's space above the radio button
chart_style = st.radio("Show as", ["Stacked bar", "Pie"], horizontal=True)

if chart_style == "Stacked bar":
    cost_chart = px.bar(
        cost_by_service, x="month", y="cost", color="service"
    )  # Plotly stacks bars by default
else:
    cost_chart = px.pie(cost_by_service, names="service", values="cost")

chart_area.plotly_chart(cost_chart)
