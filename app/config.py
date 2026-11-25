from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    database_url: str = "postgresql+psycopg2://ia_user:ia_password@localhost:5432/invoice_automation"

    # Matching tolerances (Phase 2: applied line-item level)
    price_tolerance_pct: float = 0.02  # 2%
    price_tolerance_abs: float = 5.00  # EUR, whichever is greater
    quantity_tolerance_pct: float = 0.05  # invoice qty vs GR qty, +/-5%
    rounding_tolerance_abs: float = 0.02  # EUR, qty*price vs stated line amount / tax arithmetic

    # Approval matrix (Phase 1: two tiers only; full matrix added in Phase 2)
    auto_approval_threshold: float = 5000.00  # below this: auto-post, no approval needed
    # above this: department-head approval required (Phase 1 stops here; CFO tier added later)

    default_posting_system: str = "SAP"  # SAP or DATEV

    # Vendor resolution
    fuzzy_name_match_threshold: float = 0.85  # difflib ratio; below this = no match at all

    # Fraud / red-flag thresholds
    new_vendor_days_threshold: int = 90  # onboarded within this many days = "new"
    new_vendor_high_value_threshold: float = 2000.00  # stricter threshold for new vendors
    amount_outlier_multiplier: float = 3.0  # invoice amount vs vendor's historical average
    outlier_min_history_count: int = 3  # need at least this many past invoices to judge an outlier

    # Tax validation
    valid_vat_rates: tuple[float, ...] = (0.00, 7.00, 19.00)

    # Data quality
    low_extraction_confidence_threshold: float = 0.80

    # LLM routing (Phase 3). Model strings are litellm identifiers - swapping
    # providers is purely a config change, no code change. Format examples:
    #   "anthropic/claude-haiku-4-5"   (needs ANTHROPIC_API_KEY)
    #   "anthropic/claude-sonnet-5"    (needs ANTHROPIC_API_KEY)
    #   "openai/gpt-4o-mini"           (needs OPENAI_API_KEY)
    #   "ollama/qwen2.5:7b"            (needs llm_api_base pointed at a local Ollama server)
    #   "together_ai/meta-llama/..."   (needs TOGETHERAI_API_KEY)
    # Defaults here point at a local Ollama model so the pipeline runs with zero
    # API keys out of the box; swap to a hosted model via .env for production or
    # for comparing quality across providers.
    llm_cheap_tier_model: str = "ollama/qwen2.5:7b"  # extraction structuring, GL coding - high volume
    llm_expensive_tier_model: str = "ollama/qwen2.5:7b"  # exception explanations - low volume, judgment-heavy
    llm_api_base: str | None = "http://localhost:11434"  # only used by local/self-hosted providers (Ollama, vLLM, ...)
    llm_temperature: float = 0.0  # deterministic structured output; explanations can override per-call
    llm_max_retries: int = 2  # retries on malformed JSON / schema validation failure, not on transport errors (litellm handles those)
    llm_timeout_seconds: float = 60.0

    # Langfuse observability (Phase 3). Left unset = tracing is a no-op, pipeline
    # still runs fine without a Langfuse account.
    langfuse_public_key: str | None = None
    langfuse_secret_key: str | None = None
    langfuse_host: str = "https://cloud.langfuse.com"

    # Concurrency (Phase 4b). Each worker thread holds its own DB session/connection
    # while it runs the pipeline, so the DB pool must be sized >= worker_pool_size
    # (with headroom) or workers will queue waiting for a connection instead of the
    # pipeline itself, which would understate real throughput under load testing.
    worker_pool_size: int = 10  # concurrent invoice-processing workers
    db_pool_size: int = 15  # baseline pooled connections
    db_max_overflow: int = 10  # extra connections allowed beyond pool_size under burst load
    db_pool_timeout_seconds: float = 30.0  # how long a worker waits for a free connection
    incoming_upload_dir: str = "data/incoming_uploads"  # where POST /invoices/submit writes uploads

    class Config:
        env_file = ".env"
        extra = "ignore"  # provider API keys (OPENAI_API_KEY, ANTHROPIC_API_KEY, ...) are read
        # directly from the environment by litellm/langfuse, not through this model


settings = Settings()
