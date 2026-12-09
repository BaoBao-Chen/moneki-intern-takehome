# 经营看板 + 问答服务
# 换数据或知识库：make rebuild DATA_DIR=/path/data KB_DIR=/path/kb

PORT ?= 8000
REVIEW_PORT ?= 8011
PY := uv run python

export DATA_DIR KB_DIR VAR_DIR FEEDBACK_DIR GROWTH_DIR LLM_BASE_URL LLM_API_KEY LLM_MODEL

.PHONY: setup sync rebuild run run-review test test-review clean doctor

sync:           ## 按 pyproject + uv.lock 对齐虚拟环境（含 dev 依赖）
	uv sync

setup: sync     ## 兼容旧用法，make setup 依然是"一键准备好"

rebuild:        ## 从 DATA_DIR 与 KB_DIR 重建清洗表和检索索引
	$(PY) -m kbqa.rebuild

run:            ## 启动服务，默认 8000 端口
	$(PY) -m uvicorn kbqa.server:app --host 127.0.0.1 --port $(PORT)

run-review:     ## 启动独立审核台，默认 8011 端口
	$(PY) scripts/review_console.py serve --port $(REVIEW_PORT)

test:           ## 跑测试
	$(PY) -m pytest tests -q

test-review:    ## 跑审核台测试
	$(PY) scripts/review_console.py test

doctor:         ## 知识库健康检查（只读，不改知识库）
	$(PY) -m kbqa.doctor

clean:          ## 删掉清洗表
	$(PY) -c "import shutil; shutil.rmtree('var', ignore_errors=True)"
