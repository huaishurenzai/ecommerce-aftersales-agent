# 电商售后工单 Agent

`agent-service-toolkit/` 是 Python Agent 服务和 Streamlit 界面，基于 [agent-service-toolkit](https://github.com/JoshuaC215/agent-service-toolkit/tree/ab558df54842099b36347c15c630c16ffa96cb15)。`aftersales-service/` 是 Spring Boot 3 服务，使用 MyBatis-Plus 访问 MySQL。

## 启动 Python 服务

需要 Python 3.12、uv 和可用的模型服务。以下配置使用 llama.cpp 在本机提供的 OpenAI 兼容接口，模型别名为 `qwen2.5-0.5b-instruct`。在当前工作区可通过已下载的模型启动。

```powershell
& .\.local\llama\llama-server.exe --model .local/qwen-modelscope.gguf --alias qwen2.5-0.5b-instruct --host 127.0.0.1 --port 8090 --ctx-size 2048 -n 128 --parallel 1
```

在另一个终端启动 FastAPI。

```powershell
Set-Location agent-service-toolkit
& ..\.local\tools\bin\uv.exe sync --frozen --no-dev
$env:HOST = '127.0.0.1'
$env:PORT = '8080'
$env:COMPATIBLE_MODEL = 'qwen2.5-0.5b-instruct'
$env:COMPATIBLE_API_KEY = 'local'
$env:COMPATIBLE_BASE_URL = 'http://127.0.0.1:8090/v1'
$env:SQLITE_DB_PATH = '../.local/agent.sqlite'
.\.venv\Scripts\python.exe src/run_service.py
```

在第三个终端启动 Streamlit。

```powershell
Set-Location agent-service-toolkit
$env:AGENT_URL = 'http://127.0.0.1:8080'
.\.venv\Scripts\python.exe -m streamlit run src/streamlit_app.py --server.address 127.0.0.1 --server.port 8501
```

打开 [Chatbot](http://127.0.0.1:8501/?agent=chatbot)，输入 `What is 2 plus 2? Answer with only the number.`，检查聊天界面是否显示模型回复。

## 启动 Java 服务

需要 JDK 17 和 MySQL 8。启动 MySQL 后，创建 `aftersales` 数据库，并为应用账户授予该数据库的 `SELECT`、`CREATE`、`INSERT` 和 `UPDATE` 权限。服务默认连接 `127.0.0.1:3307`，可通过 `AFTERSALES_DB_URL` 和 `AFTERSALES_DB_USER` 修改连接参数。

当前工作区已初始化独立的 MySQL 数据目录和应用账户。重启该实例时，可从工作区根目录运行以下命令。若临时映射已解除，先用 `subst M: "$PWD"` 重新建立映射。

```powershell
$mysqlData = (Resolve-Path .local/mysql).Path
mysqld --no-defaults --console --bind-address=127.0.0.1 --port=3307 --mysqlx=OFF "--datadir=$mysqlData"
```

```powershell
Set-Location aftersales-service
$env:SPRING_PROFILES_ACTIVE = 'local'
$env:AFTERSALES_DB_PASSWORD = Get-Content ../.local/mysql-password.txt -Raw
.\mvnw.cmd spring-boot:run
```

`local` 配置会创建 `demo_record` 表并写入一条测试数据。请求 `GET http://127.0.0.1:8081/api/demo-records/1` 应返回 `{"id":1,"message":"MySQL connection verified"}`。请求不存在的记录应返回 HTTP 404。
