from langgraph.graph import StateGraph, END

from app.query_process.agent.nodes.node_answer_output import node_answer_output
from app.query_process.agent.nodes.node_item_name_confirm import node_item_name_confirm
from app.query_process.agent.nodes.node_rerank import node_rerank
from app.query_process.agent.nodes.node_rrf import node_rrf
from app.query_process.agent.nodes.node_search_embedding import node_search_embedding
from app.query_process.agent.nodes.node_search_embedding_hyde import node_search_embedding_hyde
from app.query_process.agent.nodes.node_web_search_mcp import node_web_search_mcp
from app.query_process.agent.nodes.node_finance_mcp_action import node_finance_mcp_action
from app.query_process.agent.state import QueryGraphState

builder = StateGraph(QueryGraphState)

# 节点添加完毕！！
builder.add_node("node_item_name_confirm",node_item_name_confirm)
builder.add_node("node_search_embedding",node_search_embedding)
builder.add_node("node_search_embedding_hyde",node_search_embedding_hyde)
builder.add_node("node_web_search_mcp",node_web_search_mcp)
builder.add_node("node_finance_mcp_action",node_finance_mcp_action)
builder.add_node("node_rrf",node_rrf)
builder.add_node("node_rerank",node_rerank)
builder.add_node("node_answer_output",node_answer_output)

# 添加边
builder.set_entry_point("node_item_name_confirm")

# node_item_name_confirm 可能出现，没有明确的主体 item_name 我们会提前结束返回用户提示，让他明确内容！！
# node_item_name_confirm -> (answer: str  # 最终生成的答案) -》答案生成 给前端反馈  || 多路召回
# 条件边！！！ conditional_edges

def route_after_node_item_name_confirm(state: QueryGraphState):
    if state.get('answer'):
        return "node_answer_output"
    # 只有明确的数据修改意图才进入金融 MCP 分支。
    # 未识别、低置信度或普通查询均保持原有三路 RAG 流程不变。
    if state.get("intent") == "data_change":
        return "node_finance_mcp_action"
    return "node_search_embedding","node_search_embedding_hyde","node_web_search_mcp"

builder.add_conditional_edges("node_item_name_confirm"
                              , route_after_node_item_name_confirm,
                              {
                                  "node_answer_output":"node_answer_output",
                                  "node_finance_mcp_action":"node_finance_mcp_action",
                                  "node_search_embedding":"node_search_embedding",
                                  "node_search_embedding_hyde":"node_search_embedding_hyde",
                                  "node_web_search_mcp":"node_web_search_mcp"
                              })

builder.add_edge("node_search_embedding","node_rrf")
builder.add_edge("node_search_embedding_hyde","node_rrf")
builder.add_edge("node_web_search_mcp","node_rrf")
builder.add_edge("node_finance_mcp_action","node_answer_output")
builder.add_edge("node_rrf","node_rerank")
builder.add_edge("node_rerank","node_answer_output")
builder.add_edge("node_answer_output",END)

query_app = builder.compile()


if __name__ == "__main__":
    # 仅验证条件边返回值，不调用 LLM、数据库、向量库或 MCP。
    mock_query_state = {"intent": "query", "answer": ""}
    mock_change_state = {"intent": "data_change", "answer": ""}
    mock_answer_state = {"intent": "query", "answer": "请补充明确的主体名称"}

    print("查询意图路由：", route_after_node_item_name_confirm(mock_query_state))
    print("数据修改路由：", route_after_node_item_name_confirm(mock_change_state))
    print("已有答案路由：", route_after_node_item_name_confirm(mock_answer_state))
