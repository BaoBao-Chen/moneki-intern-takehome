"""反馈落盘：一条反馈一个目录，状态由父目录表达。

这里刻意不引入数据库：
- ``unreviewed/`` = 未审，生产不可用；
- ``reviewed/`` = 已审，生产可用；
- 一条反馈的原始问题、原回答、trace、用户反馈都在同一个目录里。

写入采用「临时目录 + 原子改名」，避免进程中途退出留下半条记录。
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from .config import PROJECT_DIR

#: 默认落在工作区的 ``搬山/data/feedback``；测试或部署时可用 FEEDBACK_DIR 覆盖。
WORKSPACE_DIR = PROJECT_DIR.parent.parent
DEFAULT_FEEDBACK_DIR = WORKSPACE_DIR / "搬山" / "data" / "feedback"

MAX_FEEDBACK_CHARS = 4000


def feedback_dir() -> Path:
    raw = os.environ.get("FEEDBACK_DIR", "").strip()
    if raw:
        return Path(raw).expanduser().resolve()
    return DEFAULT_FEEDBACK_DIR.resolve()


class FeedbackStore:
    """文件系统反馈仓库。状态只由所在目录决定，不写第三状态。"""

    def __init__(self, root: Optional[Path] = None) -> None:
        self.root = Path(root).resolve() if root else feedback_dir()

    def create(
        self,
        *,
        trace_id: str = "",
        message: str = "",
        session_id: Optional[str] = None,
        client_request_id: Optional[str] = None,
        trace: Optional[dict] = None,
    ) -> dict:
        trace_id = (trace_id or "").strip()
        message = (message or "").strip()
        client_request_id = (client_request_id or "").strip() or None
        session_id = (session_id or "").strip() or None

        if not trace_id:
            raise ValueError("trace_id 不能为空：反馈必须能回到当时那条回答")
        if len(message) > MAX_FEEDBACK_CHARS:
            raise ValueError("反馈内容不能超过 %d 字" % MAX_FEEDBACK_CHARS)

        seed = "\n".join([trace_id, message, client_request_id or uuid.uuid4().hex])
        feedback_id = "fb-" + hashlib.sha256(seed.encode("utf-8")).hexdigest()[:16]

        # 同一个 client_request_id 重试时返回同一条，避免双击写出两份。
        for status in ("unreviewed", "reviewed"):
            existing = self.root / status / feedback_id
            if existing.exists():
                return self._summary(existing, created=False)

        base = self.root / "unreviewed"
        base.mkdir(parents=True, exist_ok=True)
        final = base / feedback_id
        temporary = base / (".tmp-" + feedback_id + "-" + uuid.uuid4().hex[:8])
        temporary.mkdir(parents=False, exist_ok=False)

        try:
            trace_payload = trace if isinstance(trace, dict) else None
            record = {
                "schema_version": 1,
                "feedback_id": feedback_id,
                "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                "trace_id": trace_id or None,
                "trace_available": trace_payload is not None,
                "session_id": session_id,
                "client_request_id": client_request_id,
                "feedback": message,
                "question": (trace_payload or {}).get("question"),
                "answer": _answer_from_trace(trace_payload),
                "answer_type": _answer_type_from_trace(trace_payload),
                "citations": _citations_from_trace(trace_payload),
                "data_evidence": _data_evidence_from_trace(trace_payload),
            }
            _write_json(temporary / "feedback.json", record)
            if trace_payload is not None:
                _write_json(temporary / "trace.json", trace_payload)
            else:
                _write_json(
                    temporary / "trace.json",
                    {"trace_id": trace_id or None, "available": False},
                )
            temporary.rename(final)
        except Exception:
            shutil.rmtree(temporary, ignore_errors=True)
            raise

        return self._summary(final, created=True)

    def _summary(self, directory: Path, *, created: bool) -> dict:
        record = _read_json(directory / "feedback.json")
        return {
            "feedback_id": record.get("feedback_id") or directory.name,
            "status": directory.parent.name,
            "created_at": record.get("created_at"),
            "trace_available": bool(record.get("trace_available")),
            "created": created,
        }


def _write_json(path: Path, payload: Any) -> None:
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def _read_json(path: Path) -> dict:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _response_detail(trace: Optional[dict]) -> dict:
    for step in reversed((trace or {}).get("steps", [])):
        if step.get("step") == "response":
            detail = step.get("detail")
            return detail if isinstance(detail, dict) else {}
    return {}


def _answer_from_trace(trace: Optional[dict]) -> Optional[str]:
    answer = _response_detail(trace).get("answer")
    return answer if isinstance(answer, str) else None


def _answer_type_from_trace(trace: Optional[dict]) -> Optional[str]:
    answer_type = _response_detail(trace).get("answer_type")
    return answer_type if isinstance(answer_type, str) else None


def _citations_from_trace(trace: Optional[dict]) -> list:
    citations = _response_detail(trace).get("citations")
    return citations if isinstance(citations, list) else []


def _data_evidence_from_trace(trace: Optional[dict]) -> list:
    evidence = _response_detail(trace).get("data_evidence")
    return evidence if isinstance(evidence, list) else []
