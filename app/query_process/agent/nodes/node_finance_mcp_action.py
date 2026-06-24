"""
企业金融 MCP 数据处理节点。

节点采用“一个 LangGraph 节点、内部多个清晰步骤”的方式，在尽量少改动图结构的
前提下完成业务操作白名单映射、参数校验、二次确认、MCP 调用和结果格式化。
"""

import json
import sys
import uuid
from typing import Any, Dict

from app.clients.finance_mcp_client import call_finance_mcp_tool
from app.core.logger import logger
from app.utils.task_utils import add_done_task, add_running_task


# LLM 只能输出 operation；真正的 MCP 工具名称、必填字段和确认策略由服务端固定。
# 这样可以避免模型直接构造任意工具名称、任意字段或数据库 SQL。
FINANCE_OPERATION_REGISTRY = {
    "update_customer_risk_level": {
        "tool_name": "finance_update_customer",
        "required_parameter_fields": ["risk_level"],
        "requires_target_id": True,
        "requires_confirmation": True
    },
    "freeze_account": {
        "tool_name": "finance_freeze_account",
        "required_parameter_fields": ["reason"],
        "requires_target_id": True,
        "requires_confirmation": True
    },
    "update_product_status": {
        "tool_name": "finance_update_product_status",
        "required_parameter_fields": ["status"],
        "requires_target_id": True,
        "requires_confirmation": True
    },
    "create_issue_ticket": {
        "tool_name": "finance_create_issue_ticket",
        "required_parameter_fields": ["title", "description"],
        "requires_target_id": False,
        "requires_confirmation": False
    }
}


class FinanceMcpBusinessError(ValueError):
    """表示参数不完整、操作不支持等可以直接反馈给用户的业务异常。"""


def step_1_get_mcp_request(state: Dict[str, Any]) -> Dict[str, Any]:
    """
    从 LangGraph State 中获取 LLM 已提取的 MCP 业务请求。

    :return:
        {
            "operation": "update_customer_risk_level",
            "target_id": "10086",
            "parameters": {"risk_level": "C3"},
            "confirmed": false,
            "operation_id": ""
        }
    """
    mcp_request = state.get("mcp_request", {})
    if not isinstance(mcp_request, dict) or not mcp_request:
        raise FinanceMcpBusinessError("没有识别出需要执行的数据操作，请补充具体操作内容")
    return mcp_request


def step_2_match_operation(mcp_request: Dict[str, Any]) -> Dict[str, Any]:
    """
    将 LLM 输出的抽象业务 operation 映射为后端固定工具配置。

    :return:
        {
            "tool_name": "finance_update_customer",
            "required_parameter_fields": ["risk_level"],
            "requires_target_id": true,
            "requires_confirmation": true
        }
    """
    operation = mcp_request.get("operation", "")
    operation_config = FINANCE_OPERATION_REGISTRY.get(operation)
    if not operation_config:
        supported_operations = "、".join(FINANCE_OPERATION_REGISTRY.keys())
        raise FinanceMcpBusinessError(
            f"暂不支持该数据操作。当前支持：{supported_operations}"
        )
    return operation_config.copy()


def step_3_build_and_validate_arguments(
        mcp_request: Dict[str, Any],
        operation_config: Dict[str, Any]
) -> Dict[str, Any]:
    """
    按白名单业务规则校验参数，并转换为金融 MCP 所需的参数结构。

    :return 示例（修改客户风险等级）：
        {
            "customer_id": "10086",
            "changes": {"risk_level": "C3"},
            "reason": "企业内部智能助手发起的数据处理"
        }
    """
    operation = mcp_request.get("operation")
    target_id = str(mcp_request.get("target_id", "") or "").strip()
    parameters = mcp_request.get("parameters", {})
    if not isinstance(parameters, dict):
        raise FinanceMcpBusinessError("数据操作 parameters 必须是对象")

    if operation_config.get("requires_target_id") and not target_id:
        raise FinanceMcpBusinessError("缺少要处理的客户、账户或产品编号，请补充编号")

    missing_fields = [
        field_name
        for field_name in operation_config.get("required_parameter_fields", [])
        if parameters.get(field_name) in (None, "")
    ]
    if missing_fields:
        raise FinanceMcpBusinessError(
            f"缺少数据操作参数：{','.join(missing_fields)}，请补充后重试"
        )

    if operation == "update_customer_risk_level":
        return {
            "customer_id": target_id,
            "changes": {"risk_level": parameters["risk_level"]},
            "reason": parameters.get("reason", "企业内部智能助手发起的数据处理")
        }
    if operation == "freeze_account":
        return {
            "account_id": target_id,
            "reason": parameters["reason"]
        }
    if operation == "update_product_status":
        return {
            "product_id": target_id,
            "status": parameters["status"],
            "reason": parameters.get("reason", "企业内部智能助手发起的数据处理")
        }
    if operation == "create_issue_ticket":
        return {
            "title": parameters["title"],
            "description": parameters["description"],
            "priority": parameters.get("priority", "normal"),
            "related_target_id": target_id
        }

    # 正常情况下 step_2 已经阻止未知 operation，此处是防御性保护。
    raise FinanceMcpBusinessError(f"没有找到业务操作参数转换规则：{operation}")


def step_4_create_operation_id(mcp_request: Dict[str, Any]) -> str:
    """
    优先复用确认消息中的操作编号；首次请求则生成新编号。

    :return 示例："op_a1b2c3d4e5f6"
    """
    history_operation_id = str(mcp_request.get("operation_id", "") or "").strip()
    if history_operation_id:
        return history_operation_id
    return f"op_{uuid.uuid4().hex[:12]}"


def step_5_build_operation_preview(
        mcp_request: Dict[str, Any],
        tool_name: str,
        arguments: Dict[str, Any],
        operation_id: str
) -> Dict[str, Any]:
    """
    构造执行前预览。预览不调用写工具，不会修改企业数据。

    :return:
        {
            "operation_id": "op_xxx",
            "operation": "update_customer_risk_level",
            "tool_name": "finance_update_customer",
            "target_id": "10086",
            "arguments": {...}
        }
    """
    return {
        "operation_id": operation_id,
        "operation": mcp_request.get("operation"),
        "tool_name": tool_name,
        "target_id": mcp_request.get("target_id", ""),
        "arguments": arguments
    }


def step_6_check_confirmation(
        mcp_request: Dict[str, Any],
        operation_config: Dict[str, Any]
) -> bool:
    """
    判断本次操作能否立即执行。

    :return:
        true  -> 无需确认，或者用户已经明确确认，可以调用 MCP。
        false -> 高风险写操作尚未确认，只返回操作预览。
    """
    requires_confirmation = bool(operation_config.get("requires_confirmation", False))
    confirmed = bool(mcp_request.get("confirmed", False))
    return not requires_confirmation or confirmed


def step_7_call_finance_mcp(
        tool_name: str,
        arguments: Dict[str, Any],
        operation_id: str
):
    """
    为校验后的参数补充幂等键，并调用金融 MCP。

    :return: MCP CallToolResult 原始对象。

    返回值示例：
        CallToolResult(
            isError=False,
            content=[TextContent(text='{"success":true,"data":{...}}')]
        )
    """
    final_arguments = {
        **arguments,
        "idempotency_key": operation_id
    }
    return call_finance_mcp_tool(tool_name, final_arguments)


def step_8_parse_mcp_result(result: Any) -> Dict[str, Any]:
    """
    将 MCP CallToolResult 统一解析为节点内部字典。

    :return 成功示例：
        {
            "success": true,
            "data": {"customer_id": "10086", "risk_level": "C3"},
            "message": "客户风险等级修改成功"
        }

    :return 失败示例：
        {"success": false, "data": {}, "message": "MCP执行失败"}
    """
    if isinstance(result, dict):
        result_dict = result.copy()
        result_dict.setdefault("success", not bool(result_dict.get("isError", False)))
        result_dict.setdefault("data", {})
        result_dict.setdefault("message", "金融MCP处理完成")
        return result_dict

    is_error = bool(getattr(result, "isError", False))
    content_list = getattr(result, "content", []) or []
    text_values = []
    for content in content_list:
        if isinstance(content, dict):
            text_value = content.get("text")
        else:
            text_value = getattr(content, "text", None)
        if text_value:
            text_values.append(text_value)

    text = "\n".join(text_values)
    if text:
        try:
            parsed = json.loads(text)
            if isinstance(parsed, dict):
                parsed.setdefault("success", not is_error)
                parsed.setdefault("data", {})
                parsed.setdefault("message", "金融MCP处理完成")
                return parsed
        except json.JSONDecodeError:
            pass

    return {
        "success": not is_error,
        "data": {},
        "message": text or ("金融MCP执行失败" if is_error else "金融MCP处理完成")
    }


def step_9_build_confirmation_answer(preview: Dict[str, Any]) -> str:
    """
    将高风险操作预览转换为用户确认消息。

    :return 示例：
        "检测到数据修改操作...操作编号：op_xxx。确认无误后请回复：确认执行。"
    """
    arguments_text = json.dumps(preview.get("arguments", {}), ensure_ascii=False)
    return (
        "检测到需要修改企业内部数据的操作，本次尚未执行。\n"
        f"操作编号：{preview.get('operation_id')}\n"
        f"业务操作：{preview.get('operation')}\n"
        f"目标编号：{preview.get('target_id') or '无'}\n"
        f"操作参数：{arguments_text}\n"
        "确认上述内容无误后，请回复：确认执行。"
    )


def step_10_build_result_answer(operation_id: str, mcp_result: Dict[str, Any]) -> str:
    """
    将 MCP 结果转换为复用现有 node_answer_output 的最终文本。

    :return 成功示例：
        "企业数据处理成功。操作编号：op_xxx。处理结果：客户风险等级修改成功"
    """
    success = bool(mcp_result.get("success", False))
    status_text = "成功" if success else "失败"
    message = mcp_result.get("message", "没有返回处理说明")
    data = mcp_result.get("data", {})
    data_text = json.dumps(data, ensure_ascii=False) if data else "无"
    return (
        f"企业数据处理{status_text}。\n"
        f"操作编号：{operation_id}\n"
        f"处理说明：{message}\n"
        f"返回数据：{data_text}"
    )


def step_11_write_audit_log(
        state: Dict[str, Any],
        preview: Dict[str, Any],
        status: str,
        result: Dict[str, Any]
) -> Dict[str, Any]:
    """
    生成并写入学习项目中的结构化审计日志。

    正式企业系统应把相同结构写入独立审计库，并由 MCP 服务端再次记录操作者、
    权限和数据修改前后值；不能只依赖聊天记录。

    :return:
        {
            "operation_id": "op_xxx",
            "session_id": "session_xxx",
            "tool_name": "finance_update_customer",
            "status": "success"
        }
    """
    audit_record = {
        "operation_id": preview.get("operation_id"),
        "session_id": state.get("session_id"),
        "tool_name": preview.get("tool_name"),
        "target_id": preview.get("target_id"),
        "status": status,
        "result": result
    }
    logger.info(f"金融MCP操作审计：{audit_record}")
    return audit_record


def node_finance_mcp_action(state: Dict[str, Any]) -> Dict[str, Any]:
    """
    金融 MCP 数据处理主节点。

    执行顺序：
        1. 获取结构化业务请求。
        2. 将 operation 映射到白名单 MCP 工具。
        3. 校验并转换参数。
        4. 创建或恢复操作编号。
        5. 构造操作预览。
        6. 高风险操作未确认时只返回预览。
        7. 已确认或免确认操作调用 MCP。
        8. 解析结果、记录审计并生成 answer。

    :return: 补充了 mcp_tool_name、mcp_arguments、operation_id、mcp_result 和
             answer 的 QueryGraphState。answer 将交给现有 node_answer_output 输出。
    """
    print("---node_finance_mcp_action---开始处理")
    add_running_task(
        state["session_id"],
        sys._getframe().f_code.co_name,
        state.get("is_stream", False)
    )

    try:
        mcp_request = step_1_get_mcp_request(state)
        operation_config = step_2_match_operation(mcp_request)
        arguments = step_3_build_and_validate_arguments(mcp_request, operation_config)
        operation_id = step_4_create_operation_id(mcp_request)
        tool_name = operation_config["tool_name"]
        preview = step_5_build_operation_preview(
            mcp_request,
            tool_name,
            arguments,
            operation_id
        )

        state["mcp_tool_name"] = tool_name
        state["mcp_arguments"] = arguments
        state["operation_id"] = operation_id
        state["requires_confirmation"] = bool(
            operation_config.get("requires_confirmation", False)
        )
        state["confirmed"] = bool(mcp_request.get("confirmed", False))

        can_execute = step_6_check_confirmation(mcp_request, operation_config)
        if not can_execute:
            state["answer"] = step_9_build_confirmation_answer(preview)
            step_11_write_audit_log(state, preview, "waiting_confirmation", {})
            return state

        raw_result = step_7_call_finance_mcp(tool_name, arguments, operation_id)
        mcp_result = step_8_parse_mcp_result(raw_result)
        state["mcp_result"] = mcp_result
        state["answer"] = step_10_build_result_answer(operation_id, mcp_result)
        audit_status = "success" if mcp_result.get("success") else "failed"
        step_11_write_audit_log(state, preview, audit_status, mcp_result)
        return state

    except FinanceMcpBusinessError as exc:
        logger.warning(f"金融MCP业务参数不完整：{exc}")
        state["answer"] = f"暂时无法执行数据操作：{exc}。"
        return state
    except Exception as exc:
        logger.exception(f"金融MCP调用出现异常：{exc}")
        state["answer"] = (
            "企业内部数据处理服务暂时不可用，本次没有确认数据修改成功。"
            f"错误信息：{str(exc)}"
        )
        return state
    finally:
        add_done_task(
            state["session_id"],
            sys._getframe().f_code.co_name,
            state.get("is_stream", False)
        )
        print("---node_finance_mcp_action---处理结束")


if __name__ == "__main__":
    # 离线示例一：高风险修改尚未确认，只生成预览，不调用 MCP。
    mock_state = {
        "session_id": "finance_mcp_demo_001",
        "original_query": "把客户10086的风险等级改为C3",
        "rewritten_query": "将客户10086的风险等级修改为C3",
        "intent": "data_change",
        "mcp_request": {
            "operation": "update_customer_risk_level",
            "target_id": "10086",
            "parameters": {"risk_level": "C3"},
            "confirmed": False,
            "operation_id": ""
        },
        "is_stream": False
    }

    preview_state = node_finance_mcp_action(mock_state)
    print("\n高风险操作预览结果：")
    print(json.dumps(preview_state, ensure_ascii=False, indent=2))

    # 离线示例二：使用模拟 MCP 返回值验证解析和最终答案，不连接外部服务。
    mock_mcp_result = {
        "success": True,
        "message": "客户风险等级修改成功",
        "data": {
            "customer_id": "10086",
            "before": {"risk_level": "C2"},
            "after": {"risk_level": "C3"}
        }
    }
    parsed_result = step_8_parse_mcp_result(mock_mcp_result)
    print("\n模拟 MCP 结果解析：")
    print(json.dumps(parsed_result, ensure_ascii=False, indent=2))
    print(step_10_build_result_answer("op_demo_001", parsed_result))
