"""
企业金融 MCP 客户端。

本模块只负责 MCP 的连接、工具发现、白名单工具校验、调用和资源释放，
不负责识别用户意图，也不负责决定某个业务操作应该使用哪个工具。
"""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, Iterable, Set

from app.conf.finance_mcp_config import finance_mcp_config
from app.core.logger import logger


def step_1_validate_mcp_config():
    """
    检查金融 MCP 连接所需的环境变量。

    :return: 验证通过后的配置对象。
    :raise ValueError: MCP 地址或访问密钥未配置。

    返回值示例：
        FinanceMcpConfig(
            mcp_base_url="https://mcp.example.com/finance",
            api_key="***",
            timeout=15,
            max_retry_attempts=2
        )
    """
    if not finance_mcp_config.mcp_base_url:
        raise ValueError("金融MCP地址未配置，请设置 FINANCE_MCP_BASE_URL")
    if not finance_mcp_config.api_key:
        raise ValueError("金融MCP密钥未配置，请设置 FINANCE_MCP_API_KEY")
    return finance_mcp_config


def step_2_extract_tool_names(tools: Iterable[Any]) -> Set[str]:
    """
    从 MCP list_tools 返回值中提取工具名称，兼容对象和字典两种结构。

    :param tools: MCP 返回的工具列表。
    :return: 工具名称集合。

    返回值示例：
        {"finance_update_customer", "finance_freeze_account"}
    """
    tool_names = set()
    for tool in tools or []:
        if isinstance(tool, dict):
            tool_name = tool.get("name")
        else:
            tool_name = getattr(tool, "name", None)
        if tool_name:
            tool_names.add(tool_name)
    return tool_names


async def step_3_call_mcp_tool(tool_name: str, arguments: Dict[str, Any]):
    """
    连接企业金融 MCP，确认工具确实存在后执行一次调用。

    `agents.mcp` 采用延迟导入，使项目在未安装可选 MCP 依赖时仍能运行
    配置示例、参数映射示例和 Python 编译检查。

    :param tool_name: 服务端白名单映射得到的 MCP 工具名称。
    :param arguments: 已经过业务节点校验的工具参数。
    :return: MCP CallToolResult 原始对象。

    返回值示例：
        CallToolResult(
            isError=False,
            content=[TextContent(text='{"success":true,"data":{...}}')]
        )
    """
    config = step_1_validate_mcp_config()

    try:
        from agents.mcp import MCPServerStreamableHttp
    except ImportError as exc:
        raise RuntimeError(
            "缺少 openai-agents MCP 依赖，请安装项目完整依赖后再连接金融MCP"
        ) from exc

    finance_mcp = MCPServerStreamableHttp(
        name="enterprise_finance_mcp",
        params={
            "url": config.mcp_base_url,
            "headers": {"Authorization": f"Bearer {config.api_key}"},
            "timeout": config.timeout
        },
        max_retry_attempts=config.max_retry_attempts
    )

    try:
        await finance_mcp.connect()
        tools = await finance_mcp.list_tools()
        available_tool_names = step_2_extract_tool_names(tools)
        if tool_name not in available_tool_names:
            raise ValueError(f"金融MCP未提供工具：{tool_name}")

        logger.info(f"准备调用金融MCP工具：{tool_name}，参数字段：{list(arguments.keys())}")
        return await finance_mcp.call_tool(
            tool_name=tool_name,
            arguments=arguments
        )
    finally:
        await finance_mcp.cleanup()


def call_finance_mcp_tool(tool_name: str, arguments: Dict[str, Any]):
    """
    为当前同步 LangGraph 节点提供 MCP 调用入口。

    :param tool_name: 金融 MCP 工具名称。
    :param arguments: MCP 工具参数。
    :return: MCP CallToolResult 原始对象。

    调用示例：
        call_finance_mcp_tool(
            "finance_update_customer",
            {
                "customer_id": "10086",
                "changes": {"risk_level": "C3"},
                "idempotency_key": "op_xxx"
            }
        )
    """
    async def _call():
        return await step_3_call_mcp_tool(tool_name, arguments)

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        # 普通同步脚本或 FastAPI 后台线程中没有运行中的事件循环。
        return asyncio.run(_call())

    # query_server 的非流式接口本身是 async 函数，但内部同步调用 LangGraph。
    # 此时不能在当前线程再次执行 asyncio.run，因此使用独立线程运行 MCP 协程。
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="finance-mcp") as executor:
        return executor.submit(lambda: asyncio.run(_call())).result()


if __name__ == "__main__":
    # 只演示最终请求结构，不调用外部 MCP。
    mock_tool_name = "finance_update_customer"
    mock_arguments = {
        "customer_id": "10086",
        "changes": {"risk_level": "C3"},
        "reason": "内部系统问题处理",
        "idempotency_key": "op_demo_001"
    }
    print("金融 MCP 请求示例：")
    print({"tool_name": mock_tool_name, "arguments": mock_arguments})
