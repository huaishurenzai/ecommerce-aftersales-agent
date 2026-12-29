# 网站部署与访问控制

## 只分享操作演示

将 [index.html](demo/index.html) 和 [refund.mp4](demo/refund.mp4) 放在同一目录，用浏览器打开页面或把这两个文件上传到静态网站托管服务。访客可以点击各步骤播放相应片段，无需购买云服务器或提供账号密钥。[GitHub Pages](https://docs.github.com/en/pages/getting-started-with-github-pages/what-is-github-pages) 可托管此类静态页面。发布时只上传演示文件。

## 邀请访客试用

按[启动说明](../README.md#本机启动)运行服务。使用独立模拟账号，按[账号配置](refund-review.md#网页操作与账号配置)限制提交权限。不同访客使用不同账号，避免共用订单额度和会话数据。

- **临时使用本机**　保持主机在线。已有 Cloudflare 托管的域名时，先配置 [Access 访问策略](https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/self-hosted-public-app/)，仅允许受邀用户登录。再在宿主机上运行 [Cloudflare Tunnel](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/)，把该域名指向 `http://127.0.0.1:8501`。演示结束后关闭隧道、撤销演示账号并更新服务。
- **长期使用云服务器**　在 Linux 主机上部署 Docker Engine、Compose 和 Caddy。将域名解析到该主机，在服务器本地生成 `.env`，配置可访问的模型接口，执行 `docker compose up -d --build`。验证本机网页可用后，在宿主机的 Caddyfile 中将下面的示例域名替换为实际域名。

```caddyfile
demo.example.com {
    reverse_proxy 127.0.0.1:8501
}
```

检查配置并重新加载 Caddy。[Caddy 自动申请 HTTPS 证书](https://caddyserver.com/docs/quick-starts/reverse-proxy)时需要正确的域名解析与外部访问条件。网站仅向外提供 80 和 443 端口，管理端口按来源地址单独限制。若只邀请少数人使用，再设置访问名单。反向代理需要支持 WebSocket。

[主 Compose 配置](../docker-compose.yml)把网页、退款 API、通用 Agent、Java 和 MySQL 的宿主机端口绑定至 `127.0.0.1`。Redis 与 RabbitMQ 仅使用容器网络。保持服务端口的[本机绑定](https://docs.docker.com/engine/network/port-publishing/)。只代理网页，避免向公网暴露订单查询接口和数据库。

## 运行检查

```sh
docker compose ps
curl -fsS http://127.0.0.1:8501/_stcore/health
curl -i http://127.0.0.1:8091/ready
docker compose logs --tail 80 aftersales-service refund-api streamlit-app
```

退款 API 就绪后返回 HTTP 204。用访客账号登录后，核实订单归属、查询可退金额，并尝试修改数量。若允许提交，再用对应账号的交易密钥核对结果。模拟数据和会话会保存在数据卷中。

## 数据库迁移

新库执行 `scripts/init-db` 中的初始化脚本。已有订单、工单和退款消息表的 MySQL 8 数据库应先备份并暂停写入与消费者。缺少授权表或取消审计表时执行 [refund-approval.sql](../scripts/migrations/refund-approval.sql)，仅在旧版消息表尚未迁移时执行一次 [refund-ha.sql](../scripts/migrations/refund-ha.sql)。校验迁移前后的消息总数、失败次数和待处理工单号，再启动新版本服务。Redis 中的会话由新服务写入，历史本地文件不会自动导入。

## 存储与维护

MySQL 保存订单、工单、授权记录和退款任务。Redis 保存检查点与会话锁。RabbitMQ 负责分发模拟退款任务。单机部署应定期备份数据卷并验证恢复流程，限制日志和备份的读取权限。重点检查 `refund_outbox` 中 `DEAD` 状态的记录、逾期任务及队列中未确认的消息。详见[异步记账](refund-streams.md)。
