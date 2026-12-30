# Hoploom

**面向人类与 AI 智能体的本地优先 SSH 主机与凭据管理器。**
一个 CLI（`hoploom`）加一个仅监听本机回环的 Web 界面，用来添加、导入、测试、连接你的服务器——所有密码和密钥口令都存放在操作系统原生凭据保险库中，绝不落盘为明文。

原名 **SSH Server Manager**，仓库原名 `servers-connect`。旧命令 `serverctl` 继续兼容；已有用户请按[升级指南](docs/migration.md)迁移，原有数据与密钥库标识保持不变。

[English](README.md) · [文档](docs/) · [安全模型](docs/security.md)

[六个常见任务](docs/agent-tasks.md)包含可运行命令、`--task-json` 示例和故障恢复方式。日常可在主机行的 **More actions** 中查看终端命令，按主机检查隧道和审计记录。勾选多台主机并选择 **Edit tags**，逐台核对后一次保存。

**第一次使用**　[安装](docs/installation.md)后运行 `hoploom doctor` 检查本机，再打开 `hoploom ui`。在 **Hosts** 可[按场景选择](docs/scenarios.md)导入个人主机、添加 GPU 节点或通过跳板机连接生产环境。先核对主机和凭据，再点击 **Run check**。详见[首次连接](docs/quickstart.md)。

> 🤖 **在用 AI 智能体？** 一句话即可把 skill 部署到本机所有智能体——依赖安装、目录链接、健康体检一步到位。见[智能体部署指南](docs/ai-agents.md)。

---

## 为什么做这个

大多数 SSH 管理工具让你在「方便」和「数据自主」之间二选一：

- **云同步客户端**（订阅制 GUI）把你的凭据放在别人的基础设施上；
- **裸写 `~/.ssh/config`** 虽然可控，但完全不管密码，也没有保险库，AI 编程智能体很容易从中泄露秘密；
- **`sshpass` 一类包装** 把密码放进文件、环境变量或 shell 历史。

Hoploom 从架构上避开这些问题：

| 特性 | 实现方式 |
|---|---|
| 秘密永不以明文落盘 | 通过 `keyring` 使用 macOS 钥匙串 / Windows 凭据管理器 / Linux Secret Service；不安全后端直接报错拒绝 |
| 绝不改写你的 `~/.ssh/config` | 单独渲染一份托管配置，与原配置并存加载 |
| Web UI 无法从网络访问 | 仅绑定 127.0.0.1，一次性启动令牌，CSRF + Origin 校验，严格 CSP |
| 查看已存秘密需要重新认证 | WebAuthn 通行密钥（Touch ID / Windows Hello）或 Argon2id 主密码；授权单次有效、30 秒过期 |
| AI 智能体可安全驱动 | 所有命令支持 `--json`；SSH 认证通过 AskPass 完成，秘密不会出现在参数、环境变量、日志或模型上下文中 |
| 环境操作知识只跟随相关主机 | 本地 Agent Skills 与主机显式多对多绑定；多主机解析按适用范围分区，既不安装 skill，也不返回正文 |
| 主机密钥始终校验 | 代码与规范双重保证，绝不弱化 `StrictHostKeyChecking` |

## 快速开始

```bash
git clone https://github.com/xiayh0107/hoploom.git
cd hoploom/ssh-server-manager
./scripts/bootstrap          # Windows 用 scripts\bootstrap.cmd
./scripts/hoploom doctor   # 检查 ssh、保险库后端和依赖
```

添加服务器并连接：

```bash
./scripts/hoploom credential add-password work-password   # 本地隐藏输入，存入系统保险库
./scripts/hoploom server add web1 --hostname web1.example.com --username deploy --credential work-password
./scripts/hoploom server test web1
./scripts/hoploom connect web1
```

或者把已有配置一键导入：

```bash
./scripts/hoploom server import          # 仅预览
./scripts/hoploom server import --apply
```

想用图形界面？`./scripts/hoploom ui` 会用一次性令牌 URL 在浏览器中打开本地管理界面。

## 多设备执行环境

每个已登记的 SSH 主机档案都是一个执行环境。打开 **Hosts** 或运行 `env list`，可以查看所有环境、默认标记、连接状态和最后心跳。读取清单和切换环境都在本机完成。

假设已登记 `web1` 和 `gpu01`，可以把 `web1` 设成本机默认主机，再让当前对话使用 `gpu01`。

```bash
./scripts/hoploom env list --json
./scripts/hoploom env default web1
./scripts/hoploom env use gpu01 --session build-42
./scripts/hoploom env current --session build-42
./scripts/hoploom server test --session build-42 --json
```

只有最后一行会连接主机。使用 Hoploom Skill 时，也可以直接说“这次对话切到 gpu01”。Agent 会记住本次对话的选择，其他对话仍可使用各自的主机。连接失败后可以改选宿主机，Hoploom 不会自动重试或重放命令。

- **状态与心跳**　心跳记录最近一次成功连接的时间。失败会保留上次心跳，超过 5 分钟未更新的状态会标为过期。认证或主机密钥校验失败会单独标记，不能据此判断主机离线。
- **恢复默认**　`env reset --session build-42` 清除该对话的选择。`env default --clear` 清除本机默认值。执行时用主机别名、`--session build-42` 或 `--default` 指定目标。
- **移除失效环境**　以已退役的 `web-old` 为例，在主机详情中选择 **Remove host…**，或运行 `./scripts/hoploom env remove web-old` 并确认。此操作会关闭该主机的转发，移除本机档案、关联配置和指向它的选择，保留凭据和远端主机。仍被用作跳板的主机受删除保护。

### 常驻心跳服务

在 **Hosts → Heartbeat · Off** 中选择 **Start heartbeat**，后台服务就会定时检查当前及后续新增的主机。只想监测部分环境时，先勾选对应行再启动。网页每 2 秒读取一次本机状态变化，显示在线状态、延迟和精确到秒的最近心跳。关闭网页后，服务继续工作。

```bash
./scripts/hoploom heartbeat start                       # 监测全部环境
./scripts/hoploom heartbeat status --json              # 查看最近一批到期主机的检查统计
./scripts/hoploom env list                             # 查看各环境的状态和最后心跳
./scripts/hoploom heartbeat stop                        # 停止监测，保留历史状态
./scripts/hoploom heartbeat start --host gpu01 --host web1 --interval 15
```

服务默认关闭。启动后立即检查所选主机，之后各主机按自己的间隔检查，默认间隔 30 秒、超时 5 秒，最多同时检查 4 台。检查使用已配置的 SSH 登录方式，严格验证主机密钥，只运行固定的 `true` 命令。大清单或慢连接可能延后下次检查。

认证失败或主机密钥不受信时暂停该主机，避免重复登录。核实并修复后，在 **Hosts** 点击 **Run check**，或执行 `./scripts/hoploom server test gpu01`。成功后下一轮自动恢复。

#### 开机自启

打开 **Hosts → Heartbeat → Start at login**，下次开机并登录当前用户后即自动监测，无需打开网页。此开关默认关闭。服务运行时，开关保存当前监测范围和频率。服务停止时，开关保存弹窗中的配置。只监测部分主机时，请先勾选对应行，未勾选时会包含所有现有和未来新增的主机。

```bash
./scripts/hoploom heartbeat autostart enable --host gpu01 --interval 15
./scripts/hoploom heartbeat autostart status --json
./scripts/hoploom heartbeat autostart disable
```

macOS 使用 LaunchAgent，Linux 使用 systemd 用户服务，未运行 systemd 的 Linux 桌面使用 XDG 自启动项，Windows 使用当前用户的 Run 注册表项。无需管理员权限。开关只影响后续登录。要立即停止并取消自启，请同时点击 **Stop heartbeat** 并关闭 **Start at login**。

#### 离线告警与恢复通知

打开 **Hosts → Heartbeat → Alerts**，启用 **Offline & recovery alerts**。在 **Consecutive failures** 填写 1～30 的整数，点击 **Apply**。默认值为 3 次。这里设置清单默认值，各主机独立计数，修改后无需重启。尚未启动心跳时，在 **Hosts** 勾选要监测的主机，再到 **Heartbeat → Monitoring** 启动。

连续发生超时、DNS 解析失败、连接被拒或网络不可达时，达到阈值只告警一次。之后第一次成功的心跳或手动 SSH 检查会发出恢复通知。认证或主机密钥校验失败会暂停该主机检查，不计入离线次数。

告警和桌面通知均默认关闭。开启 **Desktop notifications** 后，心跳服务运行期间关闭网页也能收到系统提醒。通知中包含主机别名，显示效果取决于本机通知权限。Linux 桌面需要 `notify-send`。网页会保留最近 50 条告警和恢复记录，刷新页面不会重复提醒。关闭默认告警时，跟随该设置的主机会清空计数和未恢复状态，历史记录仍保留。单独开启告警的主机继续通知。

```bash
# 开启网页提醒
./scripts/hoploom heartbeat alerts enable --failures 3
# 同时开启桌面通知
./scripts/hoploom heartbeat alerts enable --failures 3 --desktop
# 查看配置、未恢复主机和最近记录
./scripts/hoploom heartbeat alerts status --json
# 关闭默认告警，心跳继续
./scripts/hoploom heartbeat alerts disable
```

#### 单台与批量心跳配置

在 **Hosts** 打开某台主机的 **Connection → Heartbeat settings**，或勾选最多 64 台主机后点击工具栏的 **Heartbeat settings**。每台可分别设置心跳间隔（5～240 秒）、连续失败阈值（1～30 次）、离线与恢复告警、桌面通知。桌面通知只在该主机开启告警时生效。

例如，想把一组主机的阈值改为 2 次，同时保留各自的检查频率和通知方式，可以这样做。

1. 勾选主机，打开 **Heartbeat settings**，将 **Failure threshold** 设为 **Custom**，输入 `2`。
2. 其他项保留 **Keep current**。在 **After saving** 逐台核对生效值，点击 **Apply to … hosts**。
3. 以后需要跟随默认值时，将相应字段设为 **Default**。要一次恢复四项，点击 **Reset to defaults**，核对后保存。

保存不会启动服务或扩大监测范围。运行中的服务会按上次检查时间重新安排下一次检查，登录自启也沿用这些设置。批量保存时，若主机已被删除或另一窗口改了主机心跳设置，整批都不会写入。重新打开后可查看最新值。

```bash
# 查看单台主机的独立设置和生效值
./scripts/hoploom heartbeat policy --host gpu01 --json
# gpu01 每 10 秒检查，开启网页告警，关闭桌面通知
./scripts/hoploom heartbeat policy --host gpu01 --interval 10 \
  --alerts on --desktop off
# 只改两台主机的阈值
./scripts/hoploom heartbeat policy --host gpu01 --host web1 --failures 2
# 仅让 gpu01 的间隔重新跟随服务
./scripts/hoploom heartbeat policy --host gpu01 --interval default
```

本版首次打开本机数据库时会自动升级到 SQLite 结构版本 10。若 CLI、网页或插件共用同一份清单，请一并升级，旧版客户端无法打开升级后的数据库。

更多示例见 [执行环境命令](docs/cli.md#execution-environments)、[心跳参数](docs/cli.md#background-heartbeats) 和 [告警设置](docs/cli.md#offline-and-recovery-alerts)。

## 功能

- **连接档案** —— 别名、主机、端口、用户、项目/场景标签、备注、有序 ProxyJump 跳板链（带环路检测）。
- **主机专属 Agent Skills** —— 发现并登记本地 skill；一个 skill 可绑定一组相关节点，一台主机也可组合多个 skill；Agent 执行前按精确的 `applies_to` 范围解析。可从 Hosts 详情管理该主机的绑定，全局 Skills 页面负责发现、登记和刷新。绑定只负责上下文路由，不代表远程操作授权。
- **三种凭据类型** —— 保险库密码、私钥（可选保险库口令）、ssh-agent/OpenSSH 默认。凭据可被多台服务器复用；默认 DELETE 拒绝删除被引用的凭据，Web UI 可在预览引用并确认后显式解绑删除。
- **OpenSSH 导入** —— 解析 `~/.ssh/config`（跟随 `Include`），用 `ssh -G` 解析每个字面量别名，先预览后应用。
- **托管配置渲染** —— 原子写入、仅本用户可读的 `~/.ssh/ssh-server-manager.conf`；原配置始终最后加载，不影响既有默认值。
- **连接测试** —— `server test` 报告延迟和分类错误码（认证失败 / 主机密钥不受信 / 超时 / DNS 失败等），并记录历史。
- **远程执行** —— `hoploom exec 别名 -- 命令 参数`；`--shell` 跑管道和复合命令，`--stdin`/`--stdin-binary` 流式传输文件，`--reuse N` 复用连接（macOS/Linux），`--json` 输出机器可读结果。
- **连续查看结果** —— 在 Files 打开 CSV 或 TSV，可在表格和源码间切换，按列排序或筛选样本。上一份、下一份按当前列表顺序加载，R、R Markdown 和 Quarto 文件只显示源码。详见 [0.14 优化路线](docs/roadmap-0.14.zh-CN.md)。
- **本地 Web UI** —— 可新建、重命名、删除标签，搜索并批量分配主机，也可按项目/场景筛选；Hosts、Files、Tags、Skills、Credentials 与主机详情均使用真实 API，支持系统、亮色、暗色、高对比主题和可选强调色。连接检查与系统诊断分开操作，展示历史观察及最后成功时间；Files 支持标签页、常用目录、服务端过滤、明确覆盖和容量限制；私钥可显式检查与验证，凭据可独立测试、预览引用并明确解绑删除。查看秘密前需通行密钥或主密码重新认证，15 秒后自动清除；后台运行的界面可用 `hoploom ui --status` / `--stop` 查看和关闭，无需手工记 PID。
- **端口转发** —— 每台主机保存一条转发（`hoploom tunnel add db1-local --server db1 --local 15432:localhost:5432`），以脱离终端的 `ssh -N` 打开（`tunnel open`），并支持 `status` 与 `close`。默认只绑定 `127.0.0.1`，`status` 依据真实进程判断转发是否存活。
- **审计日志** —— 本地只追加、权限 600 的记录，覆盖远程命令与秘密查看（`hoploom audit list --json`）。5 MiB 自动轮转，掩码命令行里的凭据形状参数，从不保存秘密值本身。
- **可移植清单** —— `hoploom export` 输出确定性的 JSON（主机、常用目录、转发配置），可用于 git 或迁移到另一台机器；`hoploom import` 先预览再合并。不含秘密，也不含凭据 ID。
- **Agent 集成** —— 主机绑定的 Agent Skill，外加可选的 MCP 服务（`hoploom mcp serve`）：默认只读，须以 `--allow-remote` 或 `--allow-exec --allow-command 模式` 启动才可执行，且永远不会泄露秘密。
- **Mosh 与会话记录** —— `hoploom connect 别名 --mosh` 适合漫游网络；`connect --log` 记录可选、已脱敏的会话文本。
- **本地 GeoIP** —— `hoploom geo resolve --all --apply` 用本地网段文件补充主机地理位置；不访问任何在线服务，读取清单时也从不查询。
- **诊断** —— `hoploom doctor` 检查 ssh 与 sftp 可用性、OpenSSH 版本、挂载后端、mosh 与 GeoIP 支持、保险库后端安全性、数据库与配置路径、Python 依赖。

## 平台支持

| | macOS | Linux | Windows |
|---|---|---|---|
| CLI + Web UI | ✅ | ✅ | ✅ |
| 凭据保险库 | 钥匙串 | Secret Service（gnome-keyring / KWallet / KeePassXC） | 凭据管理器 |
| 秘密查看重认证 | Touch ID 通行密钥或主密码 | 通行密钥或主密码 | Windows Hello 通行密钥或主密码 |
| 连接复用（`--reuse`） | ✅ | ✅ | —（ControlMaster 依赖 Unix 套接字，会打印警告） |

细节与无桌面服务器场景见 [docs/platforms.md](docs/platforms.md)。CI 在三个平台上跑完整测试。

## 面向 AI 智能体

本项目同时以 Agent Skill（[SKILL.md](SKILL.md)）形式发布，Claude Code、Codex 等智能体可以安全地管理服务器：智能体获得结构化 JSON 输出和连接错误分类，而 AskPass 架构从设计上保证秘密不进入模型上下文。

Skill 不只教命令，还规定了对话体验：智能体用一次 `--json` 调用回答主机清单问题；交互式 shell 交还给**你的**终端、后续命令由 `exec` 代理执行（`connect` 在无终端环境下会快速报错而不是挂起）；后台 UI 用 `hoploom ui --stop` 一键清理。

环境专属 skill 只跟随它绑定的主机。智能体先确认目标，再运行
`hoploom skill resolve 别名 [别名 ...] --json`，再按正常触发规则从 ready
结果中选择与当前任务相关的 skill，并且只用于返回的 `applies_to` 主机；
切换主机时会丢弃前一个主机的专属上下文。系统不硬编码任何集群、服务商
或主机别名。

```bash
hoploom skill discover --json
hoploom skill add ~/.agents/skills/gpu-ops \
  --server gpu-lab-01 --server gpu-lab-02 --json
hoploom skill resolve gpu-lab-01 gpu-lab-02 --json
```

发现过程只读且不联网；登记不会安装或执行 skill；解析只返回元数据与本地
路径，不返回指令正文。详见[智能体部署指南](docs/ai-agents.md#host-specific-agent-skills)。

一句话部署 skill：

```bash
curl -fsSL https://raw.githubusercontent.com/xiayh0107/hoploom/main/install.sh | sh
```

自动把 skill 链接进检测到的所有智能体（`~/.claude/skills`、`~/.codex/skills` 等）、安装依赖并运行 `doctor` 体检。Windows 用 `install.ps1`。详见 [docs/ai-agents.md](docs/ai-agents.md)。

只要 CLI 和 Web UI：`pipx install hoploom`，或 `brew install xiayh0107/tap/hoploom`。

## 文档

安装（[docs/installation.md](docs/installation.md)）、快速上手（[docs/quickstart.md](docs/quickstart.md)）、CLI 参考（[docs/cli.md](docs/cli.md)）、Web UI（[docs/web-ui.md](docs/web-ui.md)）、安全模型（[docs/security.md](docs/security.md)）、平台说明（[docs/platforms.md](docs/platforms.md)）、AI 集成（[docs/ai-agents.md](docs/ai-agents.md)）、优化路线图（[docs/optimization-roadmap.zh-CN.md](docs/optimization-roadmap.zh-CN.md)）、常见问题（[docs/faq.md](docs/faq.md)）。

## 许可证

[MIT](../LICENSE)
