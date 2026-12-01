from langgraph.graph import END, START, StateGraph

from workflow.extraction.nodes.extract.node import node_extract_data
from workflow.extraction.nodes.interpret.node import node_interpret
from workflow.extraction.nodes.lookup.node import node_lookup
from workflow.extraction.nodes.save.node import node_save
from workflow.extraction.nodes.smart_list_check.node import node_smart_list_check
from workflow.extraction.nodes.store_logo.node import node_store_logo
from workflow.extraction.state import GraphState


class Graph:
    def __init__(self):
        builder = StateGraph(GraphState)
        builder.add_node("extract", node_extract_data)
        builder.add_node("lookup", node_lookup)
        builder.add_node("interpret", node_interpret)
        builder.add_node("store_logo", node_store_logo)
        builder.add_node("save", node_save)
        builder.add_node("smart_list_check", node_smart_list_check)
        builder.add_edge(START, "extract")
        builder.add_edge("lookup", "interpret")
        builder.add_edge("interpret", "store_logo")
        builder.add_edge("store_logo", "save")
        builder.add_edge("save", "smart_list_check")
        builder.add_edge("smart_list_check", END)
        self.compiler = builder.compile()
