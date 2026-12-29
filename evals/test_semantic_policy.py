"""Offline checks for manual ingestion and the local retrieval modes."""
from unittest.mock import patch

from benchmark_rag import rag


def test_manual():
    rows = list(rag.manual_clauses(rag.Path(rag.__file__).with_name("service_manual.md")))
    assert len(rows) >= 48
    assert len({row["text"] for row in rows}) == len(rows)
    for row in rows:
        text, refs = rag.render([row["id"]], {})
        assert row["text"] in text
        assert refs[0]["source"] == row["source"]
    assert rag.render(["amount"], {})[1] == []


def test_fallback():
    query = "自提柜退货格口过小怎么办"
    with patch.object(rag, "MODEL_DIR", rag.Path("missing-model-dir")):
        assert rag.retrieve(query, mode="auto") == rag.retrieve(query, mode="policy")


def test_policy_overview_and_specific_discount_question():
    with patch.dict(rag.os.environ, {"POLICY_RETRIEVAL": "policy"}):
        overview = rag.candidates("退货的售后规则是什么")
        assert "window" in overview and "amount" in overview
        discount = rag.candidates("满减后部分退货的售后规则是什么")
        assert "满减后部分退货" in rag.DOCS[discount[0]]["title"]


if __name__ == "__main__":
    test_manual()
    test_fallback()
    print("PASS manual and lexical fallback")
