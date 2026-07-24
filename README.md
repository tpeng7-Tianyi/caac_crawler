# 民航招标公告双源爬虫与看板

项目统一采集两个数据源：

- CAAC 民航专业工程建设项目招标投标管理系统 `https://zbtb.caac.gov.cn/sys-content/index/zbggList.html`；
- 中国招标网 `https://s.zhaobiao.cn/`。

两个来源都由用户手动启动。CAAC直接使用HTTP接口；中国招标网启动可视化Google Chrome，等待用户手动输入账号、密码和验证码后继续。项目不会保存登录凭据、Cookie或浏览器用户目录，也不会自动识别验证码。

## 工作流程

```text
sync-all
  ├─ CAAC HTTP 增量同步
  ├─ 打开临时 Chrome，等待中国招标网手动登录
  ├─ 中国招标网检索、详情读取、关键词复核与民航相关性过滤
  ├─ SQLite 按来源水位、批次状态、跨来源保守合并
  └─ Excel / JSONL 统一增量导出
                         ↓
              Streamlit 二次业务筛选
                         ↓
                    只读业务看板
```

主入口：

```bash
caac-tender-crawler sync-all
```

默认先抓CAAC，再打开Chrome等待中国招标网登录。一个来源失败时，只要数据库仍可用，另一个来源继续执行。两个来源分别推进水位，整个统一运行以 `batch_id` 关联并标记为 `success`、`partial` 或 `failed`。

## 数据筛选规则

中国招标网只检索以下类型：招标公告、招标预告、采购公告、采购计划、采购信息、电子采购。站内查询将每个现有关键词/别名与“机场、民航、空管、航空、航油”等民航锚点组合，搜索范围为全文且不包含附件；读取详情后仍执行下面两项本地复核。

公告入库必须同时满足：

1. `config/keywords.toml` 中至少一个关键词或别名在标题/正文中真实命中；
2. 标题、正文、采购人、业主或发布机构出现 `config/relevance.toml` 中的民航机构信号。

相关性规则覆盖机场及机场集团、民航监管机构、空管单位、航空公司、航油、航空信息、地面服务和航空物流，并排除“机场路、机场高速、机场酒店”等单纯地点语境。过滤失败的公告不会保存正文，只累计拒绝原因。

### 看板二次业务筛选

数据库继续保留通过上述初筛的公告；看板首页和“全部公告”在读取 SQLite 时统一执行第二层业务筛选。公告必须在标题、项目名称或正文/需求描述等核心字段中同时满足：

1. 至少命中两个不同的关键词标签；同一关键词的别名和重复片段只计一次；
2. 至少命中一个 `机场` 或 `民航` 锚点；
3. 至少命中一个真正的业务关键词。

`机场`、`民航`、`南京`、`江苏省机场集团` 和单独的 `集成` 只作为背景线索，不算业务关键词。发布媒介、审批号、资金来源、联系方式和机构名称中的命中不参与看板门槛计算。因此，`机场 + 民航` 不展示，`机场 + 视频监控` 可以展示。

同标题、同发布日期的双源记录先合并，再按两个来源的核心字段关键词并集判断。筛选规则位于 `config/relevance.toml` 的 `[dashboard_filter]`；修改后重启看板即可生效，不需要重抓或改写数据库。Excel/JSONL 导出仍保留第一层初筛结果，不受看板规则影响。

CAAC 首次同步默认30天；已有数据库如果从未成功完成过30天覆盖，会在下一次CAAC同步时自动补齐一次，之后恢复至少7天的日常重叠。中国招标网首次同步默认10天，后续至少重叠7天；长时间未运行时两个来源都会扩大日期区间补齐缺口。传入 `--days 1` 时会覆盖这套自动补抓策略，两个来源都严格只查询当天，不补抓漏跑日期。中国招标网结果超过可访问页数时依次拆分日期和省份，分片数量无法覆盖站点报告数量时不推进该来源水位。

## macOS 开发与测试

要求：Python 3.11+、uv 和 Google Chrome。Excel 由公开可安装的 Python `XlsxWriter` 生成，不需要 Node.js。

```bash
uv sync --all-extras
uv run pytest
uv run caac-tender-crawler sync-all
uv run streamlit run streamlit_app.py
```

首次同步完成后，后续日常工作流只抓当天：

```bash
uv run caac-tender-crawler sync-all --days 1
```

`--days 1` 是强制范围：即使中间漏跑多天，也不会自动扩大日期范围。如需补抓断档，去掉 `--days 1` 再运行一次。

只恢复某个来源：

```bash
uv run caac-tender-crawler sync-all --source caac
uv run caac-tender-crawler sync-all --source zhaobiao
```

项目不再使用macOS自动调度。如果旧版本安装过LaunchAgent，执行：

```bash
launchctl bootout "gui/$(id -u)" \
  "$HOME/Library/LaunchAgents/com.local.caac-tender-crawler.plist"
mv "$HOME/Library/LaunchAgents/com.local.caac-tender-crawler.plist" \
  "$HOME/.Trash/com.local.caac-tender-crawler.disabled.plist"
```

卸载命令只需要执行一次；文件不存在时可忽略报错。

## Windows 10/11 部署

要求：Python 3.11+ 和 Google Chrome 稳定版。不需要 Node.js、npm、Git、uv、Docker 或独立 SQLite 软件；项目可位于中文或含空格的目录，不安装 Windows 计划任务。

在PowerShell中进入项目目录后运行：

```powershell
Set-ExecutionPolicy -Scope Process Bypass
.\deploy\windows\bootstrap.ps1
```

初始化脚本会创建 `.venv`、使用由 `uv.lock` 导出的 `deploy/windows/requirements.lock.txt` 安装固定版本的爬虫/看板/测试依赖和 Excel 导出组件、检查 Chrome，并默认创建“民航招标统一抓取”和“民航招标看板”桌面快捷方式。“民航招标统一抓取”快捷方式固定使用 `-Days 1`，用于后续每天只抓当天。Windows PowerShell 5.1 脚本使用 UTF-8 BOM，中文系统不需要手工转换编码。不希望创建快捷方式时使用：

```powershell
.\deploy\windows\bootstrap.ps1 -SkipShortcuts
```

首次同步或需要自动补抓断档时：

```powershell
.\deploy\windows\run-sync-all.ps1
```

首次同步完成后，后续日常只抓当天：

```powershell
.\deploy\windows\run-sync-all.ps1 -Days 1
```

此命令即为推荐的 Windows 日常工作流；漏跑后如需补齐缺失日期，临时去掉 `-Days 1` 运行一次。

单来源恢复：

```powershell
.\deploy\windows\run-sync-all.ps1 -Source caac
.\deploy\windows\run-sync-all.ps1 -Source zhaobiao
```

启动看板：

```powershell
.\deploy\windows\run-dashboard.ps1
```

所有抓取日志写入 `logs\sync-all_<时间>.log`。Windows脚本使用绝对路径、UTF-8和 `Set-Location -LiteralPath`，不会保存Windows密码，也不会在用户注销后运行。

## SQLite与去重

数据库默认位于 `data/caac_tenders.sqlite3`，使用WAL模式和跨平台文件锁。SQLite v1首次打开时会在同目录生成带时间戳的 `.v1.<时间>.bak` 备份，再迁移到v2。

主要表：

| 表 | 用途 |
| --- | --- |
| `announcements` | 来源记录、完整详情、内容哈希、相关性证据和合并组 |
| `announcement_matches` | 关键词、别名、字段和命中片段 |
| `crawl_runs` | 每个来源的状态、统计、拒绝原因、错误和水位 |
| `crawl_batches` | 一次 `sync-all` 关联的来源运行和总体状态 |
| `crawl_run_changes` | 每个来源运行的新增和更新记录 |
| `crawler_state` | `caac.*` 与 `zhaobiao.*` 独立成功水位 |

CAAC保留原有ID；中国招标网使用 `zhaobiao:<站内ID>`。标准化标题完全相同且发布日期相同的记录归入同一展示组；数据不会被物理删除。组内优先显示CAAC链接，中国招标网链接作为备用。

## 看板与导出

看板默认只读SQLite，支持来源、日期、关键词、公告类型、项目类型、地区和文本筛选。“全部公告”默认展示近30个自然日，日期筛选仍可查看数据库中更早的历史。表格显示合并后的来源，详情区保留主链接、备用链接及相关性证据，顶部显示两个来源各自的最近运行状态，以及初筛总数、业务可见数和二次过滤数。所有筛选和图表都只在通过二次业务筛选的公告中计算。

统一增量文件位于：

```text
output/daily/aviation_tender_delta_batch_<批次>_<时间>.xlsx
output/daily/aviation_tender_delta_batch_<批次>_<时间>.jsonl
```

Excel/JSONL包含 `source`、`external_id`、`batch_id`、`canonical_group_id`、`primary_url`、`alternate_urls` 和 `relevance_reasons`。历史手工导出仍可使用：

```bash
uv run caac-tender-crawler export --format both
```

旧CAAC兼容命令 `crawl`、`sync` 和 `import-cache` 继续保留，但日常运行应使用 `sync-all`。

## 安全与故障恢复

- 中国招标网登录失效会暂停并重新打开登录页，重新登录后从当前分片继续。
- 关闭Chrome、关闭终端或按Ctrl+C会取消当前来源；已经成功的另一来源不会回滚。
- 分片不完整、详情失败或用户取消时，该来源不推进成功水位。
- 重复启动时第二个进程提示已有任务运行；不要根据锁文件是否存在判断任务是否仍运行，也不要手工删除锁文件来绕过互斥。
- 看板没有内置身份认证；使用 `--server.address 0.0.0.0` 前必须确保网络可信。

## 验收

macOS自动化回归：

```bash
uv run pytest
```

Excel 真实构建（公开 Python 运行时，无需 Node.js）：

```bash
uv run pytest tests/test_exporters.py
```

Windows正式交付前必须在目标机完成一次实机验收：运行 `bootstrap.ps1`，双击统一入口，确认CAAC完成后Chrome弹出、手动登录可继续、统一导出生成、看板来源筛选正常，并确认系统中没有计划任务。

退出码：`0` 表示全部来源成功；`2` 表示部分成功或用户取消；`1` 表示配置、数据库、运行锁或导出等致命错误。
