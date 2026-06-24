"""
企业金融 MCP 配置。

该配置与现有百炼 Web Search MCP 配置相互独立，避免查询类 MCP 和企业内部
写操作 MCP 共用地址或密钥。所有敏感信息只从环境变量读取，不在代码中硬编码。
"""

from dataclasses import dataclass
import os

from dotenv import load_dotenv

load_dotenv()


@dataclass
class FinanceMcpConfig:
    """
    金融 MCP Streamable HTTP 连接配置。

    字段示例：
        FinanceMcpConfig(
            mcp_base_url="https://mcp.example.com/finance",
            api_key="token-example",
            timeout=15,
            max_retry_attempts=2
        )
    """

    mcp_base_url: str
    api_key: str
    timeout: int = 15
    max_retry_attempts: int = 2


finance_mcp_config = FinanceMcpConfig(
    mcp_base_url=os.getenv("FINANCE_MCP_BASE_URL", ""),
    api_key=os.getenv("FINANCE_MCP_API_KEY", ""),
    timeout=int(os.getenv("FINANCE_MCP_TIMEOUT", "15")),
    max_retry_attempts=int(os.getenv("FINANCE_MCP_MAX_RETRY_ATTEMPTS", "2"))
)


if __name__ == "__main__":
    # 本地仅检查非敏感配置，不连接 MCP，也不打印完整密钥。
    print("金融 MCP 配置检查：")
    print({
        "mcp_base_url": finance_mcp_config.mcp_base_url or "<未配置>",
        "api_key_configured": bool(finance_mcp_config.api_key),
        "timeout": finance_mcp_config.timeout,
        "max_retry_attempts": finance_mcp_config.max_retry_attempts
    })
