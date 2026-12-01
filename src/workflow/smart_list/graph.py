from langgraph.graph import END, START, StateGraph

from workflow.smart_list.nodes.compute_cycles.node import node_compute_cycles
from workflow.smart_list.nodes.estimate_prices.node import node_estimate_prices
from workflow.smart_list.nodes.group_names.node import node_group_names
from workflow.smart_list.nodes.load_history.node import node_load_history
from workflow.smart_list.nodes.save_list.node import node_save_list
from workflow.smart_list.state import GraphState


class Graph:
    """One user's daily list. The LLM only groups product names into items; the rest is deterministic."""

    def __init__(self):
        builder = StateGraph(GraphState)
        builder.add_node("load_history", node_load_history)
        builder.add_node("group_names", node_group_names)
        builder.add_node("compute_cycles", node_compute_cycles)
        builder.add_node("estimate_prices", node_estimate_prices)
        builder.add_node("save_list", node_save_list)
        builder.add_edge(START, "load_history")
        builder.add_edge("load_history", "group_names")
        builder.add_edge("group_names", "compute_cycles")
        builder.add_edge("compute_cycles", "estimate_prices")
        builder.add_edge("estimate_prices", "save_list")
        builder.add_edge("save_list", END)
        self.compiler = builder.compile()
