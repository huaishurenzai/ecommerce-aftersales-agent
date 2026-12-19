"""Local policy retrieval. Monetary values and eligibility come from the rules API."""
import json
import re
from pathlib import Path
from collections import Counter
from functools import lru_cache

import numpy as np

CLAUSES = json.loads(Path(__file__).with_name("policy_clauses.json").read_text(encoding="utf8"))
DOCS = {row["id"]: row for row in CLAUSES}
if len(DOCS) != len(CLAUSES):
    raise ValueError("Duplicate clause identifier")

UNKNOWN = "现有售后资料没有覆盖这个问题，请联系人工客服核实。"
UNSUPPORTED = re.compile("运费|邮费|发票|保险|保修|赔偿|优惠券|到账时间|几天到账|补偿|换货|积分|税费|退到哪张卡")
GENERAL = re.compile("售后政策|退款政策|退款规则|售后规则|人工审核条件|需要审核吗|为什么.{0,6}审核")
ORDER_ELIGIBILITY = re.compile(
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
def index():
    docs = [terms(" ".join(row[k] for k in ("title", "keywords", "text"))) for row in CLAUSES]
    vocab = sorted(set().union(*docs))
    counts = np.array([[d[t] for t in vocab] for d in docs], dtype=float)
    df = (counts > 0).sum(axis=0)
    idf = np.log(1 + (len(docs) - df + .5) / (df + .5))
    length = counts.sum(axis=1, keepdims=True)
    bm = idf * counts * 2.2 / (counts + 1.2 * (.25 + .75 * length / length.mean()))
    tf = np.log1p(counts) * idf
    tf /= np.linalg.norm(tf, axis=1, keepdims=True)
    basis = np.linalg.svd(tf, full_matrices=False)[2][:6].T
    vectors = tf @ basis
    vectors /= np.maximum(1e-9, np.linalg.norm(vectors, axis=1, keepdims=True))
    return vocab, idf, bm, basis, vectors


def retrieve(query, hybrid=True):
    vocab, idf, bm, basis, vectors = index()
    freq = terms(re.sub("退款|售后规则|售后政策", " ", query))
    q = np.array([min(freq[t], 2) for t in vocab])
    sparse = bm @ q
    embedded = (np.log1p(q) * idf) @ basis
    dense = vectors @ embedded / max(1e-9, np.linalg.norm(embedded))
    scores = np.zeros(len(DOCS))
    for values in ([sparse, dense] if hybrid else [sparse]):
        for rank, i in enumerate(np.argsort(-values, kind="stable"), 1):
            if values[i] > 0:
                scores[i] += 1 / (10 + rank)
    # Require lexical support before quoting a clause, even if LSA ranks it highly.
    keys = list(DOCS)
    ranked = sorted((i for i in range(len(keys)) if sparse[i] >= 1.05),
                    key=lambda i: -(scores[i] + (0.035 * sparse[i] / sparse.max() if hybrid else 0)))
    return [keys[i] for i in ranked[:3]]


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
    if GENERAL.search(query) and (not hits or not re.search(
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
