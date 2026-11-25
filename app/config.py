"""配置：优先读环境变量，其次读项目根目录的 .env 文件。"""
import json
import os
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]


def _load_dotenv():
    f = BASE / ".env"
    if not f.exists():
        return
    for line in f.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_dotenv()

DATA_DIR = Path(os.getenv("KB_DATA_DIR", BASE / "data"))
DATA_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = DATA_DIR / "kb.sqlite3"
UPLOAD_DIR = DATA_DIR / "uploads"
UPLOAD_DIR.mkdir(exist_ok=True)
CORPUS_DIR = BASE / "语料"

# 大模型（OpenAI 兼容接口，默认 DeepSeek）。未配置 LLM_API_KEY 时使用离线兜底：直接摘录检索到的原文作答。
LLM_BASE_URL = os.getenv("LLM_BASE_URL", "https://api.deepseek.com")
LLM_API_KEY = os.getenv("LLM_API_KEY", "")
LLM_MODEL = os.getenv("LLM_MODEL", "deepseek-flash")
# DeepSeek 的 deepseek-flash 默认开启思考模式：思考过程也占 max_tokens，短输出（改写、路由、JSON）可能被截空，首字也更慢。
# 没有显式配置时，对 DeepSeek 默认关闭思考；需要时在 .env 里写 LLM_EXTRA_BODY={"thinking": {"type": "enabled"}}
_default_extra = '{"thinking": {"type": "disabled"}}' if "deepseek" in LLM_BASE_URL else "{}"
LLM_EXTRA_BODY = json.loads(os.getenv("LLM_EXTRA_BODY", "") or _default_extra)
LLM_TIMEOUT = float(os.getenv("LLM_TIMEOUT", "60"))

# 向量模型：fastembed（本地 ONNX，默认）| api（OpenAI 兼容 /embeddings）| hash（无依赖兜底，字符二元组哈希向量）
EMBED_PROVIDER = os.getenv("EMBED_PROVIDER", "fastembed")
EMBED_MODEL = os.getenv("EMBED_MODEL", "BAAI/bge-small-zh-v1.5")
EMBED_BASE_URL = os.getenv("EMBED_BASE_URL", "")
EMBED_API_KEY = os.getenv("EMBED_API_KEY", "")

# 重排：none | fastembed（本地交叉编码器）| api（兼容 /rerank 协议的服务）
RERANK_PROVIDER = os.getenv("RERANK_PROVIDER", "none")
RERANK_MODEL = os.getenv("RERANK_MODEL", "BAAI/bge-reranker-base")
RERANK_BASE_URL = os.getenv("RERANK_BASE_URL", "")
RERANK_API_KEY = os.getenv("RERANK_API_KEY", "")

# 检索与问答参数
RECALL_K = int(os.getenv("RECALL_K", "20"))      # 每一路召回条数
CANDIDATE_K = int(os.getenv("CANDIDATE_K", "8"))  # 融合（和重排）后保留的候选
CONTEXT_K = int(os.getenv("CONTEXT_K", "5"))      # 放进提示词的切片数
# 相关度阈值：候选与问题的向量相似度低于该值视为不相关。不同向量模型的分布不同，换模型后用 eval/calibrate 重新标定。
RELEVANCE_THRESHOLD = float(os.getenv("RELEVANCE_THRESHOLD", "0.45" if EMBED_PROVIDER == "fastembed" else "0.18"))
# 无权内容的处理：相似度达到 DENIED_MIN 才算“相关的无权内容”；比有权内容高出 DENIED_MARGIN 以上时，直接给权限缺失提示，不调用模型
DENIED_MIN = float(os.getenv("DENIED_MIN", "0.55" if EMBED_PROVIDER == "fastembed" else "0.25"))
DENIED_MARGIN = float(os.getenv("DENIED_MARGIN", "0.10"))
EXPAND_MARGIN = float(os.getenv("EXPAND_MARGIN", "0.08"))  # 最高相似度低于 阈值+该值 时触发二次检索（仅在线模式）
CHUNK_SIZE = int(os.getenv("CHUNK_SIZE", "450"))
TABLE_ROWS_PER_CHUNK = int(os.getenv("TABLE_ROWS_PER_CHUNK", "10"))

# FAQ
FAQ_HIT_THRESHOLD = float(os.getenv("FAQ_HIT_THRESHOLD", "0.86"))       # 新问题与已发布 FAQ（标准问法或任一历史问法）的相似度达到该值时直接命中缓存
FAQ_CLUSTER_THRESHOLD = float(os.getenv("FAQ_CLUSTER_THRESHOLD", "0.60"))  # 未配置大模型时，问题向量聚类的平均链接阈值
FAQ_MIN_COUNT = int(os.getenv("FAQ_MIN_COUNT", "5"))                     # 聚类频次达到该值才推荐为 FAQ
GAP_MERGE_THRESHOLD = float(os.getenv("GAP_MERGE_THRESHOLD", "0.75"))    # 知识缺口合并阈值

SECRET = os.getenv("KB_SECRET", "qinghe-kb-demo-secret-change-me")
TOKEN_HOURS = int(os.getenv("TOKEN_HOURS", "12"))
