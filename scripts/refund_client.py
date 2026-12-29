"""Interactive client for local refund services."""
import getpass
import uuid

import requests


def main():
    agent = getpass.getpass("请输入 Agent 账号密钥：")
    sid = input("会话 UUID（回车新建）：").strip()
    session = uuid.UUID(sid) if sid else uuid.uuid4()
    print("当前会话", session)
    url = f"http://127.0.0.1:8091/sessions/{session}"

    def post(path, data, key):
        response = requests.post(path, json=data, headers={"Authorization": "Bearer " + key},
                                 timeout=120, allow_redirects=False)
        if response.status_code != 200:
            raise RuntimeError(f"HTTP {response.status_code}，请查询申请状态并重新核对")
        return response.json()

    grant = None
    while text := input("发送消息（回车结束）：").strip():
        try:
            result = post(url + "/messages", {"text": text}, agent)
            print(result["reply"])
            card = result.get("review")
            if not card:
                continue
            data = card["authorization"]
            print("订单", data["orderId"], "商品编号", data["orderItemId"], "件数", data["quantity"])
            print("原因代码", data["reasonCode"], "退款金额（分）", data["amountCents"])
            print("申请编号", data["requestId"])
            if input("核对以上信息后输入 YES 提交，回车继续对话：") != "YES":
                continue
            body = {"review_id": card["review_id"]}
            if card["action"] == "submit":
                key = getpass.getpass("请输入独立的交易密钥：")
                grant = post("http://127.0.0.1:8081/api/tickets/authorizations", data, key)
                grant["requestId"] = data["requestId"]
            if grant and grant["requestId"] == data["requestId"]:
                body["approval"] = grant["approval"]
            print(post(url + "/confirm", body, agent)["reply"])
        except (requests.RequestException, RuntimeError) as exc:
            print("请求未完成，请先查询工单。", exc)


if __name__ == "__main__":
    main()
