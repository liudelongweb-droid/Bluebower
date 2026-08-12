"""集中配置。生产从 Key Vault 经 CSI driver 注入环境变量。"""

from pydantic_settings import BaseSettings, SettingsConfigDict


class WorkerSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    anthropic_api_key: str = ""
    database_url: str = "postgresql+asyncpg://bluebower:dev@localhost:5432/bluebower"
    redis_url: str = "redis://localhost:6379"

    service_bus_connection_string: str = ""
    service_bus_queue_name: str = "bluebower-incremental"

    # §3.6：预算熔断必须是代码，不是 agent
    run_budget_cap_usd: float = 5.00

    # §3.1.4：48h 约为单候选最长处理时间（含 Research 墙钟超时 180s）的 ~1000 倍余量。
    # 不要为了调试重放拉长它 —— 那个需求由 §5.1 的存量重评覆盖，数据在领域表里。
    checkpoint_ttl_hours: int = 48

    incremental_batch_size: int = 32
    backfill_limit: int = 200

    otel_exporter_otlp_endpoint: str = ""
    """非空则注册第二 sink（本地 Phoenix / 生产 Langfuse）。"""
