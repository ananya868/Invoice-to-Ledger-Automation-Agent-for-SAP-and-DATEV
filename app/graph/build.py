from langgraph.graph import END, StateGraph
from sqlalchemy.orm import Session

from app.graph.nodes import (
    make_approval_node,
    make_explain_node,
    make_extract_node,
    make_gl_code_node,
    make_post_node,
    make_resolve_vendor_node,
    make_validate_node,
)
from app.graph.state import PipelineState


def _route_after_vendor(state: PipelineState) -> str:
    return "validate" if state.get("vendor_id") else END


def _route_after_validate(state: PipelineState) -> str:
    match_status = state.get("match_status")
    if match_status == "matched":
        return "gl_code"
    if match_status == "exception":
        return "explain"
    return END  # hold: self-explanatory (missing GR), no LLM explanation needed


def _route_after_approval(state: PipelineState) -> str:
    return "post" if state.get("approval_status") == "auto_approved" else END


def build_graph(db: Session):
    graph = StateGraph(PipelineState)

    graph.add_node("extract", make_extract_node(db))
    graph.add_node("resolve_vendor", make_resolve_vendor_node(db))
    graph.add_node("validate", make_validate_node(db))
    graph.add_node("explain", make_explain_node(db))
    graph.add_node("gl_code", make_gl_code_node(db))
    graph.add_node("approval", make_approval_node(db))
    graph.add_node("post", make_post_node(db))

    graph.set_entry_point("extract")
    graph.add_edge("extract", "resolve_vendor")
    graph.add_conditional_edges("resolve_vendor", _route_after_vendor, {"validate": "validate", END: END})
    graph.add_conditional_edges(
        "validate", _route_after_validate, {"gl_code": "gl_code", "explain": "explain", END: END}
    )
    graph.add_edge("explain", END)
    graph.add_edge("gl_code", "approval")
    graph.add_conditional_edges("approval", _route_after_approval, {"post": "post", END: END})
    graph.add_edge("post", END)

    return graph.compile()
