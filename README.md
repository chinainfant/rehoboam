# Rehoboam Demo 执行手册

本目录是**自包含**的：所有代码、数据库、Schema、新人手册、评测题、EvoMap 客户端
都在 `rehoboam/` 内，不依赖上一级目录。换电脑时**直接复制整个 `rehoboam/` 文件夹**
即可（用文件复制，不要只 `git clone`，否则会丢掉被 `.gitignore` 排除的 `.env`）。

运行前提：

- **Python 3.10+**（代码使用了 `str | Path` 等 3.10 语法），无需 `pip install`（纯标准库）。
- **能访问外网**：所有问答都要调 SiliconFlow（`api.siliconflow.cn`）；evolve/newborn 还要访问 EvoMap（`evomap.ai`）。
- **`.env` 必须随文件夹携带**，其中包含：
  - `SILICONFLOW_API_KEY` / `SILICONFLOW_MODEL` / `SILICONFLOW_BASE_URL`
  - `EVOMAP_NODE_ID` / `EVOMAP_NODE_SECRET`（EvoMap 节点身份，已集中放在 `.env`，不再需要 `.evomap/` 目录）

所有命令默认从本目录执行：

```powershell
cd <你的路径>\rehoboam
```

## 1. 启动三个服务

建议分别打开三个 PowerShell 窗口：

```powershell
python local_server.py
```

- Local 页面：http://localhost:8091
- 自动评测历史：http://localhost:8091/?autoload

```powershell
python evolve_server.py
```

- Evolve 页面：http://localhost:8092
- 自动评测历史：http://localhost:8092/?autoload

```powershell
python newborn_server.py
```

- Newborn 页面：http://localhost:8093
- 自动评测历史：http://localhost:8093/?autoload

代码修改后，需要先按 `Ctrl+C` 停止旧服务，再重新启动。

## 2. 自动执行 5 道 Gold 题

建议按 Local → Evolve → Newborn 的顺序执行：

```powershell
python auto_eval.py --mode local
python auto_eval.py --mode evolve
python auto_eval.py --mode newborn
```

每题最多执行两轮：第一轮错误时，脚本会自动模拟点击“不对”；第二轮结束后停止。

注意：Evolve 和 Newborn 在增强轮答对、检测到新经验时，会真实调用 EvoMap 发布接口。`accept` 才算发布成功；`quarantine` 表示疑似重复并进入隔离审核。

如果脚本自动启动了服务，评测结束后服务会继续运行；按 `Ctrl+C` 可以退出。

## 3. 查看对比 Dashboard

可直接双击打开：

```text
dashboard.html
```

也可以通过任一已启动的服务访问：

```text
http://localhost:8091/dashboard.html
http://localhost:8092/dashboard.html
http://localhost:8093/dashboard.html
```

Dashboard 对比：

- 无 Evo：第一轮 Schema；第二轮 Schema + 新人手册。
- 有 Evo：第一轮 Schema + 过滤 Evo；第二轮 Schema + 新人手册 + 过滤 Evo。
- `✔` 表示与 Gold 标准答案一致，`×` 表示不一致，`—` 表示第一轮正确、未执行第二轮。
- 总 Token 为该题实际执行轮次的 Token 之和。

自动评测结果分别保存在 `auto_chats.json` 的 `local`、`evolve`、`newborn` 字段中。`auto_chats_data.js` 供双击打开 Dashboard 时直接读取；两者均由 `auto_eval.py` 自动更新。

## 4. 额外 3 道手动演示题

题目和标准 SQL 位于本目录：

```text
gold_b.json
```

建议先在 Local 或 Evolve 页面裸问，观察错误答案，再点击“不对”查看教材/经验增强后的结果：

1. 各园区已确认收入分别是多少？
2. 现在一共有多少名危险接待员？
3. 日常统计中，各可游玩园区分别有多少名接待员？

这三题分别依赖“已确认收入”“危险接待员/行为故障”“可游玩园区/日常接待员”隐藏口径。裸答大概率会按字段表面含义生成 SQL，增强后才会应用完整业务定义。

## 5. 查看和撤销 EvoMap 资产

直接在本目录执行：

```powershell
python list_genes.py
python list_genes.py --include-revoked
```

撤销单个资产：

```powershell
python delete_assets.py <完整SHA256或唯一前缀>
```

撤销全部当前有效资产：

```powershell
python delete_assets.py --all
```

也可以在 Evolve/Newborn 页面右侧使用“资产包列表”和“清除所有资产包”。撤销是 EvoMap `self-revoke`，不是物理删除，且可能受到每日撤销额度限制。

## 6. 重要文件

- `chat_log.jsonl`：三个服务的统一问答与 Token 日志。
- `auto_chats.json`：三种自动评测历史。
- `auto_chats_data.js`：Dashboard 本地直读数据。
- `dashboard.html`：Local 与 Newborn 对比页面。
- `gold.json`：默认 5 道自动评测题。
- `gold_b.json`：额外 3 道手动演示题。
- `.env`：SiliconFlow 密钥 + EvoMap 节点身份（保密，随文件夹复制携带）。
- 依赖代码：`config.py`、`nl2sql_core.py`、`validator.py`、`evomap_client.py`（均已内置于本目录）。
