"""Distribution-only UI: open the five-agent workspace directly."""
import streamlit as st
from beavers_choice.ui.client import ApiClient, ApiClientError, backend_url
from beavers_choice.ui.fulfillment import render_fulfillment

def main():
    st.set_page_config(page_title="Beaver's Choice - Five Agents", layout='wide')
    st.title("Beaver's Choice - Five-Agent Fulfillment")
    try:
        origin = backend_url()
        info = ApiClient(origin).fulfillment_info()
    except ApiClientError as error:
        st.error(str(error)); st.stop()
    render_fulfillment(origin, info)
