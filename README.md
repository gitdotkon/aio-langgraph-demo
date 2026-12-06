# AIO Sandbox + LangGraph (DeepAgents) 集成示例

基于字节跳动开源 [AIO Sandbox](https://github.com/agent-infra/sandbox) 官方示例整理。
用 LangGraph 生态的 DeepAgents 创建深度智能体，AIO Sandbox 作为代码执行后端。

> 项目上下文 / API / 沙箱环境事实与约定见 [Agent.md](Agent.md)。

## 架构

```
DeepAgents Agent (LangGraph)
    └── AIOSandboxBackend (sandbox_backend.py)   # 实现 BaseSandbox 协议
        ├── execute(cmd)       → client.shell.exec_command()
        ├── upload_files()     → client.file.write_file()
        └── download_files()   → client.file.download_file()
            └── agent-sandbox SDK → AIO Sandbox HTTP API (localhost:8080，本机容器)
```

Agent 获得 write / edit / read / ls / glob / execute 等工具，
所有操作都发生在 AIO Sandbox 的 Docker 容器里，与宿主机隔离。

> **运行时降级**：默认使用沙箱。启动时 `startup_check()` 会显式探测一次沙箱可达性并在日志中
> 打印模式与原因；之后 `agent_core.open_backend()` 每次先 HTTP 探测
> `SANDBOX_URL`（超时可用 `SANDBOX_PROBE_TIMEOUT` 调整，结果缓存 15s），
> 沙箱连不通时自动降级为本地 runtime（deepagents `LocalShellBackend`），
> 工作目录切换到项目下 `./local_workspace/`，提示词随之调整：
> 浏览器画面回显/沙箱内打开等沙箱专属能力在本地模式不可用（文件预览改走本地盘、宿主机浏览器）。
> ⚠️ 本地模式**无隔离**，agent 以本机用户权限执行命令，仅在可信环境使用。

提供两种运行形态，共享同一套 Agent 逻辑（`agent_core.py`）：

```
agent_core.py  # 系统提示词 / 模型 / Agent 构建（CLI 与 Web UI 共用）
├── main.py     # 命令行形态：流式打印执行过程
└── web_app.py  # Web 形态：FastAPI + 聊天界面 + 沙箱浏览器画面回显
    └── static/index.html
```

## 运行步骤

### 1. 启动 AIO Sandbox（需要 Docker）

> 本项目当前接入**本机 OrbStack/Docker 里运行的沙箱**：容器名 `aio-sandbox`，
> `.env` 中 `SANDBOX_URL=http://localhost:8080`。
> 若要用局域网机器上的沙箱，把 `SANDBOX_URL` 改成对应地址即可（注意 macOS 上
> `.local` 域名可能被系统网络过滤拦截，curl/Python 连不通而浏览器能开，此时改用 IP）。

先确保 Docker 引擎在跑（OrbStack 不随开机自启）：`open -a OrbStack`。
国内用户（加 `-d` 后台常驻，`--rm` 意味着停容器即丢 `/home/gem` 产物）：

```bash
docker run -d --name aio-sandbox --security-opt seccomp=unconfined -p 127.0.0.1:8080:8080 \
  enterprise-public-cn-beijing.cr.volces.com/vefaas-public/all-in-one-sandbox:latest
```

国际用户：

```bash
docker run -d --name aio-sandbox --security-opt seccomp=unconfined -p 127.0.0.1:8080:8080 \
  ghcr.io/agent-infra/sandbox:latest
```

启动后浏览器打开 http://localhost:8080
可看到沙箱控制台（终端 / 浏览器 / VSCode）。

### 2. 安装依赖（需要 Python 3.12+，推荐 uv）

```bash
cd aio-langgraph-demo
uv venv
uv sync
```

### 3. 配置环境变量

```bash
cp .env.example .env
# 编辑 .env，填入任意 OpenAI 兼容接口：
# - OpenRouter:  OPENAI_BASEURL=https://openrouter.ai/api/v1
# - 火山方舟:    OPENAI_BASEURL=https://ark.cn-beijing.volces.com/api/v3
#   MODEL_ID 形如 ep-xxxx 或 doubao-xxx
# - DeepSeek:    OPENAI_BASEURL=https://api.deepseek.com/v1
```

### 4. 运行

命令行形态（无登录交互：默认以 `admin` 身份注入企业上下文，`CLI_USER=alice uv run main.py …` 可换身份）：

```bash
uv run main.py
# 或直接带问题运行：
uv run main.py "用 Python 爬取一个网页标题并统计词频"
```

Web 交互界面形态（聊天 + 沙箱浏览器画面实时回显）：

```bash
uv run uvicorn web_app:app --reload --port 7860
# 浏览器打开 http://localhost:7860

# 局域网内其他设备访问（手机/平板）：需显式绑定 0.0.0.0，uvicorn 默认只监听 127.0.0.1
uv run uvicorn web_app:app --host 0.0.0.0 --port 7860
# 同一 Wi-Fi 下打开 http://<本机局域网IP>:7860
```

- **登录**：首次启动自动创建管理员 `admin`（初始密码 `admin123`，可用环境变量 `ADMIN_INITIAL_PASSWORD` 更改，启动日志有警告提示）。打开页面先登录；登录后在顶栏用户菜单里进「个人中心」（改密码、编辑个人偏好——平台级，对你的所有智能体生效）；admin 另有「管理后台」（维护公司属性与用户组织身份：职位/部门/权限清单）。每个用户只见自己的会话；企业上下文（公司属性+你的组织身份+个人偏好）由平台在每次任务时统一注入 Agent。
- 左侧输入任务，实时流式显示 Agent 回复、工具调用与返回结果；沙箱不可达时会自动降级本地 runtime，消息流里会显示系统提示。
- **先规划后执行 / 直接执行（开关）**：输入区有「🗒 先规划后执行 / ⚡ 直接执行」开关。开启时 Agent 第一条回复先列编号执行计划，随后不等确认自动逐步执行；聊天区会出**计划清单卡**，完成一条划掉一条、执行中那条高亮。中间执行细节收进单张可折叠的「🛠 执行细节」卡，最后简短总结与产物路径。
- 右侧点击「开始」轮询回显沙箱内浏览器 / 桌面截图（`/api/screenshot`，仅沙箱模式可用，本地模式显示降级提示）。
- **多会话标签栏**：顶部每个会话一个标签（运行中的标签有闪烁小圆点），互不干扰；新建会话开新标签，切标签不打断运行中的任务。任务运行在服务端后台（`/api/runs`），当前会话运行中会锁定输入，只能**打断**或转**后台执行**（转后台后可继续输入/开新会话，完成后从状态条回到前台）。
- **会话历史全量持久化**：每个会话一份 JSONL（`./data/sessions/`）作为唯一真源，不再用内存/数据库 checkpointer；刷新页面或重启服务后能接回原会话继续问（上下文不丢）。服务重启遗留下的“运行中”任务会读作 `interrupted`，不影响发新任务。
- **A2UI 生成式界面**：当需要你确认需求/做选择时，Agent 会直接回复一张可交互的表单或按钮卡片（声明式组件，非网页代码）；填好点提交即回传给 Agent，它会在同一会话里据此继续执行。

默认任务：调研 AI 编程助手市场，生成 `/home/gem/report.md` 与单文件 `/home/gem/report.html`。

## 自定义

- 改提问：`uv run main.py "你的问题"`，或在 Web 界面输入框直接发送
- 改系统提示词 / 默认任务：`agent_core.py` 中的 `_SYSTEM_PROMPT`、`_DEFAULT_TASK`（模板，`{WORKDIR}` 为工作目录占位）
- 换模型：`.env` 中的 `OPENAI_MODEL_ID`
- 降级工作区：`.env` 中的 `LOCAL_WORKSPACE_DIR`（默认 `./local_workspace`）

## 参考链接

- 官方仓库: https://github.com/agent-infra/sandbox
- 官方文档: https://sandbox.agent-infra.com/
- 本示例原目录: examples/langgraph-deepagents-integration
