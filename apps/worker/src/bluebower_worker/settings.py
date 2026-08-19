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
    """**一轮**的上限，失控保险。收藏即跑之后每次收藏都是新的一轮，所以它对
    总量不再有约束 —— 那由下面这条负责。"""

    user_daily_cap_usd: float = 0.0
    """**每个用户每天**的上限。0 = 不限。

    这是产品护栏而不是保险：实测单套房源约 $0.20，所以 $2/天 ≈ 10 套。
    默认不限是给单用户开发用的 —— 面向真实用户时必须设。
    """

    # §3.1.4：48h 约为单候选最长处理时间（含 Research 墙钟超时 180s）的 ~1000 倍余量。
    # 不要为了调试重放拉长它 —— 那个需求由 §5.1 的存量重评覆盖，数据在领域表里。
    checkpoint_ttl_hours: int = 48

    google_routes_api_key: str = ""
    """proximity 准则的旅行时间。**留空则该准则记 UNKNOWN，不报错。**

    ⚠️ 必须在这里声明并逐层显式传递，不能让采集层自己去读 `os.environ`：
    pydantic-settings 把 `.env` 读进 settings 对象，**不写回 os.environ**，
    于是 `.env` 里配了 key、采集层却读不到，日志显示「未配置」而整轮静默失效。
    实测就这么丢过一整轮的 commute 判定。学区 zip 走的是同一套显式注入。"""

    school_zones_zip: str = "data/school-zones/school_zones.zip"
    """学区边界 ZIP（CC BY 4.0）。**文件不存在时 within_zone 准则记 UNKNOWN，
    不报错** —— 11MB 的第三方数据不进版本库，缺它不该让整轮跑不起来。
    取得方式见 packages/collector/school_zones.py 的 download_dataset。"""

    incremental_batch_size: int = 32
    backfill_limit: int = 200

    otel_exporter_otlp_endpoint: str = ""
    """非空则注册第二 sink（本地 Phoenix / 生产 Langfuse）。"""
