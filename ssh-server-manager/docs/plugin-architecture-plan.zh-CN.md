# Hoploom 模块化与插件底座升级蓝图

本文档记录 Hoploom 插件化架构升级的**前置待解问题、核心技术契约、全仓库逐文件变更清单，以及分阶段有序开发计划**。它是正式动工前的工程基线：每一阶段的代码提交、安全审查、契约重生成与测试验收均以此为准。

---

## 一、背景、目标与非目标

### 1.1 升级目标
1. **核心主体保持精简**：将长尾文件格式预览（PDF、Parquet、HDF5、SQLite、Notebook、压缩包、专有二进制等）与特定服务器的领域服务管理（GPU、Slurm、Docker、systemd、远程 Web 服务隧道、自研守护进程等）从核心包剥离，按需加载与安装依赖。
2. **四端统一能力投影**：插件在 `ApplicationServices` 层一次注册，自动按统一语义投影至 **Web UI**、**`dsh-hoploom` 嵌入式侧栏**、**CLI（含 `--json`）** 与 **MCP / Agent Skill**。
3. **Agent 实时「起草 → 校验 → 授权调用 → 沉淀 → 复用」闭环**：在严守安全红线的前提下，支持 AI Agent 优先检索复用已有插件；遇到长尾需求时可快速生成低门槛插件草稿，经验证/确认后固化为可跨会话复用的正式能力。
4. **官方插件矩阵**：提供开箱即用的零依赖内置官方插件，以及按需创建隔离虚拟环境的重依赖官方插件。

### 1.2 明确非目标（Non-goals）
- **不做同进程 Python `import` 插件**：第三方或 Agent 编写的代码绝不进入 Hoploom 主进程内存，绝不接触 `vault.py`、`askpass.py`、`BrowserSession` 或 CSRF 密钥。
- **不在第一版引入重型微前端构建链或跨源 `<iframe src>`**：不要求用户在运行期安装 Node.js，不破坏前端 `150 KiB` 初始 / `250 KiB` 总计 gzip 预算。
- **不破坏现有兼容性契约**：保留 `ssh_server_manager` 包名、`SSM_*` 变量、Vault 命名空间、`serverctl` 别名以及 `ssh-server-manager.export` v1 字节级确定性导出契约。
- **不把插件变成静默探针**：打开主机详情、加载主机列表、浏览目录列表时，绝不因安装了插件而自动发起 DNS、SSH、SFTP 或 Vault 操作。

---

## 二、动工前必须解决的六大核心技术问题（Problems & Locked Resolutions）

### P-01：系统 OpenSSH `sftp` 不支持字节区间读取（`read_range` / `tail`）
- **问题根源**：`ssh_runner.py` 生产传输基于系统 OpenSSH `sftp -b` 批处理命令，而非进程内 SFTP 库。系统 `sftp` 无任意 `(offset, length)` 读取或文件尾部截取指令；若强行用 `ssh exec` 调 `dd`/`head`，在 **SFTP-only 受限主机**（`ForceCommand internal-sftp`）或 **Windows OpenSSH Server** 上会失败，且存在 SFTP chroot 与登录 shell 根目录不一致读错文件的风险。
- **锁定解法（双通道分级取数原语）**：
  1. **优先通道（受控远端分片探针）**：复用 `remote_files.py` 的「stdin JSON 传参 + SFTP 文件大小/类型一致性核验」机制，在具备可用 shell/Python 的主机上支持 `head`、`tail`、`range` 及大文件远端摘要探测（`remote_probe`）。
  2. **降级通道（纯 SFTP 只读暂存）**：在 SFTP-only 或远端探针不可用的主机上，仅允许对不超过阈值（默认 `<= 10 MiB`，受 `TransferGate` 管控）的文件执行完整 SFTP 下载至私有只读暂存区；超大文件返回明确错误码 `range_unsupported_on_sftp_only_host`，绝不静默拉取整份大文件。

### P-02：严格 CSP、`dsh-hoploom` 嵌入式代理限制与前端体积门禁冲突
- **问题根源**：
  - `dsh-hoploom/src/embedded.ts` 与 `frontend/src/api.ts` 将所有后端请求改写为带 `X-Hoploom-Frame` / `X-Hoploom-Origin` / `X-Hoploom-Method` 请求头的 `POST ./ui-api?path=...`。浏览器原生的 `<iframe src="/api/v1/...">`、`<img src="/api/v1/...">`、`<script src>` 只发普通 `GET`，在嵌入式面板中会直接 `400/401`。
  - `webapp.py` 与 `embedded.ts` 的 CSP（`default-src 'self'; script-src 'self'; img-src 'self' data:`）禁止内联脚本与未授权子资源。
  - `check-build.mjs` 卡死 `150 KiB / 250 KiB` gzip，且 `dsh-hoploom/scripts/build-client.mjs` 会把前端打成单文件 `lib/ui.js`。
- **锁定解法**：
  1. **砍掉早期 Tier 2 `<iframe>` 微前端包袱**：所有文件预览（含 PDF 分页渲染、Notebook 单元格拆解、Parquet/Excel 表格抽样）统一在插件后端转换为 **Tier 1 强类型声明式视图块（`ViewBlock`）**。
  2. **媒体资源一律走 `api.ts` 受控 `Blob` 通道**：前端组件绝不写裸 `/api/v1/...` URL，统一经 `api.ts` 获取二进制流后转为受限 `data:`（小图）或 `URL.createObjectURL(blob)`（大图，并在 `webapp.py` 与 `embedded.ts` 的 CSP `img-src` 同步加入 `blob:`，组件卸载立即 `revokeObjectURL`）。
  3. **零外部 UI 依赖**：`PluginBlockRenderer` 纯手写原生表格、指标卡、`<pre>` 代码/日志块与轻量内联 SVG，通过 `React.lazy` 拆包，gzip 增量严控在 `8 KiB` 以内。

### P-03：插件安全信任边界、混淆代理人（Confused Deputy）与间接 Prompt Injection
- **问题根源**：普通本地 Python 子进程与当前系统用户同权（可读 `~/.ssh/`、可开公网连接外传数据）；同时若恶意服务器日志通过间接提示词注入诱导 Agent 实时生成并执行插件脚本，会导致任意代码执行或远端越权操作。
- **锁定解法（硬性分层与内容哈希门禁）**：
  1. **Tier A（纯声明式 YAML 插件）**：完全由 Hoploom 内核解释执行（参数化 `argv` 模版 + 内置解析器 + 视图映射），**零本地代码执行、零外网连接能力**。Agent 仅被允许对**只读型 Tier A 插件**免人类确认起草并运行。
  2. **Tier B（可执行 Python 脚本插件）**：Agent 可起草 `draft` 并做静态检查，但**首次运行、文件修改后运行、安装第三方 PyPI 依赖、或执行 `mutating` 远程写操作，必须由人类在本地终端或 Web UI 显式审批，锁定插件目录树 SHA-256 哈希（`approved_sha256`）**。每次运行前重新计算哈希，不匹配立即以 `hash_mismatch` 拒绝（Fail-closed）。
  3. **最小权限天花板**：纯本地解析型 `file.previewer` **不具备任何宿主回调接口**，仅接收离线字节流或只读暂存文件路径，并以 `python -I`（隔离模式）和净化后的最小环境变量启动。

### P-04：双向 JSON-RPC 复杂度过高、易死锁且不利于 Agent 编写
- **问题根源**：全员双向有状态 JSON-RPC 需要处理跨平台管道并发、重入锁与前端断连级联取消，且大模型手写双向状态机容易出错。
- **锁定解法（Fetch-Transform 两阶段无状态管道）**：
  1. **阶段一（Kernel Fetch）**：内核读取 `plugin.yaml` 中的 `data_source`（如文件头切片、只读暂存文件、或受控 `argv` 远程命令），利用现有 `SSHRunner`、`TransferGate` 与 `DisconnectWatch` 完成远程取数。
  2. **阶段二（Plugin Transform）**：Tier A 直接由内核内置解析器生成 `ViewBlock`；Tier B 由内核拉起单次无状态子进程，通过 `stdin` 传入脱敏上下文与原始数据负载，从有界 `stdout` 读取单次 JSON 响应后立即退出，超时或客户端断开直接按进程组终止。

### P-05：Agent 过度造轮子导致响应变慢与“草稿垃圾场”（Plugin Sprawl）
- **问题根源**：单次排障若走插件起草链路会严重拖慢响应（违背 `SKILL.md` 秒级响应准则）；长期未清理的草稿会造成命名与匹配冲突。
- **锁定解法**：
  1. **明确触发阈值**：一次性查看、普通文本检查强制使用 `hoploom exec`；仅在 **① 需要 Web UI 可视化预览/面板、② 专有/复杂二进制格式解析、③ 用户明确要求固化某主机特有服务** 三种场景下才进入插件起草流程。
  2. **草稿治理**：`draft` 插件默认带 `7 天` TTL（到期未 `promote` 自动标记过期并可一键清理），默认不出现在全局主导航；同主机同名服务或同优先级冲突显式报错，绝不静默覆盖。

### P-06：跨平台可移植性、离线依赖回退与导出契约兼容
- **问题根源**：CI 与用户覆盖 macOS / Linux / Windows，且内网环境未必安装 `uv` 或可访问公网；`portable.py` 要求导出文件完全确定性。
- **锁定解法**：
  1. **依赖环境回退链**：复用 `dependencies.py` 策略——优先 `uv venv` + `uv pip`，缺失时回退标准库 `venv` + `pip`，离线或失败时返回结构化 `needs_attention` 与明确修复提示。
  2. **Windows 兼容**：禁用 POSIX shebang 假定，统一用 `<env_python> -I <script.py>` 启动；路径对比统一使用 `os.path.normcase`；进程树终止区分 POSIX `os.killpg` 与 Windows `taskkill /T /F`。
  3. **导出契约隔离**：保持 `portable.py` 现有 `ssh-server-manager.export` v1 字段零破坏；主机绑定的插件逻辑标识与工作区自定义插件提供独立的无秘密确定性导入导出（`hoploom plugin export/import`）。

---

## 三、插件底座核心技术契约

### 3.1 本地存储与运行时目录规划
在 `paths.py` 中扩展（全部遵循 `ensure_private_dir` 0700 权限）：
- `<SSM_DATA_DIR>/plugins/workspace/<plugin_key>/`：用户/正式沉淀的本地插件（`plugin.yaml` + 可选 `main.py` + 可选 `SKILL.md`）。
- `<SSM_DATA_DIR>/plugins/drafts/<plugin_key>/`：Agent 起草的待验证/待转正草稿。
- `<SSM_DATA_DIR>/plugins/installed/<plugin_key>/`：已安装的外部/官方重依赖插件包。
- `<SSM_DATA_DIR>/plugins/envs/<plugin_key>-<deps_sha256[:12]>/`：按需创建的隔离 Python 虚拟环境。
- `<SSM_RUNTIME_DIR>/plugin-stage/<request_id>/`：单次预览或调用的只读临时文件目录，`finally` 块无条件清理。

### 3.2 SQLite 数据库演进（`SCHEMA_VERSION = 8 -> 9`）
在 `db.py` 的单事务迁移中新增两张表（保持旧数据无损升级）：

```sql
CREATE TABLE IF NOT EXISTS plugins (
    id TEXT PRIMARY KEY,
    plugin_key TEXT NOT NULL COLLATE NOCASE UNIQUE,   -- 如 official.preview-text, local.slurm-ops
    name TEXT NOT NULL,
    version TEXT NOT NULL,
    tier TEXT NOT NULL CHECK(tier IN ('declarative', 'python_script')),
    origin TEXT NOT NULL CHECK(origin IN ('builtin', 'official', 'workspace', 'draft')),
    lifecycle TEXT NOT NULL CHECK(lifecycle IN ('active', 'draft', 'disabled', 'expired')),
    root_path TEXT,                                   -- builtin 为 NULL，本地/安装插件为规范化绝对路径
    content_sha256 TEXT,                              -- 当前磁盘目录树确定性哈希
    approved_sha256 TEXT,                             -- 人类最近一次审批通过的目录树哈希（Tier B 必填方可运行）
    manifest_json TEXT NOT NULL,                      -- 经校验后的标准化清单快照
    expires_at TEXT,                                  -- 仅 draft 使用
    last_used_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS server_plugins (
    server_id TEXT NOT NULL REFERENCES servers(id) ON DELETE CASCADE,
    plugin_id TEXT NOT NULL REFERENCES plugins(id) ON DELETE RESTRICT,
    config_json TEXT NOT NULL DEFAULT '{}',           -- 主机级非敏感参数覆盖（严禁存密码，带键名校验）
    created_at TEXT NOT NULL,
    PRIMARY KEY (server_id, plugin_id)
);
```

### 3.3 `plugin.yaml` 清单协议（v1 草案）
解析器强制字节上限（`<= 64 KiB`）、UTF-8 与 `_BoundedSafeLoader`（拒绝 YAML 锚点炸弹与自定义 tag）：

```yaml
api_version: hoploom.plugin/v1
key: local.yulab-slurm
name: YuLab Slurm Queue
version: 0.1.0
description: 查看实验室集群作业队列与节点占用
tier: declarative                 # declarative | python_script
capabilities:
  - kind: host.service            # file.previewer | host.service | host.probe | workflow.action
    match:
      host_tags: ["slurm", "hpc"] # 仅做推荐筛选；实际作用范围由绑定或显式指定决定
      os_families: ["linux"]
    operations:
      - id: status
        title: Queue overview
        read_only: true
        data_source:
          kind: ssh_exec          # file_slice | file_stage | ssh_exec | local_metadata
          argv: ["squeue", "--format=%i|%P|%j|%u|%T|%M|%D|%R", "--noheader"]
          timeout_seconds: 10
          max_output_bytes: 262144
        transform:
          parser: delimited_text  # json | delimited_text | regex_table | lines | raw_text
          delimiter: "|"
          columns: ["JobID", "Partition", "Name", "User", "State", "Time", "Nodes", "Reason"]
          view:
            kind: table
            title: Active Slurm Jobs
```

若 `tier: python_script`，则用 `entrypoint: main.py` 与可选 `python_dependencies: ["pyarrow==19.0.0"]` 替代内置 `transform.parser`，由子进程读取 `stdin` JSON 并输出符合 `ViewBlock` 契约的 JSON。

### 3.4 Tier 1 声明式视图块契约（`ViewBlock` Discriminated Union）
在 `api_models.py` 中定义为严格可判别联合（`Annotated[Union[...], Field(discriminator="kind")]`），覆盖首期全部 UI 展示需求：
1. `metrics`：一组 KPI 指标卡（`label`, `value`, `unit?`, `tone?: "ok" | "warn" | "danger" | "neutral"`）。
2. `key_value`：结构化属性列表（适合文件头元数据、模型配置摘要、服务状态详情）。
3. `table`：二维列定义 + 行数据 + `truncated: bool` + 总行数提示（支持前端本地排序与关键字过滤）。
4. `code`：只读代码 / 日志 / JSON / 配置文本块（`language?`, `text`, `line_start?`, `truncated`）。
5. `markdown`：受限纯文本/安全结构段落（禁止原始 HTML，仅渲染标题、列表、行内代码、表格）。
6. `media`：受控媒体块（`media_type`, `bytes_base64?` 或受限一次性预览下载引用，前端经 `api.ts` 转 `Blob` 展示）。
7. `tunnel_hint`：关联网页服务入口提示（引用已保存隧道名或建议创建的 `local_port:remote_host:remote_port`，用户点击后走标准隧道开启流程）。
8. `notice`：状态提示或降级说明（如“文件超过 10 MiB，当前仅展示前 1000 行抽样”）。

### 3.5 审计事件规范（`audit.py`）
新增以下标准事件名（延续追加写、单行 `< 16 KiB`、敏感参数自动掩码，**绝不记录文件内容或命令返回正文**）：
- `plugin_approve`：记录 `plugin_key`, `approved_sha256`, `actor`。
- `plugin_promote`：记录 `plugin_key`, `from_origin`, `actor`。
- `plugin_invoke` / `plugin_invoke_result`：记录 `plugin_key`, `operation`, `tier`, `origin`, `alias`（若有）, `ok`, `error_code`, `latency_ms`, `actor`（`cli` / `ui` / `mcp`）。

---

## 四、全仓库逐文件更改清单（Change Ledger）

### 4.1 Python 后端核心（`ssh-server-manager/scripts/ssh_server_manager/`）

| 操作 | 文件路径 | 具体更改内容 |
| :--- | :--- | :--- |
| 修改 | `paths.py` | 新增 `plugins_dir()`、`plugin_workspace_dir()`、`plugin_drafts_dir()`、`plugin_installed_dir()`、`plugin_envs_dir()`、`plugin_stage_dir()`，全部走 `ensure_private_dir()` 权限保护，支持 `SSM_PLUGINS_DIR` 测试覆盖。 |
| 修改 | `validation.py` | 新增 `validate_plugin_key()`（命名空间格式 `<ns>.<slug>`）、`validate_plugin_version()`、`validate_plugin_config()`（拦截类密码敏感键名）、文件名 glob 与字节上限校验。 |
| 修改 | `db.py` | `SCHEMA_VERSION` 升至 `9`；实现 v8→v9 事务迁移；新增 `plugins` 与 `server_plugins` 的创建、查询、原子多主机绑定/解绑、按主机或文件特征解析、哈希审批更新与过期草稿清理接口。 |
| **新增** | `plugin_manifest.py` | 实现 `plugin.yaml` 有界安全读取、Schema 严格校验、扩展点能力天花板检查（例如拦截声明了 `ssh_exec` 的本地离线预览器）、以及目录树确定性 SHA-256 计算函数。 |
| **新增** | `plugin_env.py` | 按需隔离虚拟环境管理器：计算依赖锁哈希，优先调用 `uv`，缺失回退标准库 `venv + pip`，提供 `plan()` / `prepare()` / `probe()`，离线失败返回 `needs_attention`（不触碰核心 `.venv`）。 |
| **新增** | `plugin_runtime.py` | 实现两阶段执行器：① Tier A 内核内置解析器（`json` / `delimited_text` / `regex_table` / `lines` / `raw_text`）；② Tier B 无状态 `python -I` 子进程运行器（运行前强制核验 `approved_sha256 == content_sha256`，净化环境变量，有界读写 `stdin/stdout/stderr`，超时或取消信号触发跨平台进程组清理）。 |
| **新增** | `plugin_service.py` | 插件生命周期编排门面：内置官方插件加载、本地目录扫描发现（含冲突检测）、草稿生成（`scaffold/draft`）、静态与契约校验（`verify`）、人类哈希审批（`approve`）、草稿转正（`promote`）、主机绑定管理、按上下文 `resolve`、以及端到端 `invoke` 与 `preview_file` 编排。 |
| **新增** | `builtin_plugins/` | 存放随包分发的零第三方依赖内置官方插件清单与解析配置（`preview-text`、`preview-media`、`service-gpu`、`service-docker`、`service-systemd`、`service-slurm`、`service-webui-tunnel`）。 |
| 修改 | `remote_files.py` | 扩展受控远端文件读取脚本：在校验目标路径为普通文件且与 SFTP 元数据一致的前提下，支持读取指定 `(offset, length)` 头部/尾部字节分片或压缩包目录摘要，严格限制最大返回字节数。 |
| 修改 | `ssh_runner.py` | 新增 `read_file_slice()`（优先走受控远端分片探针，遇 SFTP-only 主机自动回退或返回明确能力码）与 `stage_readonly_file()`（复用受控 SFTP 批量下载至私有暂存目录并设为只读权限）。 |
| 修改 | `application.py` | 在 `ApplicationServices` 注册 `self.plugins = PluginService(...)`；在 `HostService.workspace()` 增加本地已绑定插件元数据摘要（不触发任何远程连接）；在 `FileService` 暴露预览前置元数据校验辅助方法。 |
| 修改 | `audit.py` | 支持 `plugin_*` 事件字段规整与 CLI 人类可读行格式化。 |
| 修改 | `portable.py` | 保持现有 `export_document()` v1 输出不变；新增独立的 `export_plugin_bundle()` / `import_plugin_bundle()` 用于无秘密迁移自定义工作区插件与主机绑定关系（按主机 `alias` 与 `plugin_key` 对齐）。 |

### 4.2 CLI 命令面（`ssh-server-manager/scripts/ssh_server_manager/cli.py`）

| 操作 | 子命令 / 入口 | 具体更改内容 |
| :--- | :--- | :--- |
| 修改 | `hoploom preview` | 新增顶层便捷命令 `hoploom preview <alias>:<remote_path> [--plugin <key>] [--max-bytes N] [--json]`，终端模式输出格式化表格/代码摘要，`--json` 输出标准 `PluginViewResponse`。 |
| 修改 | `hoploom plugin ...` | 新增完整管理命令组：`list`、`show`、`discover`、`resolve`（支持 `--server` / `--file`）、`draft`、`verify`、`approve`（终端交互确认并锁定 SHA-256）、`promote`、`attach`、`detach`、`run`、`deps-plan`、`deps-install`、`prune-drafts`、`export`、`import`。 |
| 修改 | `hoploom doctor` | 增加可选 `plugins` 状态摘要（统计待审批哈希变更、缺失隔离环境等告警，不影响核心 `ok` 退出码）。 |

### 4.3 HTTP API 与 OpenAPI 契约

| 操作 | 文件路径 | 具体更改内容 |
| :--- | :--- | :--- |
| 修改 | `api_models.py` | 新增 `ViewBlock` 可判别联合模型、`PluginSummary`、`PluginDetail`、`PluginResolveRequest`、`PluginResolution`、`FilePreviewRequest`、`PluginInvokeRequest`、`PluginApproveRequest`、`PluginViewResponse`；扩展 `Workspace` 包含 `plugins: list[PluginSummary]`。 |
| 修改 | `api_v1.py` | 新增路由：`GET /plugins`、`POST /plugins/discover`、`POST /plugins/resolve`、`POST /plugins/{key}/verify`、`POST /plugins/{key}/approve`、`POST /plugins/{key}/promote`、`PUT /hosts/{id}/plugins`、`POST /hosts/{id}/files/preview`（走 `csrf_session` + `TransferGate` + `DisconnectWatch`）、`POST /hosts/{id}/plugins/{key}/invoke`（全部强制 `csrf_session`）。 |
| 修改 | `webapp.py` | 注册插件相关业务异常状态码映射（如未审批哈希 `409`、超出预览大小限制 `413`、SFTP-only 不支持分片 `422/501`）；在媒体 `Blob` 预览启用时同步评估 `img-src 'self' data: blob:`。 |
| 重生成 | `contracts/api-v1.openapi.json` | 使用固定契约工具链执行 `scripts/export-openapi.py` 重新导出并审阅 diff。 |

### 4.4 Web UI 前端（`ssh-server-manager/frontend/`）

| 操作 | 文件路径 | 具体更改内容 |
| :--- | :--- | :--- |
| 重生成 | `src/generated.ts` & `src/types.ts` | 运行 `npm run typegen --prefix frontend` 同步端到端 TS 类型。 |
| **新增** | `src/components/PluginBlockRenderer.tsx` | 零第三方依赖渲染全部 Tier 1 `ViewBlock`；复用 `styles.css` 的 `--radius-sm..xl` 与 `--space-1..7` token；媒体块通过 `api.ts` 拉取 `Blob` 并在卸载时 `URL.revokeObjectURL`。 |
| **新增** | `src/pages/PluginsPage.tsx` | 插件中心（懒加载 chunk）：查看内置/官方/工作区/草稿插件、对比并审批 Tier B 脚本哈希、触发按需环境安装、批量绑定主机（交互对齐 `SkillsPage.tsx`）。 |
| 修改 | `src/App.tsx` | 主导航栏新增 `Plugins` 入口与 `lazy(() => import('./pages/PluginsPage'))` 路由分发。 |
| 修改 | `src/pages/FilesPage.tsx` | 选中普通文件时显示显式 **Preview** 动作按钮及匹配到的预览插件切换器，右侧滑出可取消（`AbortController`）的预览抽屉；**点击目录或选中行本身绝不自动拉取文件内容**。 |
| 修改 | `src/pages/HostsPage.tsx` | 主机详情卡片新增 **Services** 区块：初始仅渲染本地已绑定的 `host.service` 插件按钮（零远程请求），用户点击具体服务动作后才发起 `/invoke` 并渲染返回的 `ViewBlock` 与可选刷新/动作按钮。 |
| 重构建 | `scripts/ssh_server_manager/assets/ui/` | 执行 `npm run build` 与 `npm run check-build`，确保总体积仍严格小于 `150 KiB / 250 KiB` gzip 且无 source map。 |

### 4.5 MCP 服务与 `dsh-hoploom` 插件

| 操作 | 文件路径 | 具体更改内容 |
| :--- | :--- | :--- |
| 修改 | `mcp_server.py` | ① `READ_TOOLS` 新增 `resolve_plugins`（纯本地查询主机/文件匹配的插件与参数 Schema）；② `REMOTE_TOOLS`（需 `--allow-remote`）新增 `preview_file` 与只读 `invoke_plugin`；③ 涉及写动作或自定义命令的插件调用严格受 `Policy.allow_exec` 与白名单双重约束，绝不绕过既有 MCP 安全策略。 |
| 修改 | `dsh-hoploom/src/embedded.ts` | 若主前端启用 `blob:` 媒体预览，同步更新嵌入式页面 CSP 的 `img-src`；确认 `proxy()` 完整透传 `/api/v1/plugins/*` 与 `/api/v1/hosts/*/files/preview`。 |
| 修改 | `dsh-hoploom/src/instructions.ts` | 补充 MCP 模式下 `resolve_plugins` 优先于手写复杂解析的简明引导规则。 |

### 4.6 文档与规范同步（按 `AGENTS.md` 强制同步清单）

| 操作 | 文件路径 | 具体更改内容 |
| :--- | :--- | :--- |
| 修改 | `ssh-server-manager/SKILL.md` | 增加插件工作流规范：何时直接用 `exec`（单次简单查看）、何时 `plugin resolve` 复用、何时起草只读 Tier A 声明式插件、以及 Tier B 脚本必须交由人类 `approve` 的安全红线。 |
| 修改 | `references/commands.md` | 完整补齐 `hoploom preview` 与 `hoploom plugin ...` 的参数、退出码与 JSON 输出示例。 |
| 修改 | `references/security.md` & `docs/security.md` | 写入插件安全不变量（进程外隔离、Tier A/B 信任鸿沟、SHA-256 审批锁、预览器无回调天花板、审计无正文原则）。 |
| 修改 | `references/data-model.md` | 记录 Schema 9 的 `plugins` / `server_plugins` 表结构、生命周期状态机与导出规则。 |
| **新增** / 修改 | `docs/plugins.md`, `docs/cli.md`, `docs/web-ui.md`, `docs/backend.md`, `docs/ai-agents.md`, `website/build.py` | 新增插件专题文档并挂载到 `website/build.py` 导航；更新其余四篇关联文档。 |
| 修改 | `ssh-server-manager/CHANGELOG.md` | 在 `## Unreleased` 下按 Added / Security / Changed 记录全部用户可见变更。 |

### 4.7 自动化测试矩阵

| 层级 | 测试文件 | 覆盖重点 |
| :--- | :--- | :--- |
| Python 单元与集成 | 新增 `tests/test_plugin_manifest.py`、`tests/test_plugins_db.py`、`tests/test_plugin_runtime.py`、`tests/test_plugin_security.py`、`tests/test_file_preview.py` | Schema v8→v9 升级无损；YAML 炸弹/越权字段拦截；Tier B 未审批或篡改文件后 `hash_mismatch` 硬拒绝；超时进程组强杀；SFTP-only 降级与命名空间不一致拦截；秘密不落日志/审计。 |
| HTTP / MCP / 资产 | 扩展 `tests/test_webapp.py`、`tests/test_webapp_security.py`、`tests/test_mcp_server.py`、`tests/test_ui_assets.py` | 未带 CSRF 调用预览/插件被拒；跨会话隔离；MCP `--allow-remote` 关闭时拒绝远程预览/调用；打包资源一致性。 |
| 前端组件与 E2E | 新增 `PluginBlockRenderer.test.tsx`、`PluginsPage.test.tsx`；扩展 `FilesPage.test.tsx`、`HostsPage.test.tsx`、`e2e/smoke.spec.ts`、`e2e/ssh.spec.ts` | 打开主机详情与浏览目录不发任何插件远程请求；显式点击预览正常渲染、切换目录自动取消挂起预览；审批哈希交互与暗黑/高对比度主题兼容。 |
| DSH 插件测试 | 扩展 `dsh-hoploom/test/embedded.test.mjs`、`integration.test.mjs` | 验证嵌入式侧栏通过 `./ui-api` 调用文件预览与服务面板正常渲染，无直接裸 `GET` 泄露。 |

---

## 五、有序分阶段开发排期（5 个独立可交付里程碑）

每个里程碑（Milestone）均保持主干测试全绿、前后端构建闭环，严禁跨阶段留半成品状态。

| 里程碑 | 核心范围 | 前置依赖 | 里程碑验收门禁（Definition of Done） |
| :--- | :--- | :--- | :--- |
| **M1：数据库、清单协议与 Tier A 声明式内核** | 完成 `paths.py`、`validation.py`、`db.py`（Schema 9）、`plugin_manifest.py`、Tier A `plugin_runtime.py`、`PluginService` 基础能力、内置 `service-gpu` / `service-docker` / `service-slurm` 声明式插件及 `hoploom plugin list/resolve/attach/run` CLI。 | 无 | `pytest` 全量通过；不改前端即可在 CLI 通过 `hoploom plugin run` 在模拟/测试主机上返回标准 JSON `ViewBlock`；审计日志准确记录 `plugin_invoke`。 |
| **M2：双通道安全文件分片/暂存与文件预览后端** | 完成 `remote_files.py` 分片探针、`ssh_runner.py` 的 `read_file_slice` + `stage_readonly_file`、内置 `preview-text` / `preview-media`、CLI `hoploom preview`、以及 `/api/v1` 全部插件与预览路由 + OpenAPI 契约导出。 | M1 | 同时覆盖普通 POSIX 主机、Windows 主机模拟与 SFTP-only 受限主机测试；验证大文件截断、超限 `413`、客户端断连自动取消清理临时目录；`export-openapi.py` 无漂移。 |
| **M3：Tier 1 前端渲染器、预览抽屉、主机服务面板与 DSH 联调** | 完成 `typegen`、`PluginBlockRenderer.tsx`、`PluginsPage.tsx`、`FilesPage.tsx` 预览抽屉、`HostsPage.tsx` 服务卡片，以及 `dsh-hoploom` 嵌入式代理联调。 | M2 | `npm run check-types`、`npm test`、`npm run check-build`（严格 `< 150/250 KiB` gzip）、Playwright `smoke` & `ssh`、以及 `dsh-hoploom` 测试全部通过；确认打开详情/目录零隐式远程请求。 |
| **M4：Tier B 哈希锁 Python 运行时、隔离环境与 Agent 草稿闭环** | 完成 `plugin_env.py`（`uv` + `venv` 回退）、Tier B `python -I` 子进程执行器、SHA-256 `approve` 门禁、`draft -> verify -> approve -> promote -> prune-drafts` 全链路与无秘密插件包 `export/import`。 | M1, M2 | 安全测试验证：未审批草稿、审批后修改 1 字节、试图注入密码配置、子进程死循环超时等场景 100% Fail-closed；离线无 `uv` 环境返回清晰 `needs_attention`。 |
| **M5：MCP 网关、官方重数据预览插件与全套文档收口** | 完成 `mcp_server.py` 网关工具、官方按需隔离插件（`preview-data` 支持 Parquet/SQLite/ipynb，`preview-document` 支持 PDF/XLSX，`preview-archive` 支持 tar/zip）、以及 `SKILL.md` 等全部文档与 `CHANGELOG.md` 同步。 | M3, M4 | 全套 Python + Frontend + E2E + `website/build.py` 构建检查全绿；走查真实 Agent 对话场景，确认“单次任务走 `exec`、匹配能力优先复用、专有需求起草沉淀”行为符合预期。 |

---

## 六、正式动工前的三项微小决策确认点

在切入 **M1** 编码前，仅剩三个产品细节可根据你的偏好拍板（文档中已给出推荐默认值）：

1. **Web UI 导航位置**：`Plugins` 是像 `Skills` 一样放在左侧一级导航栏（**推荐**，方便集中管理官方插件安装与草稿审批），还是合并进 `Skills` 成为“Skills & Plugins”双标签页？
2. **草稿默认保留时长（TTL）**：Agent 创建但未 `promote` 转正的 `draft` 插件，默认保留 **7 天**还是 **30 天**后标记为过期？
3. **M1 首批内置声明式插件清单**：首批发车先内置 `preview-text`、`preview-media`、`service-gpu`、`service-docker`、`service-systemd`、`service-slurm`、`service-webui-tunnel` 这 **7 个零依赖官方插件**是否合适？有没有你手头服务器上正在跑、希望第一批就顺手加进去的特殊服务？
