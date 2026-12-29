"""Local policy retrieval. Monetary values and eligibility come from the rules API."""
import json
import os
import logging
from threading import Lock
import re
from pathlib import Path
from collections import Counter
from functools import lru_cache

import numpy as np

CLAUSES = json.loads(Path(__file__).with_name("policy_clauses.json").read_text(encoding="utf8"))


def manual_clauses(path):
    sections = re.split(r"^## (\d+) (.+)$", path.read_text(encoding="utf8"), flags=re.M)
    if len(sections) < 4:
        raise ValueError("Missing manual sections")
    for group, name, body in zip(sections[1::3], sections[2::3], sections[3::3]):
        chunks = re.split(r"^### (\d+) (.+)$", body, flags=re.M)
        if chunks[0].strip() or len(chunks) == 1:
            raise ValueError(f"Missing subsection in {name}")
        for number, topic, content in zip(chunks[1::3], chunks[2::3], chunks[3::3]):
            if not content.strip() or len(content) > 450:
                raise ValueError(f"Check section {group}.{number}")
            yield dict(id=f"faq-{group}-{number}", title=f"{name} · {topic}",
                       keywords=f"{name} {topic}", text=content.strip(),
                       source=f"模拟商城售后操作手册 §{group}.{int(number)}")


CLAUSES.extend(manual_clauses(Path(__file__).with_name("service_manual.md")))
DOCS = {row["id"]: row for row in CLAUSES}
if len(DOCS) != len(CLAUSES):
    raise ValueError("Duplicate clause identifier")

UNKNOWN = "现有售后资料没有覆盖这个问题，请联系人工客服核实。"
TOPICS = re.compile("七天无理由|7天无理由|生鲜|冷链|定制|刻字|美妆|粉饼|虚拟商品|兑换码|运费险|商品破损举证|开箱录像|超时未发货|平台仲裁|会员权益|退货寄件|换货|发票|家电维修|售后常见问题|拆包发货|退货仓|入库|优惠分摊|满减|优惠券|退款流水|混合支付|分期账单|换修|备件|大件|价保|价格保护|自提柜|门店退货|缺件|少件|赠品|售后单号|商家签收|退货码|退货地点|纸箱|降价|退差额|送修|退回去|退货验货|上门拆机|复检|回收|外箱|序列号")
UNSUPPORTED = re.compile("运费谁|谁承担运费|邮费|赔偿|到账时间|几天到账|补偿|退到哪张卡")
GENERAL = re.compile("售后政策|退款政策|退款规则|售后规则|人工审核条件|需要审核吗|为什么.{0,6}审核")
ORDER_ELIGIBILITY = re.compile(
    r"(?:还没|尚未|没有|未)(?:点|点击)?(?:确认收货|签收|发货|收货).{0,8}(?:支持|允许|能否|可以|能).{0,6}(?:退款|退货|售后)|"
    r"(?:哪些|什么|哪种|何种).{0,4}订单状态|订单状态.{0,8}(?:支持|允许|符合|才可以|才能)"
)
DELIVERY_AGE = re.compile(r"(?:签收|收(?:到)?货).{0,4}[零一二两三四五六七八九十百\d]+天")
POLICY_QUERY = re.compile(
    "售后期限|售后时效|退货最晚|几天内|签收.{0,8}(?:能退|可退|审核|能否申请)|大额退款|超过多少元"
    "|(?:破损|质量|碎了|损坏|金额|一周|元|第.天).{0,8}(?:审核|人工)|退款.{0,6}(?:门槛|上限)"
    "|哪些订单状态|(?:订单状态|待发货).{0,8}退|待审核.{0,5}占用|(?:多件|商品).{0,8}(?:分次|只退)"
    "|(?:预占|驳回|拒绝|额度|件数|金额).{0,8}(?:恢复|解冻|释放|计算|算法|怎么算)|能否分次|运费谁|谁承担运费"
)


def terms(text):
    return Counter(w[i:i+2] for w in re.findall(r"[一-鿿]+", text) for i in range(len(w)-1))


@lru_cache(maxsize=1)
def lexical_index():
    docs = [terms(" ".join(row[k] for k in ("title", "keywords", "text"))) for row in CLAUSES]
    vocab = sorted(set().union(*docs))
    counts = np.array([[d[t] for t in vocab] for d in docs], dtype=float)
    df = (counts > 0).sum(axis=0)
    idf = np.log(1 + (len(docs) - df + .5) / (df + .5))
    length = counts.sum(axis=1, keepdims=True)
    bm = idf * counts * 2.2 / (counts + 1.2 * (.25 + .75 * length / length.mean()))
    return vocab, idf, bm, counts


@lru_cache(maxsize=1)
def index():
    vocab, idf, bm, counts = lexical_index()
    tf = np.log1p(counts) * idf
    tf /= np.linalg.norm(tf, axis=1, keepdims=True)
    basis = np.linalg.svd(tf, full_matrices=False)[2][:96].T
    vectors = tf @ basis
    vectors /= np.maximum(1e-9, np.linalg.norm(vectors, axis=1, keepdims=True))
    return vocab, idf, bm, basis, vectors


MODEL_DIR = Path(os.environ.get("POLICY_MODEL_DIR", Path(__file__).resolve().parent / "../../../../.local/rag"))
MODEL_LOCK = Lock()


class Encoder:
    def __init__(self, name):
        import onnxruntime as ort
        from tokenizers import Tokenizer
        self.tokenizer = Tokenizer.from_file(str(MODEL_DIR / f"{name}-tokenizer.json"))
        self.tokenizer.enable_truncation(max_length=512)
        self.tokenizer.enable_padding(pad_id=self.tokenizer.token_to_id("<pad>") or 0)
        config = ort.SessionOptions()
        config.intra_op_num_threads = 3
        self.session = ort.InferenceSession(str(MODEL_DIR / f"{name}-model_quantized.onnx"),
                                            config, providers=["CPUExecutionProvider"])

    def predict(self, texts):
        batch = self.tokenizer.encode_batch(texts)
        fields = {"input_ids": "ids", "attention_mask": "attention_mask", "token_type_ids": "type_ids"}
        inputs = {x.name: np.asarray([getattr(t, fields[x.name]) for t in batch], dtype=np.int64)
                  for x in self.session.get_inputs()}
        return self.session.run(None, inputs)[0]


class SemanticIndex:
    def __init__(self):
        import faiss
        self.encoder = Encoder("small-zh-v1.5")
        self.ranker = Encoder("reranker-base")
        self.texts = [f"{d['title']}。{d['keywords']}。{d['text']}" for d in CLAUSES]
        vectors = np.concatenate([self.embed(self.texts[i:i+16]) for i in range(0, len(self.texts), 16)])
        self.index = faiss.IndexFlatIP(vectors.shape[1])
        self.index.add(vectors)

    def embed(self, texts):
        vectors = self.encoder.predict(texts)[:, 0, :]
        return np.ascontiguousarray(vectors / np.maximum(np.linalg.norm(vectors, axis=1, keepdims=True), 1e-9))

    def search(self, query, mode, k):
        query = re.sub(r"^(?:售后|退款)?(?:政策|规则)?咨询[，,：: ]*", "", query)
        q = MISSING_RECORDING.sub("缺少录像", query)
        scores, indices = self.index.search(self.embed(["为这个句子生成表示以用于检索相关文章：" + q]), min(len(DOCS), max(15, k)))
        dense = [CLAUSES[i]["id"] for i in indices[0]]
        if mode == "dense":
            return dense[:k]
        lexical = retrieve(query, mode="policy", k=max(15, k))
        fused = Counter()
        for ranking in (lexical, dense):
            for rank, key in enumerate(ranking, 1):
                fused[key] += 1 / (10 + rank)
        keys = [key for key, score in fused.most_common(max(6, k))]
        if mode == "fusion":
            return keys[:k]
        if mode == "auto":
            if lexical:
                topic = DOCS[lexical[0]]["title"].split(" · ")[-1]
                if expand(query) != query or topic in query or (
                        lexical[0] in dense[:3] and not weak_match(query, lexical)):
                    return list(dict.fromkeys(lexical[:2] + dense[:1] + lexical + dense))[:k]
                if dense[0] == lexical[0]:
                    return list(dict.fromkeys(dense[:1] + keys + dense))[:k]
            if scores[0, 0] < .48:
                return []
            if scores[0, 0] - scores[0, 1] >= .025 or scores[0, 0] >= .65:
                return dense[:k]
            keys = list(dict.fromkeys(dense[:3] + keys))[:max(6, k)]
        pairs = [(q, DOCS[key]["title"] + "。" + DOCS[key]["text"]) for key in keys]
        logits = self.ranker.predict(pairs).reshape(-1)
        ranked = [keys[i] for i in np.argsort(-logits, kind="stable")]
        if mode == "auto":
            if max(logits) < -5:
                return []
            ranked = list(dict.fromkeys([ranked[0], dense[0], dense[1]] + ranked))
        return ranked[:k]


@lru_cache(maxsize=1)
def semantic_index():
    return SemanticIndex()


def retrieve(query, hybrid=None, *, mode=None, k=3):
    if mode is None and hybrid is None:
        mode = os.getenv("POLICY_RETRIEVAL", "auto")
    if mode == "auto" and not (MODEL_DIR / "reranker-base-model_quantized.onnx").is_file():
        mode = "policy"
    if mode in {"rerank", "fusion", "dense", "auto"}:
        try:
            with MODEL_LOCK:
                return semantic_index().search(query, mode, k)
        except Exception:
            if mode != "auto":
                raise
            logging.getLogger(__name__).exception("Semantic retrieval unavailable")
            mode = "policy"
    if mode not in {"policy", "bm25", "rrf", "vector", None}:
        raise ValueError("Unknown retrieval mode")

    mode = mode or ("policy" if hybrid is None else "rrf" if hybrid else "bm25")
    vocab, idf, bm, _ = lexical_index()
    if mode == "policy":
        query = expand(query)
    freq = terms(re.sub("退款|售后规则|售后政策", " ", query))
    q = np.array([min(freq[t], 2) for t in vocab])
    if mode == "policy":
        weights = bm @ q
        for i, row in enumerate(CLAUSES):
            if " · " in row["title"]:
                topic = row["title"].split(" · ")[1]
                weights[i] += 3 * sum((terms(topic) & freq).values())
        return [CLAUSES[i]["id"] for i in np.argsort(-weights, kind="stable")[:k] if weights[i] > 0]
    sparse = bm @ q if mode != "vector" else None
    rankings = [] if sparse is None else [sparse]
    if mode != "bm25":
        _, _, _, basis, vectors = index()
        embedded = (np.log1p(q) * idf) @ basis
        rankings.append(vectors @ embedded / max(1e-9, np.linalg.norm(embedded)))
    scores = Counter()
    for values in rankings:
        for rank, i in enumerate(np.argsort(-values, kind="stable")[:30], 1):
            if values[i] > 0:
                scores[int(i)] += 1 / (10 + rank)
    return [CLAUSES[i]["id"] for i, _ in scores.most_common(k)]


MISSING_RECORDING = re.compile(
    r"(?:没有|没录|未录|忘记录|忘了录|无|缺少|缺失|没拍|未拍|忘拍|未保留|没保存)"
    r"(?:下|制|摄|了|任何|完整的?|开箱|拆箱|收货|的){0,5}(?:录像|视频|录影)"
)


def expand(query):
    query = MISSING_RECORDING.sub("缺少录像", query)
    aliases = (
        (r"(?:外箱|箱子|纸箱|包装).{0,4}(?:压扁|压坏|变形|凹陷|瘪)", "外箱挤压"),
        (r"(?:寄回|寄件|退回).{0,5}地址", "退货地址"),
        (r"(?:单号|运单).{0,4}(?:错|修改|更正)", "修改单号"),
    )
    return " ".join([query] + [label for pattern, label in aliases if re.search(pattern, query)])


def faq_selection(query, hits):
    query = MISSING_RECORDING.sub("缺少录像", query)
    query = re.sub(r"^(?:售后|退款)?(?:政策|规则)?咨询[，,：: ]*", "", query)
    if not re.search("而且|还有|同时|以及|另外|和|还|，|、", query):
        return hits[:1]
    group = hits[0].rsplit("-", 1)[0]
    selected = hits[:1]
    words = terms(query)
    covered = terms(DOCS[hits[0]]["title"])
    for key in hits[1:]:
        if key.startswith(group + "-"):
            topic = terms(DOCS[key]["title"].split(" · ")[-1])
            if (topic & words) - covered:
                selected.append(key)
                covered.update(topic)
    return selected


def asks_review_age(text):
    return bool(DELIVERY_AGE.search(text) and re.search("审核|人工|自动|审批", text))


def weak_match(query, keys):
    if not keys:
        return True
    row = DOCS[keys[0]]
    overlap = terms(query) & terms(row["title"] + " " + row["keywords"])
    return len(overlap.keys() - {"退款", "申请", "人工", "审核", "售后", "自动"}) < 2


def candidates(query):
    if UNSUPPORTED.search(query):
        return []
    hits = retrieve(query)
    general = GENERAL.search(query)
    if hits and hits[0].startswith("faq-") and (
        not general or TOPICS.search(query) or not weak_match(query, hits)
    ):
        return hits
    if general and (not hits or not re.search(
            "额度|预占|占用|大额|破损|质量|金额|单笔|签收|元|原因|一周|订单状态|几天|碎了|损坏|过期|分次|退一件|释放|计算", query)):
        return ["window", "amount", "age", "reason", "status"]
    return hits


def render(keys, rules):
    values = {}
    for name, key in (("window", "aftersalesWindowDays"), ("age", "autoApproveMaxDaysSinceDelivered"),
                      ("amount", "autoApproveMaxAmountCents")):
        n = rules.get(key)
        if type(n) is int and n >= 0:
            values[name] = f"¥{n//100}.{n%100:02d}" if name == "amount" else str(n)
    labels = {"DAMAGED": "商品破损", "QUALITY_ISSUE": "质量问题",
              "DELIVERED": "已签收", "COMPLETED": "已完成"}
    for name, key in (("reason", "manualReviewReasonCodes"), ("status", "eligibleOrderStatuses")):
        codes = rules.get(key)
        if isinstance(codes, list) and codes and all(isinstance(c, str) and c in labels for c in codes):
            values[name] = "、".join(labels[c] for c in codes)
    lines, citations = [], []
    for key in keys:
        row = DOCS[key]
        title, template = row["title"], row["text"]
        try:
            sentence = template.format(**values)
        except KeyError:
            continue
        source = row["source"]
        citations.append(dict(id=key, title=title, source=source))
        lines.append(f"[{title}] {sentence}")
    return ("\n".join(lines) or (UNKNOWN if not keys else "暂时无法获取退款规则。")), citations
