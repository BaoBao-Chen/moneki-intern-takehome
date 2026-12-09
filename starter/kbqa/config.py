"""配置：路径、今天、大模型三件套，全部从环境变量读。"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import date
from pathlib import Path

#: 契约规定：系统的“今天”固定为 2026-09-01。
#: 允许用环境变量覆盖，只为测试留一个口子，默认值就是契约值。
DEFAULT_TODAY = "2026-09-01"

PACKAGE_DIR = Path(__file__).resolve().parent
PROJECT_DIR = PACKAGE_DIR.parent


def _default_workspace() -> Path:
    """data/ 与 knowledge_base/ 在本项目的上一层。"""
    return PROJECT_DIR.parent


def _path_from_env(name: str, fallback: Path) -> Path:
    raw = os.environ.get(name)
    return Path(raw).expanduser().resolve() if raw else fallback.resolve()


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    kb_dir: Path
    var_dir: Path
    today: date
    llm_base_url: str
    llm_api_key: str
    llm_model: str
    llm_timeout: float
    chat_budget: float
    answer_mode: str = ""
    """mock / live / layered。空串表示按有没有 Key 自动选：有 Key 走 layered。"""
    answer_deadline: float = 8.0
    """解释层/模型层的硬时限（秒）：超时先返回事实卡并标注 degraded，不为等模型拖到 10s 以上。"""
    review_llm_base_url: str = ""
    review_llm_api_key: str = ""
    review_llm_model: str = ""
    review_llm_timeout: float = 120.0

    @property
    def source_db(self) -> Path:
        return self.data_dir / "pos.db"

    @property
    def clean_db(self) -> Path:
        return self.var_dir / "clean.db"

    @property
    def index_path(self) -> Path:
        # 索引缓存是运行期产物，跟 var/ 走，不落在源码树里；
        # 缓存键含知识库内容（契约 §5），换 DATA_DIR/KB_DIR 重建不会读到旧索引。
        return self.var_dir / "index.json"

    @property
    def live(self) -> bool:
        """契约 §7.2：没有 Key 就进入 mock 降级模式，服务照常启动。"""
        return bool(self.llm_api_key and self.llm_base_url and self.llm_model)

    @property
    def llm_mode(self) -> str:
        return "live" if self.live else "mock"

    @property
    def engine_mode(self) -> str:
        """实际走哪条引擎：mock / live / layered。

        `ANSWER_MODE` 显式指定优先；没指定时有 Key 走 layered（快路径 + 解释层），
        没 Key 回落 mock——契约要求的“无 Key 也能启动”不受影响。
        """
        mode = (self.answer_mode or "").strip().lower()
        if mode in ("mock", "live", "layered"):
            return mode
        return "layered" if self.live else "mock"

    @property
    def review_live(self) -> bool:
        """审核台的独立模型配置：优先 REVIEW_LLM_*，否则沿用主服务的 LLM_*。"""
        return bool(self.review_base_url and self.review_api_key and self.review_model)

    @property
    def review_base_url(self) -> str:
        return (self.review_llm_base_url or self.llm_base_url).rstrip("/")

    @property
    def review_api_key(self) -> str:
        return self.review_llm_api_key or self.llm_api_key

    @property
    def review_model(self) -> str:
        return self.review_llm_model or self.llm_model


def load_settings() -> Settings:
    workspace = _default_workspace()
    return Settings(
        data_dir=_path_from_env("DATA_DIR", workspace / "data"),
        kb_dir=_path_from_env("KB_DIR", workspace / "knowledge_base"),
        var_dir=_path_from_env("VAR_DIR", PROJECT_DIR / "var"),
        today=date.fromisoformat(os.environ.get("TODAY", DEFAULT_TODAY)),
        # 地址原样使用：不补 /v1，不截路径（契约 §7.2）。
        llm_base_url=os.environ.get("LLM_BASE_URL", "").strip().rstrip("/"),
        llm_api_key=os.environ.get("LLM_API_KEY", "").strip(),
        llm_model=os.environ.get("LLM_MODEL", "").strip(),
        # 契约 §7.3：单次模型调用超时不小于 120 秒。
        llm_timeout=float(os.environ.get("LLM_TIMEOUT", "120")),
        # 契约 §7.3：/api/chat 整体在 180 秒内返回，这里留出余量。
        chat_budget=float(os.environ.get("CHAT_BUDGET", "150")),
        answer_mode=os.environ.get("ANSWER_MODE", "").strip(),
        # 解释层硬时限：官方裁判单题 10 秒，这里留出取数与渲染的余量。
        answer_deadline=float(os.environ.get("ANSWER_DEADLINE", "8")),
        review_llm_base_url=os.environ.get("REVIEW_LLM_BASE_URL", "").strip().rstrip("/"),
        review_llm_api_key=os.environ.get("REVIEW_LLM_API_KEY", "").strip(),
        review_llm_model=os.environ.get("REVIEW_LLM_MODEL", "").strip(),
        review_llm_timeout=float(os.environ.get("REVIEW_LLM_TIMEOUT", "120")),
    )
